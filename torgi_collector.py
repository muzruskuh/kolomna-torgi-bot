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

# Ключевые слова для определения "жилого" лота по названию/описанию
_RESIDENTIAL_PATTERNS = [
    r"квартир", r"жил(о|ое|ого|ом|ых|ая)?\s*(помещен|дома|дом\b)", r"жилой дом",
    r"жилое помещение", r"\bдом\b", r"комнат", r"таунхаус", r"квартирный",
]
_RES_RE = re.compile("|".join(_RESIDENTIAL_PATTERNS), re.IGNORECASE)

# Исключаем лоты, которые выглядят как жильё, но не являются покупкой недвижимости
# (управление МКД, аренда нежилого и т.п.)
_NON_SALE_PATTERNS = [
    r"договор.*управлени", r"право заключения договоров управления",
    r"аренда нежилого", r"нежилое помещение", r"нежилого ", r"нежилое",
    r"обслуживани",
]
_NON_SALE_RE = re.compile("|".join(_NON_SALE_PATTERNS), re.IGNORECASE)


def _is_residential_lot(text: str) -> bool:
    """True, если лот - это именно продажа жилого объекта (не управление/обслуживание)."""
    if not _RES_RE.search(text):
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


def collect_tenderguru(keywords: List[str] = None) -> List[Dict]:
    """Собирает лоты по ключевым словам (Коломна, квартира и т.п.)."""
    keywords = keywords or [
        "квартира Коломна", "жилой дом Коломна", "жилое помещение Коломна",
        "квартира 50:57", "квартира 50:34",
    ]
    results: List[Dict] = []
    seen: set = set()
    for kw in keywords:
        params = {"dtype": "json", "kwords": kw}
        url = TENDERGURU_EXPORT + "?" + urllib.parse.urlencode(params)
        try:
            data = http_get_json(url)
        except Exception as e:
            print(f"[tenderguru] kw '{kw}' error: {e}", file=sys.stderr)
            continue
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
                "address": region,
                "price": _to_num(it.get("Price") or it.get("price")),
                "bidd_start": it.get("Date"),
                "bidd_end": it.get("EndTime"),
                "category": it.get("Category") or "Реализация имущества",
                "url": it.get("TorgInnerLink") or (it.get("TorgiLink") or ""),
            })
        print(f"[tenderguru] kw '{kw}': {len(data)} raw")
    return results


# ---------------------------------------------------------------------------
# Сборка и сортировка
# ---------------------------------------------------------------------------
def collect_all(use_torgi: bool = True, use_tenderguru: bool = True,
                active_only: bool = True) -> List[Dict]:
    """Собирает лоты из всех источников. active_only=True исключает лоты,
    приём заявок по которым уже завершился."""
    lots: List[Dict] = []
    if use_torgi:
        lots.extend(collect_torgi())
    if use_tenderguru:
        lots.extend(collect_tenderguru())
    # дедупликация по id
    uniq: Dict[str, Dict] = {}
    for l in lots:
        key = str(l.get("id") or l.get("lot_number"))
        if key not in uniq:
            uniq[key] = l
    out = list(uniq.values())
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
    ap.add_argument("--out", default="report", help="папка для JSON-отчёта")
    ap.add_argument("--json", action="store_true", help="вывести только JSON")
    args = ap.parse_args()

    lots = collect_all(use_torgi=not args.no_torgi, use_tenderguru=not args.no_tenderguru)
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