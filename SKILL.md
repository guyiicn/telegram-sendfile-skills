---
name: telegram-sendfile
description: Load when the user wants a local file or text message delivered to their Telegram chat (sendDocument / sendPhoto / sendMessage via Bot API), typically expressed as "send xx 到 telegram / tg" or "把结果推给我 tg". Do NOT load for cross-IM (Slack, Discord, WeChat, Feishu), reading inbound TG messages (use file-manager/telegram_receiver), bot-command interaction, or files >50 MB without a local Bot API server (see TASKS.md).
---

# telegram-sendfile

Single-tenant outbound Telegram delivery: file or message → one chat.

## Two scripts

```bash
python scripts/send_file.py <path> [caption] [--preflight-only]
python scripts/send_message.py <text> [--parse-mode Markdown|HTML|None] [--silent]
```

Both load `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` from the first `.env` found in `cwd`, skill dir, or `$HOME`.

## Gotchas — read before changing transport

These are the failure modes we've actually hit. Each is in here because removing it has caused a real incident.

1. **Image dispatch**: `.png/.jpg/.jpeg/.webp/.gif` should go via `sendPhoto` so they render inline in the chat. Sending them through `sendDocument` makes them attachments the user has to click. `send_file.py` auto-routes by extension.

2. **Group / channel chat IDs are negative**: private = `123456789`, group = `-100xxxxxxxxxx`. `getUpdates` returns the right form — copy verbatim, don't add `-100` prefix yourself for private chats.

3. **Bot won't see you on first send (private)**: Telegram's API only knows about a private chat once the *user* has sent the bot at least one message. If `getUpdates` is empty, message the bot first.

4. **`HTTPS_PROXY` interception**: a system-wide HTTPS proxy will route telegram.org through whatever Clash/mihomo node is currently selected, and Vultr/NJ nodes regularly TLS-handshake-fail to Telegram. Mitigation: `send_file.py` uses a **direct → proxy → curl direct → curl proxy** fallback chain so direct egress is preferred; if the user's setup needs explicit direct, point `TELEGRAM_PROXY` at an empty string. Do NOT pin a hardcoded proxy in code.

5. **SOCKS proxy + system Python**: ambient `HTTP_PROXY=socks5://...` will be picked up by `requests` but `pysocks` isn't installed system-wide → connection error. `send_message.py` detects `socks://` prefix and falls back to a known-good HTTP proxy (mihomo at `127.0.0.1:7890`) instead of failing.

6. **Caption length cap = 1024 chars** (UTF-16 code units, not bytes). Body of `sendMessage` cap = 4096. Over the cap → 400 Bad Request. `send_file.py` truncates with an ellipsis; don't change that without warning the user.

7. **Markdown escaping**: in `parse_mode=Markdown`, raw `_ * [ ]` in user text get parsed and break the send. Telegram rejects with `can't parse entities`. If a payload comes from variable interpolation, prefer `parse_mode=None` (or `HTML` with `html.escape`).

8. **50 MB cloud cap is a hard wall**: Telegram's *cloud* Bot API rejects ≥ 50 MB outright. The escape hatch is a self-hosted Bot API server (2 GB cap). See `TASKS.md` — this is a tracked follow-up.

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
TASKS.md                ← 2 GB / local Bot API follow-up
scripts/
  send_file.py          ← document / photo with preflight + 4-level fallback
  send_message.py       ← text with parse_mode + silent + socks fallback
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
