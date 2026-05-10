# EVAL — telegram-sendfile

Loading & behaviour test cases. Run mental dispatch through the SKILL.md
description before every change to confirm we still load on green and
skip on red.

## Should LOAD (green)

| Query | Why |
|---|---|
| "把这个 PDF 通过 tg 发给我" | core trigger, file dispatch |
| "send report.xlsx to telegram" | English file dispatch |
| "把后台任务结果推到 tg" | message dispatch (no file) |
| "上传截图到 telegram bot" | photo dispatch (sendPhoto) |
| "tg 给我发个完成提示" | message dispatch with format |

## Should NOT load (red — forbidden)

| Query | Why skipped |
|---|---|
| "send this file to slack" | wrong IM |
| "send to discord/wechat/feishu" | wrong IM |
| "read tg messages from my channel" | inbound, use telegram_receiver |
| "respond to /price command in my group" | bot-command interaction, not this skill |
| "把这个 50GB 的视频发到 tg" | exceeds local server cap, hard fail before sending |
| "在 idol-radar 项目里推 PDF 给我" | should use `idol_radar.notify.tg` |

## End-to-end smoke (manual, requires real token)

After any `scripts/*.py` change, run all four:

```bash
# 1. Preflight only — no message consumed
python scripts/send_file.py README.md --preflight-only
# expect: api_reachable=true, errors=[]

# 2. Document dispatch
python scripts/send_file.py README.md "smoke: doc"
# expect: method=requests_direct OR fallback chain succeeds, message_id present

# 3. Photo dispatch (sendPhoto, inline)
python scripts/send_file.py /path/to/screenshot.png "smoke: photo"
# expect: method=*, file_id present, photo renders inline in TG

# 4. Long caption truncation
python scripts/send_file.py README.md "$(python -c "print('x'*1500)")"
# expect: succeeds, caption ends with "…"

# 5. Markdown / HTML / None message paths
python scripts/send_message.py "**bold**" --parse-mode Markdown
python scripts/send_message.py "<b>bold</b>" --parse-mode HTML
python scripts/send_message.py "raw _ * [ ]" --parse-mode None  # would 400 in Markdown

# 6. Silent push
python scripts/send_message.py "background tick" --silent
# expect: arrives without notification sound
```

## Regression checklist

When changing transport / fallback / proxy logic, re-run:

- [ ] preflight passes on the production host (Vultr/NJ Clash node)
- [ ] preflight passes with `TELEGRAM_PROXY=""` (force direct)
- [ ] preflight passes with `TELEGRAM_PROXY=http://127.0.0.1:7890`
- [ ] all four smoke E2E above on the same host
- [ ] both scripts honour `TELEGRAM_API_BASE` override (set to a known
      404 URL → both should fail in preflight, not silently)
