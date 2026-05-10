---
name: telegram-sendfile
description: Load when the user wants a local file or text message delivered to their Telegram chat — covers Bot API (sendDocument / sendPhoto / sendMessage, ≤50 MB) AND user API (telethon, ≤4 GB) paths, typically expressed as "send xx 到 telegram / tg", "把结果推给我 tg", "发个大文件给我 tg". Do NOT load for cross-IM (Slack, Discord, WeChat, Feishu), reading inbound TG messages (use file-manager/telegram_receiver), or bot-command interaction.
---

# telegram-sendfile

Single-tenant outbound Telegram delivery: file or message → one chat.

## Three scripts (pick by file size + identity)

| Script | Size cap | Identity | Use when |
|---|---|---|---|
| `scripts/send_file.py` | **≤ 50 MB** | bot token | default — automated push, group/channel, fallback chain |
| `scripts/send_message.py` | 4096 chars | bot token | text-only notifications |
| **`scripts/send_large.py`** | **≤ 4 GB** | user API (telethon) | rare big-file uploads to your own account ("Saved Messages") |

```bash
# ≤ 50 MB, bot delivers to TELEGRAM_CHAT_ID
python scripts/send_file.py <path> [caption] [--preflight-only]
python scripts/send_message.py <text> [--parse-mode Markdown|HTML|None] [--silent]

# > 50 MB, user account delivers to "me" (Saved Messages) by default
uv run scripts/send_large.py <path> [caption] [--target me|@user|chat_id] [--silent]
```

**Auto-routing**: if you call `send_file.py` with a file ≥ 50 MB it errors out and tells you to use `send_large.py` instead.

`send_file.py` / `send_message.py` load `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` from the first `.env` found in `cwd`, skill dir, or `$HOME`.

`send_large.py` reads `~/.config/zlib/config.json` for `api_id` + `api_hash` and uses `~/.config/zlib/session.session` — both are **shared with the `zlib-search` skill** so a single one-time login covers both. If you don't have those files yet, set them up via the zlib-search SETUP first.

## Gotchas — read before changing transport

These are the failure modes we've actually hit. Each is in here because removing it has caused a real incident.

1. **Image dispatch**: `.png/.jpg/.jpeg/.webp/.gif` should go via `sendPhoto` so they render inline in the chat. Sending them through `sendDocument` makes them attachments the user has to click. `send_file.py` auto-routes by extension. `send_large.py` matches this behaviour by default — telethon's `send_file` auto-detects MIME and renders images/videos inline; pass `--force-document` to override.

2. **Group / channel chat IDs are negative**: private = `123456789`, group = `-100xxxxxxxxxx`. `getUpdates` returns the right form — copy verbatim, don't add `-100` prefix yourself for private chats.

3. **Bot won't see you on first send (private)**: Telegram's API only knows about a private chat once the *user* has sent the bot at least one message. If `getUpdates` is empty, message the bot first.

4. **`HTTPS_PROXY` interception**: a system-wide HTTPS proxy will route telegram.org through whatever Clash/mihomo node is currently selected, and Vultr/NJ nodes regularly TLS-handshake-fail to Telegram. Mitigation: `send_file.py` uses a **direct → proxy → curl direct → curl proxy** fallback chain so direct egress is preferred; if the user's setup needs explicit direct, point `TELEGRAM_PROXY` at an empty string. Do NOT pin a hardcoded proxy in code.

5. **SOCKS proxy + system Python**: ambient `HTTP_PROXY=socks5://...` will be picked up by `requests` but `pysocks` isn't installed system-wide → connection error. `send_message.py` detects `socks://` prefix and falls back to a known-good HTTP proxy (mihomo at `127.0.0.1:7890`) instead of failing.

6. **Caption length cap = 1024 chars** (UTF-16 code units, not bytes). Body of `sendMessage` cap = 4096. Over the cap → 400 Bad Request. `send_file.py` truncates with an ellipsis; don't change that without warning the user.

7. **Markdown escaping**: in `parse_mode=Markdown`, raw `_ * [ ]` in user text get parsed and break the send. Telegram rejects with `can't parse entities`. If a payload comes from variable interpolation, prefer `parse_mode=None` (or `HTML` with `html.escape`).

8. **50 MB cloud cap is a hard wall** *for the bot path*: Telegram's cloud Bot API rejects ≥ 50 MB outright. Two escape hatches: (a) `send_large.py` via user API → 4 GB cap, no extra ops cost (recommended); (b) self-host the Bot API server → 2 GB cap, see `TASKS.md`.

9. **`send_large.py` target fallback chain** (first wins): `--target` CLI flag → `$TELEGRAM_LARGE_TARGET` → `$TELEGRAM_CHAT_ID` (loaded from the same `.env` as `send_file.py`) → `"me"` (Saved Messages). The .env fallback exists so a cron job that grows from small to large files keeps pushing to the same chat instead of silently redirecting to the user's private bookmark. **Bots and users still CANNOT see each other's Saved Messages**, so if you actually want delivery to "me", make sure no `TELEGRAM_CHAT_ID` is set in scope, or pass `--target me` explicitly.

10. **`send_large.py` credentials are higher-stakes than bot token**: `api_id` + `api_hash` + `session.session` together = full account takeover for whoever holds them. `.gitignore` keeps `*.session` out of the repo, but session lives in `~/.config/zlib/` (out of the repo by definition). Don't symlink it into anywhere world-readable.

## When NOT to use

- "send to slack/discord/wechat/feishu" → wrong skill
- "watch tg messages" / "respond to /commands" → look at `file-manager/telegram_receiver.py`, not this
- inside the `idol-radar` repo → use `idol_radar.notify.tg` instead (already wired with `trust_env=False` and the project's chat_id)
- file > 50 MB and no `TELEGRAM_API_BASE` override → hard-fail with the upgrade path (don't retry)

## Structure

```
SKILL.md                ← you are here
references/
  reference-card.md     ← 30-line setup card (BotFather + chat_id), model-readable
TASKS.md                ← self-hosted Bot API server (deprioritised — see send_large.py)
scripts/
  send_file.py          ← bot API document / photo with preflight + 4-level fallback (≤50 MB)
  send_message.py       ← bot API text with parse_mode + silent + socks fallback
  send_large.py         ← user API (telethon) for files up to 4 GB → "Saved Messages"
EVAL.md                 ← positive + forbidden test queries + smoke matrix
```

## Environment

`.env` in skill dir, project root, or `$HOME` — first wins:

```env
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_CHAT_ID=987654321
# optional, overrides ambient HTTPS_PROXY for telegram.org only
TELEGRAM_PROXY=http://127.0.0.1:7890
# optional, points to a self-hosted Bot API server (lifts 50 MB cap to 2 GB)
TELEGRAM_API_BASE=https://api.telegram.org
```

## Preflight

`send_file.py --preflight-only` runs without sending and prints a JSON report covering credentials, file readability, `getMe` reachability, and proxy reachability. Use this when transport is suspect; it doesn't consume the user's daily-message quota.
