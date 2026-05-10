#!/usr/bin/env python3
"""Telegram text-message sender.

Behaviour summary (full rationale lives in SKILL.md gotchas):

* Body cap = 4096 chars (Telegram); over the cap is truncated with "…".
* ``parse_mode`` defaults to Markdown. Pass ``--parse-mode None`` when
  the body contains raw ``_ * [ ]`` from variable interpolation —
  Telegram rejects malformed Markdown with 400.
* Bot API base URL via ``TELEGRAM_API_BASE`` (defaults to cloud
  endpoint); identical to ``send_file.py`` so a self-hosted server
  works for both.
* SOCKS proxy detection: ambient ``HTTP_PROXY=socks5://...`` will be
  picked up by ``requests`` even though system ``pysocks`` is missing
  on most boxes; we detect the prefix and fall back to a known-good
  HTTP proxy at ``127.0.0.1:7890`` (mihomo) instead of failing.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Any

import requests

try:
    from dotenv import load_dotenv
except ImportError:  # noqa: BLE001
    def load_dotenv(path: str | None = None) -> None:  # type: ignore[no-redef]
        return None


logger = logging.getLogger(__name__)

MAX_TEXT_CHARS = 4096
DEFAULT_TIMEOUT = 30


def _api_base() -> str:
    return os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")


def load_credentials() -> tuple[str, str]:
    env_paths = [
        Path.cwd() / ".env",
        Path(__file__).parent.parent / ".env",
        Path.home() / ".env",
    ]
    for env_path in env_paths:
        if env_path.exists():
            load_dotenv(env_path)
            break
    else:
        load_dotenv()
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not bot_token:
        print("错误: 缺少 TELEGRAM_BOT_TOKEN")
        sys.exit(1)
    if not chat_id:
        print("错误: 缺少 TELEGRAM_CHAT_ID")
        sys.exit(1)
    return bot_token, chat_id


def _resolve_proxies() -> dict[str, str] | None:
    """Translate ambient SOCKS proxy to mihomo HTTP, otherwise None."""
    http_proxy = os.getenv("HTTP_PROXY", "") or os.getenv("http_proxy", "")
    if http_proxy.lower().startswith("socks"):
        return {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
    return None


def _truncate(text: str) -> str:
    if len(text) <= MAX_TEXT_CHARS:
        return text
    return text[: MAX_TEXT_CHARS - 1] + "…"


def send_message(
    text: str,
    *,
    bot_token: str,
    chat_id: str,
    parse_mode: str | None = "Markdown",
    disable_notification: bool = False,
) -> dict[str, Any]:
    url = f"{_api_base()}/bot{bot_token}/sendMessage"
    data: dict[str, Any] = {
        "chat_id": chat_id,
        "text": _truncate(text),
        "disable_notification": disable_notification,
    }
    if parse_mode:
        data["parse_mode"] = parse_mode

    proxies = _resolve_proxies()

    try:
        r = requests.post(url, data=data, timeout=DEFAULT_TIMEOUT, proxies=proxies)
        r.raise_for_status()
        result = r.json()
        if not result.get("ok"):
            print(f"错误: Telegram API 返回失败: {result.get('description', '未知错误')}")
            sys.exit(1)
        print("OK  message_id=", result["result"].get("message_id"))
        return result
    except requests.exceptions.Timeout:
        print("错误: 请求超时")
        sys.exit(1)
    except requests.exceptions.ConnectionError:
        print("错误: 无法连接 Telegram")
        sys.exit(1)
    except requests.exceptions.HTTPError as e:
        try:
            err = e.response.json()
            print(f"错误: HTTP {err.get('error_code')} — {err.get('description')}")
        except (ValueError, AttributeError):
            print(f"错误: HTTP {e}")
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="通过 Telegram Bot 发送文本消息",
        epilog="示例: python send_message.py '完成 ✓' --parse-mode HTML",
    )
    parser.add_argument("message", help="消息内容（>4096 字符自动截断）")
    parser.add_argument(
        "--parse-mode",
        choices=["Markdown", "HTML", "None"],
        default="Markdown",
        help="消息解析模式 (默认: Markdown)",
    )
    parser.add_argument(
        "--silent",
        action="store_true",
        help="静默发送（不发送通知音）",
    )
    args = parser.parse_args()

    bot_token, chat_id = load_credentials()
    parse_mode: str | None = None if args.parse_mode == "None" else args.parse_mode
    send_message(
        args.message,
        bot_token=bot_token,
        chat_id=chat_id,
        parse_mode=parse_mode,
        disable_notification=args.silent,
    )


if __name__ == "__main__":
    main()
