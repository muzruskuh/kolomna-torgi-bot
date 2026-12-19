#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Отправка отчёта в Telegram через Bot API."""

import json
import logging
import os
import sys
import time
import urllib.parse
import urllib.request

log = logging.getLogger("tg_send")

# На этой машине TLS перехватывается фильтрующим прокси — отключаем проверку
# сертификата (как в torgi_collector). На реальном сервере включить verify.
import ssl
_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE

API = "https://api.telegram.org/bot{token}/{method}"


def _call(token: str, method: str, payload: dict, timeout: int = 40) -> dict:
    url = API.format(token=token, method=method)
    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_me(token: str) -> dict:
    res = _call(token, "getMe", {})
    if not res.get("ok"):
        raise RuntimeError(f"getMe failed: {res}")
    return res["result"]


def get_updates(token: str, timeout: int = 15) -> list:
    """Возвращает список апдейтов (полезно для получения chat_id группы)."""
    res = _call(token, "getUpdates", {"timeout": timeout})
    if not res.get("ok"):
        raise RuntimeError(f"getUpdates failed: {res}")
    return res["result"]


def send_message(token: str, chat_id: str, text: str, parse_mode: str = "HTML",
                 max_len: int = 4000) -> None:
    """Отправляет сообщение, разбивая длинный текст на части."""
    # Telegram лимит одного сообщения ~4096 символов
    parts = [text[i:i + max_len] for i in range(0, len(text), max_len)] or [""]
    for part in parts:
        payload = {"chat_id": chat_id, "text": part}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        res = _call(token, "sendMessage", payload)
        if not res.get("ok"):
            raise RuntimeError(f"sendMessage failed: {json.dumps(res, ensure_ascii=False)[:300]}")
        time.sleep(0.5)  # soft rate-limit


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Отправка текста в Telegram")
    ap.add_argument("--token", required=True, help="токен бота")
    ap.add_argument("--chat", required=True, help="chat_id получателя (личный или группы)")
    ap.add_argument("--text", required=True, help="текст сообщения")
    ap.add_argument("--no-html", action="store_true", help="отправить как обычный текст")
    args = ap.parse_args()

    parse_mode = "HTML" if not args.no_html else None
    try:
        send_message(args.token, args.chat, args.text, parse_mode=parse_mode)
        print("sent ok")
        return 0
    except Exception as e:
        print(f"send error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())