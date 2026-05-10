#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["telethon==1.43.0"]
# ///
# Pin: 1.43.0 is in the local uv archive cache (alongside 1.42.0 from
# zlib-search). Unpinned will resolve to whatever is current on PyPI
# and currently times out from this host. Bump only after verifying
# the new version is actually fetchable.
"""Telegram user-API uploader — supports up to 4 GB per file.

Why this exists separately from ``send_file.py``:

* ``send_file.py`` uses the **bot** API (``TELEGRAM_BOT_TOKEN``) capped
  at 50 MB on the cloud endpoint — fine for PDFs / charts / paper-
  trading messages, the dominant traffic.
* ``send_large.py`` uses the **user** API (``api_id`` + ``api_hash`` +
  user-account session) capped at 4 GB. This is for the rarer "I want
  to push a 500 MB DB dump / 1.2 GB video to myself" case.

Credentials are shared with the existing ``zlib-search`` skill so we
avoid a second my.telegram.org/apps registration and a second SMS-
verified login. Both skills read:

  ~/.config/zlib/config.json   — {"api_id": "...", "api_hash": "..."}
  ~/.config/zlib/session.session — telethon SQLite session (user acct)

**Delivery target priority** (first wins):
    1. ``--target`` CLI flag
    2. ``$TELEGRAM_LARGE_TARGET`` env
    3. ``$TELEGRAM_CHAT_ID`` (loaded from .env, same source as
       send_file.py — keeps cron / automation pushing to the same
       chat regardless of file size)
    4. ``"me"`` — Saved Messages, the user's private bookmark chat

Pick (4) only when nothing above is set; explicit > implicit. The .env
fallback exists so a small-file → big-file switch in a cron job doesn't
silently redirect output to Saved Messages where nobody will see it.

**Image / video handling**: telethon's ``send_file`` auto-detects MIME
and renders images / videos inline (matches send_file.py's sendPhoto
routing for ``.png/.jpg/.jpeg/.webp/.gif``). Pass ``--force-document``
to send as a downloadable attachment instead.

Usage:
  uv run scripts/send_large.py /path/to/big.mp4 [caption] [--target X]
                                                [--silent] [--quiet-progress]
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from telethon import TelegramClient

# Shared with zlib-search skill — single login covers both.
CONFIG_DIR = Path.home() / ".config" / "zlib"
CONFIG_FILE = CONFIG_DIR / "config.json"
SESSION_FILE = CONFIG_DIR / "session"

MAX_USER_API_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB hard cap


def _load_env_file() -> None:
    """Hand-rolled .env loader — pulls TELEGRAM_CHAT_ID into ``os.environ``.

    Why not python-dotenv: this script runs under ``uv run`` with
    ``telethon`` as the only inline dependency. Adding python-dotenv to
    ``dependencies`` would expand the install footprint just to read a
    two-line file; the parser below handles ``KEY=VALUE``, blank lines,
    ``#`` comments, optional surrounding quotes, and ``export KEY=VAL``,
    which covers every .env we ship.

    Search order matches send_file.py: cwd → skill dir → ``$HOME``,
    first wins. Existing ``os.environ`` entries take priority (so a
    shell ``export`` overrides .env, never the other way around).

    Best-effort: malformed lines are skipped silently. The .env is for
    target-resolution fallback only; telethon credentials (api_id /
    api_hash / session) live in ``~/.config/zlib/`` and are unrelated.
    """
    env_paths = [
        Path.cwd() / ".env",
        Path(__file__).parent.parent / ".env",
        Path.home() / ".env",
    ]
    src = next((p for p in env_paths if p.exists()), None)
    if src is None:
        return
    try:
        for raw_line in src.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            if "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip()
            if not key:
                continue
            # Strip matching surrounding quotes (single or double).
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            # Existing env wins — explicit shell export beats .env.
            os.environ.setdefault(key, val)
    except OSError:
        return


def _load_config() -> dict:
    if not CONFIG_FILE.exists():
        sys.stderr.write(
            f"错误: 未找到 telethon config: {CONFIG_FILE}\n"
            f"参考: https://github.com/guyiicn/telegram-sendfile-skills "
            f"or set up via the zlib-search skill first.\n"
        )
        sys.exit(2)
    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    missing = [k for k in ("api_id", "api_hash") if not cfg.get(k)]
    if missing:
        sys.stderr.write(f"错误: config.json 缺少字段: {missing}\n")
        sys.exit(2)
    return cfg


def _validate_file(path_str: str) -> Path:
    path = Path(path_str).resolve()
    if not path.exists():
        sys.stderr.write(f"错误: 文件不存在: {path_str}\n")
        sys.exit(1)
    if not path.is_file():
        sys.stderr.write(f"错误: 路径不是文件: {path_str}\n")
        sys.exit(1)
    if not os.access(path, os.R_OK):
        sys.stderr.write(f"错误: 文件不可读: {path_str}\n")
        sys.exit(1)
    size = path.stat().st_size
    if size > MAX_USER_API_BYTES:
        sys.stderr.write(
            f"错误: 文件 {size / 1024 / 1024 / 1024:.2f} GB 超过 user API 4 GB 上限\n"
        )
        sys.exit(1)
    return path


def _resolve_target(arg: str | None) -> str | int:
    """Pick the delivery target.

    Priority: --target CLI > $TELEGRAM_LARGE_TARGET > $TELEGRAM_CHAT_ID
    (from .env, shared with send_file.py) > "me" (Saved Messages).

    The ``TELEGRAM_CHAT_ID`` fallback is what makes cron / automation
    safe: a job that switches from small files (send_file.py) to big
    files (send_large.py) keeps targeting the same chat instead of
    silently redirecting to the user's private Saved Messages.

    Numeric strings are coerced to int (telethon needs that for chat
    IDs, especially negative ``-100...`` group IDs).
    """
    raw = (
        arg
        or os.getenv("TELEGRAM_LARGE_TARGET")
        or os.getenv("TELEGRAM_CHAT_ID")
        or "me"
    )
    raw = raw.strip()
    if raw.lstrip("-").isdigit():
        return int(raw)
    return raw


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
        n /= 1024  # noqa: PLW2901
    return f"{n:.1f} GB"


def _progress_factory(total: int, quiet: bool):
    """Render a single-line progress bar, throttled to once per second.

    telethon calls the callback frequently during chunked uploads; we
    debounce so the terminal doesn't flicker. ``quiet`` mode skips the
    bar entirely (useful in cron / pipe contexts).
    """
    state = {"last": 0.0}

    def cb(current: int, _total: int) -> None:
        if quiet:
            return
        now = time.monotonic()
        if now - state["last"] < 1.0 and current < total:
            return
        state["last"] = now
        pct = 100.0 * current / total if total else 0.0
        sys.stderr.write(
            f"\r  {_human_size(current)} / {_human_size(total)}  ({pct:5.1f}%)"
        )
        sys.stderr.flush()
        if current >= total:
            sys.stderr.write("\n")

    return cb


@contextlib.contextmanager
def _session_path():
    """Yield a session-file path safe to use right now.

    The session SQLite db is shared with the ``zlib-search`` skill; if
    that skill is mid-download (``zlib_search.py download ...`` holds an
    open connection for several minutes on slow networks), telethon's
    schema-update step inside ``connect()`` raises ``database is
    locked``. To avoid blocking on or contesting that lock we copy the
    session+journal into a private temp dir, run from there, and clean
    up afterwards. Telegram's server only cares about the auth_key in
    the file — replicating it doesn't create a new device session.

    The "always copy" path is cheap (session is ~50 KB) and removes a
    whole class of timing bugs, so we use it unconditionally rather
    than guessing whether a peer is active.
    """
    src = SESSION_FILE.with_suffix(".session")
    if not src.exists():
        sys.stderr.write(
            f"错误: 未找到 session 文件: {src}\n"
            "请用 zlib-search 的 setup 流程登录后再试.\n"
        )
        sys.exit(2)

    tmpdir = Path(tempfile.mkdtemp(prefix="send_large_"))
    try:
        dst = tmpdir / "session.session"
        shutil.copy2(src, dst)
        # The -journal sidecar may exist if the source is mid-write.
        journal = src.with_suffix(".session-journal")
        if journal.exists():
            shutil.copy2(journal, tmpdir / "session.session-journal")
        yield tmpdir / "session"   # telethon appends .session itself
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def _upload(args: argparse.Namespace) -> None:
    cfg = _load_config()
    file_path = _validate_file(args.file_path)
    target = _resolve_target(args.target)
    file_size = file_path.stat().st_size

    sys.stderr.write(
        f"正在发送 (user API): {file_path.name}  "
        f"size={_human_size(file_size)}  target={target!r}\n"
    )

    progress_cb = _progress_factory(file_size, args.quiet_progress)

    with _session_path() as session_arg:
        client = TelegramClient(str(session_arg), cfg["api_id"], cfg["api_hash"])
        await client.connect()
        try:
            if not await client.is_user_authorized():
                sys.stderr.write(
                    "错误: telethon session 未授权。"
                    "请用 zlib-search 的 setup 流程重新登录\n"
                )
                sys.exit(2)

            msg = await client.send_file(
                target,
                str(file_path),
                caption=args.caption or None,
                silent=args.silent,
                force_document=args.force_document,
                progress_callback=progress_cb,
            )
            # Match send_file.py's success-payload shape so callers can
            # route both scripts through the same JSON parser.
            payload = {
                "ok": True,
                "method": "user_api",
                "file_name": file_path.name,
                "file_size": file_size,
                "message_id": msg.id,
                "target": str(target),
            }
            print(json.dumps(payload, ensure_ascii=False))
        finally:
            await client.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="通过 Telegram User API (telethon) 发送大文件 (≤4 GB)",
        epilog=(
            "示例: uv run scripts/send_large.py /tmp/dump.tar.gz "
            "'db backup' --target me"
        ),
    )
    parser.add_argument("file_path", help="要发送的文件路径")
    parser.add_argument("caption", nargs="?", default="", help="文件说明 (可选)")
    parser.add_argument(
        "--target",
        default=None,
        help="发送目标: @username / chat_id / 'me'. "
             "Resolution order: --target > $TELEGRAM_LARGE_TARGET > "
             "$TELEGRAM_CHAT_ID (.env) > 'me' (Saved Messages).",
    )
    parser.add_argument(
        "--silent",
        action="store_true",
        help="静默发送 (不通知)",
    )
    parser.add_argument(
        "--force-document",
        action="store_true",
        help="即使是图片/视频也作为文档发送 "
             "(默认走 telethon 自动判断: 图片/视频 inline 渲染, "
             "其余作为 document, 与 send_file.py 行为一致)",
    )
    parser.add_argument(
        "--quiet-progress",
        action="store_true",
        help="不打印进度条 (适用 cron / 管道)",
    )
    args = parser.parse_args()
    _load_env_file()
    asyncio.run(_upload(args))


if __name__ == "__main__":
    main()
