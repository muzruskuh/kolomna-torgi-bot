#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Оркестратор: ежедневно собирает лоты по Коломне и шлёт отчёт в Telegram.

Использование (на сервере, для независимой от ПК рассылки):
    python3 runner.py --config config.json

config.json:
{
    "telegram_token": "123456:ABC...",
    "chat_id": "-1001234567890",
    "sources": {"torgi": true, "tenderguru": true},
    "report_dir": "report"
}

Можно запускать по cron (каждый день) либо через `--daemon` (бесконечный цикл).
"""

import argparse
import datetime as dt
import inspect
import json
import logging
import os
import sys
import time

from torgi_collector import collect_all, format_report, save_report
from tg_send import send_message, get_me

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("runner")


def load_config(path: str) -> dict:
    can_load = False
    cfg = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        can_load = True
    # Переменные окружения имеют приоритет (используются GitHub Actions)
    # Токен и chat_id берите из секретов, не из репозитория.
    token = os.environ.get("TG_TOKEN") or cfg.get("telegram_token")
    chat = os.environ.get("TG_CHAT_ID") or cfg.get("chat_id")
    if not token:
        raise ValueError("TG_TOKEN (или telegram_token) не задан")
    if not chat:
        raise ValueError("TG_CHAT_ID (или chat_id) не задан")
    cfg = dict(cfg)
    cfg["telegram_token"] = token
    cfg["chat_id"] = chat
    return cfg


def run_once(cfg: dict) -> dict:
    src = cfg.get("sources", {})
    kwargs = dict(
        use_torgi=src.get("torgi", True),
        use_tenderguru=src.get("tenderguru", True),
        use_tbankrot=src.get("tbankrot", True),
        use_lotscan=src.get("lotscan", True),
        use_cdtrf=src.get("cdtrf", True),
        active_only=cfg.get("active_only", True),
    )
    # Совместимость: если в репозитории старая версия torgi_collector.py,
    # она не знает часть флагов — передаём только известные параметры.
    try:
        known = inspect.signature(collect_all).parameters
        kwargs = {k: v for k, v in kwargs.items() if k in known}
    except (TypeError, ValueError):
        pass
    lots = collect_all(**kwargs)

    # state-дифф: что нового и что изменилось с прошлого прогона
    format_alert = None
    try:
        from torgi_collector import diff_state, save_state, format_diff, format_alert
        diff = diff_state(lots)
        save_state(lots)
        log.info("state: new=%d changed=%d", len(diff.get("new", [])), len(diff.get("changed", [])))
    except Exception as e:  # старая версия collector — работаем без диффа
        diff, format_diff, format_alert = {"new": [], "changed": []}, None, None
        log.warning("state diff unavailable: %s", e)

    # Короткое отдельное уведомление о новых лотах и изменениях
    if format_alert is not None and (diff.get("new") or diff.get("changed")):
        alert = format_alert(diff)
        if alert:
            send_message(cfg["telegram_token"], cfg["chat_id"], alert, parse_mode="HTML")
            log.info("alert sent: new=%d changed=%d",
                     len(diff.get("new", [])), len(diff.get("changed", [])))

    report = format_report(lots)
    if format_diff is not None and (diff.get("new") or diff.get("changed")):
        report += "\n" + format_diff(diff)
    try:
        from torgi_collector import SOURCE_LOG
        if SOURCE_LOG:
            log.info("sources: %s", "; ".join(
                f"{s['source']}={'ok' if s['ok'] else 'fail'}:{s['count']}" for s in SOURCE_LOG))
    except Exception:
        pass
    send_message(cfg["telegram_token"], cfg["chat_id"], report, parse_mode="HTML")
    path = save_report(lots, cfg.get("report_dir", "report"))
    log.info("sent %d lots, report saved %s", len(lots), path)
    return {"count": len(lots), "path": path, "new": len(diff.get("new", [])),
            "changed": len(diff.get("changed", []))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--daemon", action="store_true",
                    help="запускать в бесконечном цикле раз в N часов")
    ap.add_argument("--interval-hours", type=float, default=24.0)
    ap.add_argument("--test", action="store_true",
                    help="только проверить токен бота и связь")
    args = ap.parse_args()

    cfg = load_config(args.config)
    # Проверка токена
    try:
        me = get_me(cfg["telegram_token"])
        log.info("bot: @%s", me.get("username"))
    except Exception as e:
        log.error("bot auth failed: %s", e)
        return 1

    if args.test:
        log.info("token OK")
        return 0

    if args.daemon:
        interval = args.interval_hours * 3600
        log.info("daemon mode, interval %.0f h", args.interval_hours)
        while True:
            try:
                run_once(cfg)
            except Exception as e:
                log.error("run failed: %s", e)
            time.sleep(interval)
    else:
        try:
            res = run_once(cfg)
            log.info("done. count=%s", res["count"])
        except Exception as e:
            log.error("run failed: %s", e)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())