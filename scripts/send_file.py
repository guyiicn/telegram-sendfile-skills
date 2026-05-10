#!/usr/bin/env python3
"""Telegram file sender with preflight + multi-stage fallback.

Behaviour summary (full rationale lives in SKILL.md gotchas):

* Routes ``.png/.jpg/.jpeg/.webp/.gif`` through ``sendPhoto`` so they
  render inline; everything else goes through ``sendDocument``.
* Caption is truncated to 1024 chars (Telegram cap) with an ellipsis;
  ``sendMessage`` body cap is 4096 but is not used here.
* Picks Bot API base URL from ``TELEGRAM_API_BASE`` (defaults to the
  cloud endpoint). Setting this to a self-hosted server lifts the 50 MB
  upload cap to 2 GB; ``MAX_FILE_SIZE_MB`` follows ``TELEGRAM_MAX_MB``
  if set, otherwise stays at 50.
* Transport ladder, tried in order until one succeeds:
    1. ``requests`` direct (no proxy)
    2. ``requests`` + proxy (if ``TELEGRAM_PROXY`` / ``HTTPS_PROXY``
       resolves to an HTTP-scheme proxy)
    3. ``curl`` direct
    4. ``curl`` + proxy
  Direct first because Vultr/NJ Clash exit nodes regularly fail TLS to
  telegram.org; ``curl`` second because ``requests`` lacks SOCKS support
  on this box.
* ``--preflight-only`` runs credentials / file / API-reachability /
  proxy-reachability checks and prints a JSON report without sending —
  use this when transport is suspect.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import requests

try:
    from dotenv import load_dotenv
except ImportError:  # noqa: BLE001
    def load_dotenv(path: str | None = None) -> None:  # type: ignore[no-redef]
        """No-op fallback when python-dotenv is unavailable.

        Most prod hosts ship dotenv via the project's venv; this fallback
        only triggers on bare-metal smoke tests where env vars are
        already exported manually.
        """
        return None


logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 60
UPLOAD_TIMEOUT = 300
MAX_CAPTION_CHARS = 1024
PHOTO_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def _max_size_bytes() -> int:
    """Resolve the upload size cap (in bytes).

    Defaults to 50 MB (Telegram cloud Bot API). Self-hosted Bot API
    servers can go up to 2 GB; set ``TELEGRAM_MAX_MB=2048`` alongside
    ``TELEGRAM_API_BASE`` to use that.
    """
    try:
        return int(os.getenv("TELEGRAM_MAX_MB", "50")) * 1024 * 1024
    except ValueError:
        return 50 * 1024 * 1024


def _api_base() -> str:
    """Bot API base URL.

    Override via ``TELEGRAM_API_BASE`` to point at a self-hosted Bot API
    server (https://github.com/tdlib/telegram-bot-api). When overridden,
    callers usually also bump ``TELEGRAM_MAX_MB``.
    """
    return os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")


def load_credentials() -> tuple[str | None, str | None]:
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
    return os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")


def get_proxy() -> str | None:
    """Pick an HTTP-scheme proxy from env, in priority order.

    ``TELEGRAM_PROXY`` wins so callers can override / disable per-skill
    without touching system-wide ``HTTPS_PROXY``. ``socks://`` URLs are
    rejected here because system Python's ``requests`` lacks ``pysocks``
    on most boxes; the SOCKS-detection fallback in ``send_message.py``
    handles that case via a known-good HTTP proxy.
    """
    for var in ("TELEGRAM_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        val = os.getenv(var)
        if val and not val.lower().startswith("socks"):
            return val
    return None


def validate_file(file_path: str) -> Path:
    """Existence / type / readability checks only.

    Size-cap enforcement is intentionally NOT done here — it lives in
    :func:`check_size_cap` so the preflight path can report cap status
    as a field instead of bailing before the transport / proxy probes
    run. Callers who want hard-fail behaviour on oversize files should
    call ``check_size_cap`` and act on its ``ok`` field.
    """
    path = Path(file_path).resolve()
    if not path.exists():
        raise RuntimeError(f"文件不存在: {file_path}")
    if not path.is_file():
        raise RuntimeError(f"路径不是文件: {file_path}")
    if not os.access(path, os.R_OK):
        raise RuntimeError(f"文件不可读: {file_path}")
    return path


def check_size_cap(path: Path) -> dict[str, Any]:
    """Report whether ``path`` fits the configured upload cap.

    Returns a dict with ``ok`` / ``size_bytes`` / ``cap_bytes`` and, when
    over-cap, a multi-line ``hint`` naming both alternative routes
    (send_large.py, self-hosted Bot API server). Pure inspection — never
    raises, never exits — so preflight can fold the result into its JSON
    report without short-circuiting other checks.
    """
    size = path.stat().st_size
    cap = _max_size_bytes()
    report: dict[str, Any] = {
        "ok": size <= cap,
        "size_bytes": size,
        "cap_bytes": cap,
    }
    if not report["ok"]:
        report["hint"] = (
            f"文件过大 ({size / 1024 / 1024:.2f} MB > {cap / 1024 / 1024:.0f} MB). "
            "Bot API 在 cloud 端硬限 50 MB. 替代路径:\n"
            "  • 用户账号 (≤ 4 GB): uv run scripts/send_large.py "
            f"{path} '<caption>'\n"
            "  • 自架 Bot API server (≤ 2 GB): 见 TASKS.md, "
            "并设置 TELEGRAM_API_BASE / TELEGRAM_MAX_MB"
        )
    return report


def _is_photo(path: Path) -> bool:
    return path.suffix.lower() in PHOTO_EXTS


def _truncate_caption(caption: str) -> str:
    if len(caption) <= MAX_CAPTION_CHARS:
        return caption
    return caption[: MAX_CAPTION_CHARS - 1] + "…"


def _api_url(bot_token: str, method: str) -> str:
    return f"{_api_base()}/bot{bot_token}/{method}"


# ── attempts ────────────────────────────────────────────────────────────
def _attempt_requests(
    method: str,
    field: str,
    url: str,
    chat_id: str,
    file_path: Path,
    caption: str,
    proxy: str | None,
) -> dict[str, Any]:
    proxies = {"http": proxy, "https": proxy} if proxy else None
    data: dict[str, str] = {"chat_id": chat_id}
    if caption:
        data["caption"] = caption
    with file_path.open("rb") as f:
        r = requests.post(
            url,
            data=data,
            files={field: (file_path.name, f)},
            proxies=proxies,
            timeout=UPLOAD_TIMEOUT,
        )
    if r.status_code != 200 or not r.json().get("ok"):
        raise RuntimeError(f"HTTP {r.status_code}: {str(r.text)[:200]}")
    return _success_payload(
        r.json(), "requests_proxy" if proxy else "requests_direct", file_path,
    )


def _attempt_curl(
    method: str,
    field: str,
    url: str,
    chat_id: str,
    file_path: Path,
    caption: str,
    proxy: str | None,
) -> dict[str, Any]:
    cmd = [
        "curl", "-s", "-X", "POST", url,
        "-F", f"chat_id={chat_id}",
        "-F", f"{field}=@{file_path}",
    ]
    if caption:
        cmd.extend(["-F", f"caption={caption}"])
    if proxy:
        cmd.extend(["-x", proxy])
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=UPLOAD_TIMEOUT)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "curl 执行失败")
    data = json.loads(result.stdout)
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "未知错误"))
    return _success_payload(data, "curl_proxy" if proxy else "curl_direct", file_path)


def _success_payload(response_json: dict, method: str, file_path: Path) -> dict[str, Any]:
    msg = response_json["result"]
    file_info = (
        msg.get("document")
        or msg.get("photo")
        or msg.get("audio")
        or msg.get("video")
        or msg.get("voice")
        or {}
    )
    # photo response is a list of size variants; take the largest
    if isinstance(file_info, list) and file_info:
        file_info = file_info[-1]
    return {
        "ok": True,
        "method": method,
        "file_name": file_info.get("file_name", file_path.name) if isinstance(file_info, dict) else file_path.name,
        "file_size": file_info.get("file_size", file_path.stat().st_size) if isinstance(file_info, dict) else file_path.stat().st_size,
        "file_id": file_info.get("file_id", "N/A") if isinstance(file_info, dict) else "N/A",
        "message_id": msg.get("message_id"),
    }


# ── preflight ───────────────────────────────────────────────────────────
def preflight_check(file_path: Path, bot_token: str, chat_id: str) -> dict[str, Any]:
    """Diagnostic report; never exits.

    Size-cap status is a *field* (``size_ok`` + ``size_hint``), not a
    short-circuit, so users running ``--preflight-only`` against an
    oversized file still see whether the API / proxy are reachable. The
    actual send path (``send_file``) is responsible for refusing to
    upload over-cap files.
    """
    report: dict[str, Any] = {
        "credentials": False,
        "file": False,
        "size_ok": None,
        "size_bytes": None,
        "size_cap_bytes": None,
        "size_hint": None,
        "api_reachable": False,
        "proxy_configured": False,
        "proxy_reachable": None,
        "errors": [],
    }
    if not bot_token:
        report["errors"].append("缺少 TELEGRAM_BOT_TOKEN")
        return report
    if not chat_id:
        report["errors"].append("缺少 TELEGRAM_CHAT_ID")
        return report
    report["credentials"] = True

    try:
        validate_file(str(file_path))
        report["file"] = True
    except RuntimeError as e:
        report["errors"].append(str(e))
        return report

    # Size-cap is reported, not enforced — preflight should still probe
    # transport so users diagnosing a hung send know whether the network
    # path itself is healthy.
    size_report = check_size_cap(file_path)
    report["size_ok"] = size_report["ok"]
    report["size_bytes"] = size_report["size_bytes"]
    report["size_cap_bytes"] = size_report["cap_bytes"]
    if not size_report["ok"]:
        report["size_hint"] = size_report["hint"]
        report["errors"].append(size_report["hint"])

    proxy = get_proxy()
    report["proxy_configured"] = bool(proxy)

    getme_url = _api_url(bot_token, "getMe")
    try:
        result = subprocess.run(
            ["curl", "-s", getme_url],
            capture_output=True,
            text=True,
            timeout=DEFAULT_TIMEOUT,
        )
        data = json.loads(result.stdout) if result.stdout else {}
        if result.returncode == 0 and data.get("ok"):
            report["api_reachable"] = True
        else:
            report["errors"].append(f"getMe failed: {data}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as e:
        report["errors"].append(f"getMe error: {e}")

    if proxy:
        try:
            result = subprocess.run(
                ["curl", "-s", "--proxy", proxy, getme_url],
                capture_output=True,
                text=True,
                timeout=DEFAULT_TIMEOUT,
            )
            data = json.loads(result.stdout) if result.stdout else {}
            report["proxy_reachable"] = result.returncode == 0 and data.get("ok")
            if not report["proxy_reachable"]:
                report["errors"].append(f"proxy getMe failed: {data}")
        except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as e:
            report["proxy_reachable"] = False
            report["errors"].append(f"proxy error: {e}")

    return report


# ── public ──────────────────────────────────────────────────────────────
def send_file(
    file_path: Path,
    caption: str = "",
    bot_token: str = "",
    chat_id: str = "",
) -> dict[str, Any]:
    # Hard-fail before any network I/O — and before the "正在发送..."
    # banner — if the file exceeds the cap. validate_file no longer
    # enforces this (preflight needs to keep going on oversize files),
    # so the send path enforces it directly here.
    size_report = check_size_cap(file_path)
    if not size_report["ok"]:
        print(f"错误: {size_report['hint']}", file=sys.stderr)
        sys.exit(1)

    if _is_photo(file_path):
        method = "sendPhoto"
        field = "photo"
    else:
        method = "sendDocument"
        field = "document"
    url = _api_url(bot_token, method)
    caption = _truncate_caption(caption)

    print(f"正在发送 ({method}): {file_path.name} "
          f"({file_path.stat().st_size / 1024:.1f} KB)")

    report = preflight_check(file_path, bot_token, chat_id)
    print("Preflight:", json.dumps(report, ensure_ascii=False))
    if not (report["credentials"] and report["file"] and report["api_reachable"]):
        print("错误: preflight 未通过")
        sys.exit(1)

    proxy = get_proxy()
    attempts: list[tuple[str, Any]] = [
        ("requests_direct",
            lambda: _attempt_requests(method, field, url, chat_id, file_path, caption, None)),
    ]
    if proxy:
        attempts.append((
            "requests_proxy",
            lambda: _attempt_requests(method, field, url, chat_id, file_path, caption, proxy),
        ))
    attempts.append((
        "curl_direct",
        lambda: _attempt_curl(method, field, url, chat_id, file_path, caption, None),
    ))
    if proxy:
        attempts.append((
            "curl_proxy",
            lambda: _attempt_curl(method, field, url, chat_id, file_path, caption, proxy),
        ))

    errors: list[dict[str, str]] = []
    for idx, (name, fn) in enumerate(attempts, 1):
        try:
            print(f"尝试 {idx}/{len(attempts)}: {name}")
            payload = fn()
            print(json.dumps(payload, ensure_ascii=False))
            return payload
        except Exception as e:  # noqa: BLE001
            err = str(e)
            errors.append({"method": name, "error": err})
            print(f"  失败: {err}")

    print("错误: 所有发送方式均失败")
    print(json.dumps({"ok": False, "attempts": errors}, ensure_ascii=False, indent=2))
    sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="通过 Telegram Bot 发送本地文件 (sendDocument/sendPhoto + preflight + fallback)",
        epilog="示例: python send_file.py /path/to/file.pdf '说明'",
    )
    parser.add_argument("file_path", help="要发送的文件路径")
    parser.add_argument("caption", nargs="?", default="", help="文件说明（可选，>1024 字符自动截断）")
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="只做环境检测，不发送文件",
    )
    args = parser.parse_args()

    bot_token, chat_id = load_credentials()
    if not bot_token or not chat_id:
        print("错误: 缺少 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID")
        sys.exit(1)
    try:
        file_path = validate_file(args.file_path)
    except RuntimeError as e:
        print(f"错误: {e}", file=sys.stderr)
        sys.exit(1)

    if args.preflight_only:
        print(json.dumps(
            preflight_check(file_path, bot_token, chat_id),
            ensure_ascii=False,
            indent=2,
        ))
        return

    send_file(file_path, args.caption, bot_token, chat_id)


if __name__ == "__main__":
    main()
