#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Получение chat_id (личный или группы) через бота.

Как получить ID группы:
  1. Добавьте бота в группу (через @username бота).
  2. Отправьте в группу любое сообщение (например, /start).
  3. Запустите:  python get_chat_id.py --token ВАШ_ТОКЕН
  4. Скрипт выведет список последних чатов с их id.

Использование:
    python get_chat_id.py --token 123456:ABC...
"""

import argparse
import json
import sys

from tg_send import get_updates


def main() -> int:
    ap = argparse.ArgumentParser(description="Получить chat_id из апдейтов бота")
    ap.add_argument("--token", required=True, help="токен бота")
    args = ap.parse_args()

    updates = get_updates(args.token)
    if not updates:
        print("Нет апдейтов. Добавьте бота в группу и отправьте туда сообщение, затем повторите.")
        return 1

    seen = {}
    for u in updates:
        msg = u.get("message") or u.get("my_chat_member", {}).get("chat") or {}
        if "chat" in u.get("message", {}):
            chat = u["message"]["chat"]
        elif "chat" in u:
            chat = u["chat"]
        else:
            chat = msg if "id" in msg else None
        if chat is None:
            continue
        cid = chat.get("id")
        if cid in seen:
            continue
        seen[cid] = {
            "chat_id": cid,
            "type": chat.get("type"),
            "title": chat.get("title"),
            "username": chat.get("username"),
        }
    if not seen:
        print("Не удалось найти chat. Попросите бота добавить в группу и отправьте сообщение.")
        return 1
    for c in seen.values():
        label = c.get("title") or c.get("username") or ""
        print(f"{(c['type']):<10} chat_id={c['chat_id']}  {label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())