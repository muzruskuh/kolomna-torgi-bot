# -*- coding: utf-8 -*-
"""
kolomna_torgi_bot_fixed.py — каркас опроса источников для GitHub Actions.
Каждый источник изолирован в try/except: падение одного не убивает остальные.
Результат — сводка в stdout (попадает в GitHub Step Summary, если вызвать с run).
"""

import json
import os
import re
import time
from html import unescape as html_unescape
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import quote

# ---------- базовые ----------
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/json,application/xhtml+xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Connection": "close",
}

def http_get(url, timeout=60, retries=2, headers=None):
    """GET с ретраями и щедрым таймаутом (госсайты бывают медленные).

    Ретраим только временные сбои: 429, 5xx, таймауты, обрыв соединения.
    4xx (401/403/404/451) — постоянный отказ, повторять бессмысленно.
    """
    h = dict(HEADERS)
    if headers:
        h.update(headers)
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = Request(url, headers=h)
            with urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except HTTPError as e:
            last_err = e
            if e.code not in (429, 500, 502, 503, 504):
                raise
            time.sleep(5 * (attempt + 1))
        except (URLError, TimeoutError, OSError) as e:
            last_err = e
            time.sleep(5 * (attempt + 1))
    raise last_err

LOTS = {
    "Пионерская 54, кв.167 (62.6 м2)": {"kadastr": "50:57:0030601:1000"},
    "Пионерская 54, кв.171 (43.6 м2)": {"kadastr": "50:57:0030601:1101",
                                        "cdt": "https://torgi.cdtrf.ru/trades/389494"},
    "Пионерская 54, кв.172 (43.3 м2)": {"kadastr": "50:57:0030601:1062"},
    "Шилова 4, кв.9":                  {"kadastr": "50:57:0030602:749"},
    "Малышева 16, кв.18":              {"kadastr": "50:57:0000000:17423"},
    "Ленина 44, кв.14":                {"kadastr": None},
}
DEBTOR_INN = "502238694063"   # Ларин А.В.
STATE_FILE = "state.json"

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_state(st):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)

# ---------- 1. ЦДТ (проверено: обычный GET работает) ----------
def poll_cdt():
    out = {}
    for name, meta in LOTS.items():
        url = meta.get("cdt")
        if not url:
            continue
        try:
            html = http_get(url).decode("utf-8", "ignore")
            # значения лежат внутри HTML-тегов: сначала превращаем разметку в текст
            text = re.sub(r"<[^>]+>", " ", html)
            text = re.sub(r"\s+", " ", html_unescape(text))
            price = re.search(r"Начальная цена\s*([\d\s]{3,15}(?:,\d{2})?)\s*₽", text)
            dates = re.search(r"Период приема заявок:\s*с\s*([\d.]+ [\d:]+)\s*по\s*([\d.]+ [\d:]+)", text)
            trade_date = re.search(r"Дата и время торгов:\s*([\d.]+ [\d:]+)", text)
            winner = re.search(r"Победитель:\s*([А-ЯЁа-яё\s-]{3,60}?)\s", text)
            out[name] = {
                "источник": "ЦДТ",
                "начальная цена": price.group(1).replace("\u00a0", " ").strip() if price else None,
                "прием заявок": " — ".join(dates.groups()) if dates else None,
                "торги": trade_date.group(1) if trade_date else None,
                "победитель": winner.group(1).strip() if winner else None,
                "url": url,
            }
        except Exception as e:
            out[name] = {"источник": "ЦДТ", "ошибка": repr(e)}
    return out

# ---------- 2. ЕФРСБ / Федресурс (открытые backend-эндпоинты, без ключа) ----------
def poll_efrsb():
    """ЕФРСБ через открытый backend.

    Проверено: без заголовков Origin/Referer/X-Requested-With сервер отдаёт 403.
    Формат ответа — {"pageData": [...], "found": N} (не "data").
    """
    res = {}
    hdrs = {
        "Accept": "application/json",
        "Origin": "https://fedresurs.ru",
        "Referer": "https://fedresurs.ru/",
        "X-Requested-With": "XMLHttpRequest",
    }
    try:
        url = f"https://fedresurs.ru/backend/persons?code={DEBTOR_INN}&limit=15&offset=0"
        data = json.loads(http_get(url, headers=hdrs))
        items = (data or {}).get("pageData") or []
        res["поиск по ИНН"] = f"вернулось записей: {len(items)} (found={data.get('found')})"
        matched = [x for x in items if str(x.get("inn") or "") == DEBTOR_INN]
        res["совпадений по ИНН"] = len(matched)
        if matched:
            guid = matched[0].get("guid")
            res["guid"] = guid
            pub_url = (f"https://fedresurs.ru/backend/companies/{guid}/publications"
                       f"?limit=15&offset=0")
            try:
                pubs = json.loads(http_get(pub_url, headers=hdrs))
                res["публикаций"] = (len(pubs.get("pageData", []))
                                     if isinstance(pubs, dict) else len(pubs))
                res["url_публикаций"] = pub_url
            except Exception as e:
                res["публикации_ошибка"] = repr(e)
        else:
            res["подсказка"] = ("параметр code= не фильтрует по ИНН: вернулись чужие "
                                "записи; нужен другой способ поиска (например, "
                                "поиск по ФИО/СНИЛС или Checko API с ключом)")
    except Exception as e:
        res["ошибка"] = repr(e)
    return res

# ---------- 3. ГИС Торги (перебор известных эндпоинтов, лог выжившего) ----------
def poll_torgi():
    """Проверено: рабочий путь — /new/api/public/lotcards/search?text=...&page=0&size=10
    (принимает и offset/limit). Отдаёт JSON с лотами, включая завершённые."""
    res = {"эндпоинты": {}}
    kn_list = [m["kadastr"] for m in LOTS.values() if m["kadastr"]]
    candidates = [
        "https://torgi.gov.ru/new/api/public/lotcards/search?text={q}&page=0&size=10",
        ("https://torgi.gov.ru/new/api/public/lotcards/export/excel"
         "?lotStatus=PUBLISHED&text={q}"),
    ]
    for kn in kn_list:
        q = quote(kn)
        for tpl in candidates:
            url = tpl.format(q=q)
            try:
                body = http_get(url, retries=1)
                is_json = body[:1] == b"{"
                entry = {"url": url, "status": "OK" if body else "пусто"}
                if is_json:
                    try:
                        j = json.loads(body.decode("utf-8", "replace"))
                        entry["всего"] = j.get("totalElements")
                        entry["статусы"] = [
                            (c.get("lotNumber"), c.get("lotStatus"))
                            for c in (j.get("content") or [])[:3]
                        ]
                    except Exception:
                        pass
                res["эндпоинты"][kn] = entry
                break
            except Exception as e:
                res["эндпоинты"][kn] = {"url": url, "ошибка": repr(e)}
    return res

# ---------- 4. Фабрикант (trade-feed: экспорт торговых процедур) ----------
def poll_fabrikant():
    res = {}
    for tpl in [
        "https://www.fabrikant.ru/trade-feed/?action=export_trade_list&output_format=json"
        "&search_type=auction&text={q}",
        "https://www.fabrikant.ru/trade-feed/?action=xml_export_auctions&date="
        + time.strftime("%d.%m.%Y") + "&with_meta=1",
    ]:
        url = tpl.format(q=quote("Малышева Коломна")) if "{q}" in tpl else tpl
        try:
            body = http_get(url, retries=1)
            res[url] = "OK, байт: %d, начало: %s" % (len(body), body[:100].decode("utf-8", "ignore"))
        except Exception as e:
            res[url] = "ошибка: " + repr(e)
    return res

# ---------- 5. Сбер-А (правильный хост: utp.sberbank-ast.ru) ----------
def poll_sber():
    res = {}
    # bankruptcy.sberbank-ast.ru — устаревший хост (у Дипсика из-за него таймаут)
    # рабочий адрес секции банкротства: utp.sberbank-ast.ru/Bankruptcy/
    url = "https://utp.sberbank-ast.ru/Bankruptcy/Notice/Search?searchString=" \
          + quote("Пионерская")
    try:
        body = http_get(url, retries=1)
        res[url] = "OK, байт: %d" % len(body)
    except Exception as e:
        res[url] = "ошибка: " + repr(e)
    return res

# ---------- 6. Checko (опционально, если задан ключ через секрет) ----------
def poll_checko():
    key = os.environ.get("CHECKO_API_KEY")
    if not key:
        return {"статус": "ключ не задан — добавьте CHECKO_API_KEY в Secrets репозитория "
                          "(бесплатная регистрация на checko.ru, 100 запросов/сутки)"}
    url = (f"https://api.checko.ru/v2/fedresurs?key={key}"
           f"&inn={DEBTOR_INN}&date_from=2026-11-01&date_to=2026-12-19")
    try:
        data = json.loads(http_get(url, retries=1))
        return {"сообщений": len(data.get("data", {}).get("items", [])),
                "ключ работает": True}
    except Exception as e:
        return {"ошибка": repr(e)}

# ---------- главная ----------
def run():
    state = load_state()
    report = {"ЦДТ": poll_cdt(),
              "ЕФРСБ": poll_efrsb(),
              "ГИС Торги": poll_torgi(),
              "Фабрикант": poll_fabrikant(),
              "Сбер-А": poll_sber(),
              "Checko": poll_checko()}
    # простая дифф-логика по строкам
    snapshot = json.dumps(report, ensure_ascii=False, sort_keys=True)
    changed = state.get("hash") != snapshot
    save_state({"hash": snapshot, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "report": report})
    print("=== СВОДКА ОПРОСА (hash changed: %s) ===" % changed)
    print(json.dumps(report, ensure_ascii=False, indent=1))

if __name__ == "__main__":
    run()
