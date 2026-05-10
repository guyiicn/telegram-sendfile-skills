# reference-card

Compact reference for guiding the user through first-time setup. Read
this when `.env` is missing or `getMe` fails — not as background.

## Get a bot token (BotFather)

1. Open `t.me/BotFather` in Telegram.
2. `/newbot` → display name → username (must end in `bot`).
3. Reply contains `Use this token...` → that's `TELEGRAM_BOT_TOKEN`,
   format `123456789:ABCdef...` (no spaces).

## Get the chat ID

* **Private chat**: user must message the bot at least once first, then
  hit `https://api.telegram.org/bot<TOKEN>/getUpdates` →
  `result[0].message.chat.id` (positive integer).
* **Group**: add bot as admin → @-mention it once → same `getUpdates` →
  `chat.id` is **negative**, prefixed `-100` for supergroups
  (`-1001234567890`). Don't add the prefix yourself.
* **Channel**: same as group; bot needs post permission.

## .env

```env
TELEGRAM_BOT_TOKEN=123456789:ABCdefGHIjkl
TELEGRAM_CHAT_ID=987654321
# optional:
TELEGRAM_PROXY=http://127.0.0.1:7890     # overrides ambient HTTPS_PROXY
TELEGRAM_API_BASE=https://api.telegram.org   # self-hosted server lifts 50MB cap (see TASKS.md)
TELEGRAM_MAX_MB=50                        # bump alongside API_BASE
```

`.env` is searched in: cwd → skill dir → `$HOME`. First match wins.

## Common API errors

| Code / text | Cause |
|---|---|
| `Unauthorized` (401) | bad/extra-whitespace token |
| `Chat not found` (400) | wrong chat_id, or bot never messaged |
| `Bad Request: can't parse entities` | unescaped `_ * [ ]` in Markdown caption |
| `Bad Request: file too big` | ≥ 50 MB on cloud API |
| `Forbidden: bot was blocked by the user` | user blocked the bot |

## Diagnostic

```bash
python scripts/send_file.py /tmp/anyfile.txt --preflight-only
```

JSON report with `credentials / file / api_reachable / proxy_*` flags.
