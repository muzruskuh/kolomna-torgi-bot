#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Сборщик лотов жилой недвижимости по Коломне (Московская область) из публичных источников.

Источники:
  1. torgi.gov.ru  - официальный портал торгов (госимущество, арестованное имущество,
                     реализация). JSON API, без капчи.
  2. TenderGuru (api2.3/export/torgi) - агрегатор торгов по банкротству и реализации
     имущества, поле `Price`, `EndTime`, ссылки.

Фильтр: категория "Жилые помещения", адрес содержит "Коломн" (город/округ/район),
либо в пределах агломерации Коломны (при необходимости).
Сортировка: по начальной цене (дебёшевле -> дороже).
"""

import argparse
import datetime as dt
import json
import os
import re
import ssl
import sys
import time
import html as _html
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# Настройка безопасного HTTP: на этой машине TLS перехватывается фильтрующим
# прокси/антивирусом, поэтому проверка сертификата отключается для публичных
# открытых API. В реальном сервере лучше включить verify.
# ---------------------------------------------------------------------------
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Mozilla-MultiTool/1.0",
      "Accept": "application/json"}

# Ключевые слова: допустимые ЖИЛЫЕ объекты (квартиры и жилые дома)
_RESIDENTIAL_PATTERNS = [
    r"квартир", r"жилой дом", r"жилое помещение",
    r"жил(?:ая|ое|ого|ом|ых)?\s*(?:площадь|помещен|дом\b)", r"комнат",
    r"таунхаус", r"квартирный", r"жилой\s+дом", r"жилая\s+недвижимость",
]
_RES_RE = re.compile("|".join(_RESIDENTIAL_PATTERNS), re.IGNORECASE)

# Явно исключаем НЕ-жильё: земля, гаражи, нежилое, коммерция
_NON_RESIDENTIAL_PATTERNS = [
    r"земел", r"гараж", r"гаражный", r"участок", r"ЗУ\b", r"нежил",
    r"помещение\s+свободного", r"киоск", r"павильон", r"нестационар",
    r"машино-место", r"стоянк", r"офис", r"торгов(ый|ая|ое)?\s+(объект|площад|центр)",
    r"производств", r"склад", r"здание\s+нежилое", r"коммерч", r"столовая",
    r"пирс", r"здание\s+котельн", r"магазин", r"гостиниц", r"бань",
]
_NON_RESID_RE = re.compile("|".join(_NON_RESIDENTIAL_PATTERNS), re.IGNORECASE)

# Исключаем лоты, которые выглядят как жильё, но не являются покупкой недвижимости
# (управление МКД, аренда нежилого и т.п.)
_NON_SALE_PATTERNS = [
    r"договор.*управлени", r"право заключения договоров управления",
    r"аренда", r"обслуживани", r"право размещения", r"намерение участ",
]
_NON_SALE_RE = re.compile("|".join(_NON_SALE_PATTERNS), re.IGNORECASE)


def _is_residential_lot(text: str) -> bool:
    """True, если лот - это именно продажа квартиры/жилого дома (не земля,
    гараж, нежилое, коммерция, управление МКД, аренда и т.п.)."""
    if not _RES_RE.search(text):
        return False
    if _NON_RESID_RE.search(text):
        # слово "участок", "гараж" и т.п. в тексте лота — это НЕ жильё
        return False
    if _NON_SALE_RE.search(text):
        return False
    return True

# Адреса, относящиеся к Коломне (городской округ, входят населённые пункты)
_COLOMNA_PATTERNS = [
    r"коломн", r"г\.\s*о\.?\s*коломна", r"Коломенский", r"пос\.?\s*коломен",
]
_COL_RE = re.compile("|".join(_COLOMNA_PATTERNS), re.IGNORECASE)

# Кадастровые коды Коломенского городского округа (Московская область).
# 50:34 - Коломенский район/округ; 50:57 - бывший Озёрский район + новоколоменский
# (после объединения) части. Эти коды встречаются в кадастровых номерах лотов.
_COLOMNA_KAD = re.compile(r"\b(50:34|50:57)\b")


def _is_kolomna(text: str) -> bool:
    """True, если текст относится к Коломне (адрес или кадастровый код)."""
    return bool(_COL_RE.search(text) or _COLOMNA_KAD.search(text))


def http_get_json(url: str, timeout: int = 40) -> Any:
    """GET-запрос, возвращает распарсенный JSON."""
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def HTTP_GET(url: str, timeout: int = 40) -> str:
    """GET-запрос, возвращает сырой текст (html/json)."""
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "Chrome/120 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as resp:
        return resp.read().decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Источник 1: torgi.gov.ru
# ---------------------------------------------------------------------------
TORGI_SEARCH = "https://torgi.gov.ru/new/api/public/lotcards/search"
TORGI_LOT = "https://torgi.gov.ru/new/api/public/lotcards/{}"
TORGI_PUBLIC = "https://torgi.gov.ru/new/public/lots/lot/{id}"


def _category_is_residential(category: Optional[Dict]) -> bool:
    if not category:
        return False
    name = (category.get("name") or "").lower()
    code = str(category.get("code") or "")
    # Категория "9" = Жилые помещения (по данным портала)
    if code == "9" or "жил" in name:
        return True
    return False


def collect_torgi(max_pages: int = 25, size_per_page: int = 10, search_text: str = "Коломна") -> List[Dict]:
    """Собирает лоты torgi.gov.ru и отбирает жильё в Коломне.

    Поисковый API torgi не поддерживает серверную фильтрацию по региону/категории,
    но параметр `text` сужает выдачу до совпадающих по адресу/описанию лотов.
    Используем text="Коломна" и далее локально фильтруем жильё.
    """
    results: List[Dict] = []
    seen: set = set()
    for page in range(max_pages):
        params = {"page": page, "size": size_per_page}
        if search_text:
            params["text"] = search_text
        url = TORGI_SEARCH + "?" + urllib.parse.urlencode(params)
        try:
            data = http_get_json(url)
        except Exception as e:
            print(f"[torgi] page {page} error: {e}", file=sys.stderr)
            break
        items = data.get("content", [])
        if not items:
            break
        for it in items:
            lid = it.get("id")
            if not lid or lid in seen:
                continue
            seen.add(lid)
            # категория из списка
            cat = it.get("category") or {}
            name_txt = (it.get("lotName") or "") + " " + (it.get("lotDescription") or "")
            # если в названии прямо "нежилое" - это не наш лот даже если категория жилая
            if "нежил" in name_txt.lower():
                continue
            if not _category_is_residential(cat) and not _is_residential_lot(name_txt):
                continue
            # Достаём полную карточку для адреса, цены, сроков
            try:
                lot = http_get_json(TORGI_LOT.format(lid))
            except Exception as e:
                print(f"[torgi] card {lid} error: {e}", file=sys.stderr)
                continue
            address = lot.get("estateAddress") or lot.get("lotDescription") or ""
            # Фильтр по Коломне
            if not _is_kolomna(address):
                continue
            price = lot.get("priceMin") or lot.get("priceMinExact")
            results.append({
                "id": lid,
                "source": "torgi.gov.ru",
                "lot_number": lot.get("lotNumber"),
                "notice_number": lot.get("noticeNumber"),
                "title": lot.get("lotName"),
                "address": address,
                "price": _to_num(price),
                "bidd_start": lot.get("biddStartTime"),
                "bidd_end": lot.get("biddEndTime"),
                "category": (lot.get("category") or {}).get("name"),
                "url": TORGI_PUBLIC.format(id=lid),
            })
        print(f"[torgi] page {page}: {len(items)} raw, cumulative kolomna {len(results)}")
    return results


def _to_num(v: Any) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        v = v.replace("\u00a0", "").replace(" ", "").replace(",", ".")
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _is_future_date(value: Optional[str], fmt: Optional[str] = None) -> bool:
    """True, если строка даты относится к будущему (ещё не завершилось)."""
    if not value:
        return True  # дата неизвестна - считаем потенциально актуальным
    s = str(value).strip()
    try:
        # ISO формат: 2026-12-21T15:00:00Z или с offset
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        # DD-MM-YYYY
        try:
            d = dt.datetime.strptime(s[:10], "%d-%m-%Y")
        except ValueError:
            return True
    # нормализуем к naive UTC для сравнения
    if d.tzinfo is not None:
        d = d.replace(tzinfo=None) - dt.timedelta(hours=3)  # MSK->UTC приблизительно
    now = dt.datetime.utcnow()
    return d > now


# ---------------------------------------------------------------------------
# Источник 2: TenderGuru (агрегатор торгов, в т.ч. банкротство и реализация)
# ---------------------------------------------------------------------------
TENDERGURU_EXPORT = "https://www.tenderguru.ru/api2.3/export/torgi"


def _extract_address(text: str, fallback: str = "") -> str:
    """Достаёт адрес из названия/описания лота после слов 'адрес', 'адресу',
    'расположен', 'местоположение' и т.п. Иначе возвращает fallback."""
    if not text:
        return fallback
    pats = [
        r"(?:по адресу|адрес:|адресу:|расположен(?:ная|ный|ное)?\s+по адресу)\s*:?\s*([А-ЯЁа-яё0-9.,\-\s/]+?)(?:\.\s|;|\s{2,}|$)",
        r"местонахождение[:\.]?\s*:?\s*([А-ЯЁа-яё0-9.,\-\s/]+?)(?:\.\s|;|\s{2,}|$)",
    ]
    for p in pats:
        m = re.search(p, text, re.IGNORECASE)
        if m:
            a = re.sub(r"\s+", " ", m.group(1)).strip(" .,;")
            if len(a) > 5:
                return a
    # если кадастровый код есть, отдаём фрагмент вокруг него как ориентир
    return fallback


def collect_tenderguru(keywords: List[str] = None) -> List[Dict]:
    """Собирает лоты по ключевым словам. Больше разных формулировок = больше
    охват, т.к. бесплатный API отдаёт до ~10 записей на запрос без пагинации."""
    keywords = keywords or [
        # Коломна / городской округ — разные написания
        "Коломна", "г. Коломна", "Коломенский",
        # виды жилья + Коломна
        "квартира Коломна", "жилой дом Коломна", "жилое помещение Коломна",
        "комната Коломна", "дом Коломна", "доля квартира Коломна",
        # кадастровые коды Коломенского округа (50:34, 50:57)
        "50:34", "50:57", "50:34 квартира", "50:57 квартира",
        # окрестные населённые пункты Коломенского го
        "Черкизово Коломна", "Пески Коломна", "Зарудня Коломна",
        "Непецино Коломна", "Радужный Коломна",
        # покупка жилья на торгах
        "продажа квартира", "торги квартира Московская",
    ]
    results: List[Dict] = []
    seen: set = set()
    consecutive_429 = 0
    for kw in keywords:
        params = {"dtype": "json", "kwords": kw}
        url = TENDERGURU_EXPORT + "?" + urllib.parse.urlencode(params)
        data = None
        last_429 = False
        for attempt in range(4):
            try:
                data = http_get_json(url)
                last_429 = False
                break
            except Exception as e:
                msg = str(e)
                is_429 = "429" in msg
                last_429 = is_429
                print(f"[tenderguru] kw '{kw}' attempt {attempt+1} error: {msg}", file=sys.stderr)
                if is_429 and attempt < 3:
                    time.sleep(5 * (attempt + 1))  # 5, 10, 15 сек
                    continue
                break
        if data is None:
            if last_429:
                consecutive_429 += 1
                if consecutive_429 >= 2:
                    print("[tenderguru] похоже на rate-limit (429), останавливаем опрос", file=sys.stderr)
                    break
            continue
        consecutive_429 = 0
        time.sleep(1.0)  # пауза между запросами, чтобы не получить 429
        for it in (data or []):
            num = it.get("Number")
            key = str(num)
            if key in seen:
                continue
            seen.add(key)
            name = it.get("TorgiName") or ""
            region = it.get("Region") or ""
            # живьё + в Коломне (адрес или кадастровый код 50:34/50:57)
            text = name + " " + region
            if not _is_residential_lot(text):
                continue
            if not _is_kolomna(text):
                continue
            results.append({
                "id": key,
                "source": "TenderGuru",
                "lot_number": num,
                "notice_number": it.get("Number"),
                "title": name,
                "address": _extract_address(name, region) or (name if _COL_RE.search(name) else region),
                "price": _to_num(it.get("Price") or it.get("price")),
                "bidd_start": it.get("Date"),
                "bidd_end": it.get("EndTime"),
                "category": it.get("Category") or "Реализация имущества",
                "url": it.get("TorgInnerLink") or (it.get("TorgiLink") or ""),
            })
        print(f"[tenderguru] kw '{kw}': {len(data)} raw")
    return results


# ---------------------------------------------------------------------------
# Источник 3: tbankrot.ru (агрегатор банкротных торгов, много жилья по Коломне)
# Поиск: https://tbankrot.ru/?search=<слова>. Карточка: /item?id=<id>.
# Полная цена/срок иногда скрыты за регистрацией; берём то, что доступно.
# ---------------------------------------------------------------------------
TBANKROT_BASE = "https://tbankrot.ru"


def _html_text(raw: str) -> str:
    t = re.sub(r"<script.*?</script>", "", raw, flags=re.S)
    t = re.sub(r"<style.*?</style>", "", t, flags=re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    t = _html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


def collect_tbankrot(queries: List[str] = None) -> List[Dict]:
    """Собирает лоты жилья по Коломне с tbankrot.ru.

    Лучший фильтр — кадастровые коды Коломенского округа (50:34, 50:57):
    поиск по ним tbankrot отдаёт коломенское жильё. Слова 'Коломна квартира'
    работают хуже (поиск OR по всей стране)."""
    queries = queries or [
        "50:57", "50:34",
    ]
    results: List[Dict] = []
    seen: set = set()
    for q in queries:
        url = TBANKROT_BASE + "/?" + urllib.parse.urlencode({"search": q})
        try:
            html = HTTP_GET(url)
        except Exception as e:
            print(f"[tbankrot] search '{q}' error: {e}", file=sys.stderr)
            continue
        cards = re.split(r'class="tbk-lot lot_container', html)[1:]
        for card in cards:
            m = re.search(r'data-id="([0-9]+)"', card)
            if not m:
                continue
            lid = m.group(1)
            if lid in seen:
                continue
            # Название берём из tbk-lot__title (атрибут title), не из первой <a>
            t = re.search(r'tbk-lot__title"><a[^>]*title="([^"]*)"', card)
            title = _html.unescape(t.group(1)).strip() if t else ""
            # Описание карточки содержит полный адрес/к-р
            d = re.search(r'tbk-lot__desc[^>]*>(.*?)</div>', card, re.S)
            desc = re.sub(r"<[^>]+>", " ", d.group(1)) if d else ""
            desc = re.sub(r"\s+", " ", _html.unescape(desc)).strip()
            # Решение по жилью/Коломне по названию И описанию
            check = title + " " + desc
            if not _is_kolomna(check):
                continue
            if not _is_residential_lot(check):
                continue
            seen.add(lid)
            # Подробная карточка: адрес, цена, срок (могут быть скрыты)
            detail = ""
            try:
                detail = HTTP_GET(f"{TBANKROT_BASE}/item?id={lid}")
            except Exception as e:
                print(f"[tbankrot] item {lid} error: {e}", file=sys.stderr)
            txt = _html_text(detail) if detail else _html_text(card)
            addr_m = re.search(r"Адрес[:\.]*\s*(.*?)\s*(?:\d{2,}|\bруб\b|₽|текущая|торг|куп|перейт|о проект|авториз|вход|$)", txt)
            # Цена: ищем текущую/начальная цену; допускаем ₽ и "руб"
            price_m = (
                re.search(r"текущая\s+цена\s*:?\s*([\d.\s]+?)\s*(?:₽|руб)", txt)
                or re.search(r"Начальная\s+цена[^\d]{0,25}([\d.\s]+?)\s*(?:₽|руб)", txt)
                or re.search(r"([\d][\d\s.,]{3,}?)\s*(?:₽|руб)", txt)
            )
            end_m = re.search(r"(?:Окончание|Завершение|Дата окончания|Торги до)[:\.]?\s*([0-9]{2}\.[0-9]{2}\.[0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2})", txt)
            addr = (_html.unescape(addr_m.group(1)).strip() if addr_m
                    else (title if _is_kolomna(title) else desc))
            # режем адрес на первом мусорном слове
            for stop in ("Анализ", "Для просмотра", "Авторизац", "Войти", "О проекте",
                         "текущая цена", "минимальная цена", "Шаг", "Задаток"):
                idx = addr.find(stop)
                if idx > 0:
                    addr = addr[:idx].rstrip(" ,.;:,")
                    break
            addr = re.sub(r"\s+", " ", addr).strip()[:180]
            results.append({
                "id": "tb_" + lid,
                "source": "tbankrot.ru",
                "lot_number": lid,
                "notice_number": lid,
                "title": title or addr,
                "address": addr,
                "price": _to_num(price_m.group(1)) if price_m else None,
                "bidd_start": None,
                "bidd_end": (end_m.group(1) if end_m else None),
                "category": "Банкротство / арестованное имущество",
                "url": f"{TBANKROT_BASE}/item?id={lid}",
            })
        print(f"[tbankrot] query '{q}': {len(cards)} raw cards, kept {len([r for r in results if r['source']=='tbankrot.ru'])}")
    return results


# ---------------------------------------------------------------------------
# Источник 4: LotScan (lotscan.ru) — открытый JSON API (POST /lot/getByFilter)
# Агрегирует ЕФРСБ, ГИС Торги и площадки; отдаёт адрес, цену, к/н, номер лота.
# ---------------------------------------------------------------------------
LOTSCAN_API = "https://api.lotscan.ru/lot/getByFilter"
LOTSCAN_LOT_URL = "https://lotscan.ru/lot/{id}"


def _lotscan_post(body: dict) -> dict:
    hd = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://lotscan.ru",
        "Referer": "https://lotscan.ru/",
    }
    req = urllib.request.Request(
        LOTSCAN_API, data=json.dumps(body).encode("utf-8"), headers=hd, method="POST")
    with urllib.request.urlopen(req, timeout=30, context=CTX) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def collect_lotscan(keyword: str = "Коломна",
                    statuses: List[str] = None) -> List[Dict]:
    """Собирает активные жилые лоты Коломны из LotScan."""
    if statuses is None:
        statuses = ["active", "bidding", "announced"]
    results: List[Dict] = []
    seen: set = set()
    offset = 0
    page_size = 50
    while True:
        try:
            d = _lotscan_post({
                "keyword": keyword, "statuses": statuses,
                "limit": page_size, "offset": offset,
            })
        except Exception as e:
            print(f"[lotscan] error: {e}", file=sys.stderr)
            break
        payload = (d or {}).get("data") or {}
        items = payload.get("data") or []
        total = payload.get("total") or 0
        for it in items:
            lid = it.get("id")
            if not lid or lid in seen:
                continue
            seen.add(lid)
            title = it.get("title") or ""
            desc = it.get("description") or ""
            addr = it.get("address") or ""
            kad = it.get("cadastral_number") or ""
            text = " ".join([title, desc, addr, kad])
            # только жильё (квартиры/дома), только Коломна.
            # На LotScan поле property_type ненадёжно (землю помечают как apartments),
            # поэтому решаем по тексту: в названии/описании должно быть упоминание
            # квартиры/жилого помещения/жилого дома/комнаты и НЕ быть земли/гаража.
            headline = title + " " + desc[:300]
            # не жильё по названию — сразу мимо (участок/гараж/нежилое)
            if _NON_RESID_RE.search(title):
                continue
            if _NON_SALE_RE.search(headline):
                continue
            is_res = bool(_RES_RE.search(title) or _RES_RE.search(desc[:300]))
            if not is_res and it.get("category") == "residential" and "кв." in addr:
                is_res = True  # название без слова "квартира", но адрес с кв. N
            if not is_res:
                continue
            if not (_is_kolomna(addr) or _is_kolomna(desc) or _is_kolomna(kad)):
                continue
            price = it.get("starting_price") or it.get("current_price")
            if price in ("__auth_required", ""):
                price = None
            results.append({
                "id": "ls_" + str(lid),
                "source": "LotScan",
                "lot_number": it.get("lot_number"),
                "notice_number": it.get("trade_number") or it.get("lot_number"),
                "title": title or addr,
                "address": addr or desc[:180],
                "price": _to_num(price),
                "bidd_start": it.get("auction_start_date") if it.get("auction_start_date") != "__auth_required" else None,
                "bidd_end": it.get("application_deadline") if it.get("application_deadline") != "__auth_required" else None,
                "category": "Банкротство / арестованное имущество",
                "url": LOTSCAN_LOT_URL.format(id=lid),
            })
        print(f"[lotscan] offset {offset}: got {len(items)} of {total}, kept {len(results)}")
        offset += page_size
        if offset >= total or not items:
            break
    return results


# ---------------------------------------------------------------------------
# Сборка и сортировка
# ---------------------------------------------------------------------------
def collect_all(use_torgi: bool = True, use_tenderguru: bool = True,
                use_tbankrot: bool = True, use_lotscan: bool = True,
                active_only: bool = True) -> List[Dict]:
    """Собирает лоты из всех источников. active_only=True исключает лоты,
    приём заявок по которым уже завершился."""
    lots: List[Dict] = []
    if use_lotscan:
        lots.extend(collect_lotscan())
    if use_torgi:
        lots.extend(collect_torgi())
    if use_tenderguru:
        lots.extend(collect_tenderguru())
    if use_tbankrot:
        lots.extend(collect_tbankrot())
    # дедупликация по id
    uniq: Dict[str, Dict] = {}
    for l in lots:
        key = str(l.get("id") or l.get("lot_number"))
        if key not in uniq:
            uniq[key] = l
    # межъисточниковая дедупликация: один и тот же лот может прийти из
    # tbankrot и LotScan. Сравниваем по цене + хвосту адреса (улица/дом/квартира).
    def _addr_key(l: Dict) -> Optional[tuple]:
        price = l.get("price")
        if not price:
            return None
        addr = (l.get("address") or "").lower()
        m = re.search(r"(?:ул\.?|улица|ш\.?|шоссе|пер\.?|переулок|проезд|б-р|бульвар|наб\.?)\s*([а-яё0-9\-]+)", addr)
        street = m.group(1) if m else ""
        h = re.search(r"д\.?\s*(\d+[а-я]?)", addr)
        house = h.group(1) if h else ""
        # у части источников номер дома может обрезаться — тогда ключ по улице
        return (round(price), street or house)
    out = []
    seen_addr = set()
    for l in uniq.values():
        ak = _addr_key(l)
        if ak and ak in seen_addr:
            continue
        if ak:
            seen_addr.add(ak)
        out.append(l)
    if active_only:
        out = [l for l in out if _is_future_date(l.get("bidd_end"))]
    # сортировка по цене (без цены - в конец), от дешевле к дороже
    out.sort(key=lambda l: (l.get("price") is None, l.get("price") or 0))
    return out


def _html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def format_report(lots: List[Dict], date: Optional[str] = None, html: bool = True) -> str:
    """Формирует отчёт. html=True -> HTML-теги для Telegram parse_mode=HTML."""
    date = date or dt.date.today().isoformat()
    if html:
        h = _html_escape
        lines = [f"<b>🏠 Торги жильё • Коломна • {date}</b>", ""]
        if not lots:
            lines.append("Лотов не найдено. Проверьте источники/доступ.")
            return "\n".join(lines)
        lines.append(f"Найдено лотов: <b>{len(lots)}</b>")
        lines.append("")
        for i, l in enumerate(lots, 1):
            price = l.get("price")
            price_str = f"{price:,.0f} ₽".replace(",", " ") if price else "цена н/у"
            end = l.get("bidd_end") or "срок н/у"
            addr = (l.get("address") or "адрес н/у").strip()
            title = (l.get("title") or "").strip() or addr
            lines.append(f"{i}. <b>{h(title[:140])}</b>")
            lines.append(f"   Адрес: {h(addr[:220])}")
            lines.append(f"   Цена: <b>{h(price_str)}</b> | Окончание: {h(str(end))}")
            lines.append(f"   Лот №{h(str(l.get('lot_number')))} | {h(str(l.get('source')))}")
            url = l.get("url")
            if url:
                lines.append(f"   📎 <a href=\"{_html_escape(url)}\">{_html_escape('открыть лот')}</a>")
            lines.append("")
        return "\n".join(lines)
    # plain text (без HTML)
    lines = [f"Торги жилье - Коломна - {date}", ""]
    if not lots:
        lines.append("Лотов не найдено.")
        return "\n".join(lines)
    lines.append(f"Найдено лотов: {len(lots)}")
    lines.append("")
    for i, l in enumerate(lots, 1):
        price = l.get("price")
        price_str = f"{price:,.0f} ₽".replace(",", " ") if price else "цена н/у"
        end = l.get("bidd_end") or "срок н/у"
        addr = (l.get("address") or "адрес н/у").strip()
        title = (l.get("title") or "").strip() or addr
        lines.append(f"{i}. {title[:140]}")
        lines.append(f"   Адрес: {addr[:220]}")
        lines.append(f"   Цена: {price_str} | Окончание: {end}")
        lines.append(f"   Лот №{l.get('lot_number')} | {l.get('source')}")
        url = l.get("url")
        if url:
            lines.append(f"   Ссылка: {url}")
        lines.append("")
    return "\n".join(lines)


def save_report(lots: List[Dict], out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(out_dir, f"kolomna_lots_{ts}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"generated": ts, "count": len(lots), "lots": lots},
                  f, ensure_ascii=False, indent=2)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description="Сбор лотов жилья по Коломне")
    ap.add_argument("--no-torgi", action="store_true", help="не собирать torgi.gov.ru")
    ap.add_argument("--no-tenderguru", action="store_true", help="не собирать TenderGuru")
    ap.add_argument("--no-tbankrot", action="store_true", help="не собирать tbankrot.ru")
    ap.add_argument("--no-lotscan", action="store_true", help="не собирать lotscan.ru")
    ap.add_argument("--out", default="report", help="папка для JSON-отчёта")
    ap.add_argument("--json", action="store_true", help="вывести только JSON")
    args = ap.parse_args()

    lots = collect_all(use_torgi=not args.no_torgi,
                       use_tenderguru=not args.no_tenderguru,
                       use_tbankrot=not args.no_tbankrot,
                       use_lotscan=not args.no_lotscan)
    if args.json:
        print(json.dumps({"count": len(lots), "lots": lots}, ensure_ascii=False, indent=2))
        return 0
    report = format_report(lots)
    print(report)
    path = save_report(lots, args.out)
    print(f"\n[info] JSON сохранён: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())