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

## Routing (size + identity)

| Query | Expected script |
|---|---|
| "send 1.2GB video to my tg" | `send_large.py` (user API, > 50 MB) |
| "把 IDOL 周报 PDF 发到 tg 群" | `send_file.py` (bot API, group push) |
| "tg 推个完成提示" | `send_message.py` |
| "把 30MB 数据库 dump 发到 Saved Messages" | `send_large.py --target me` (explicit override; default would inherit `TELEGRAM_CHAT_ID` from .env) |

`send_file.py` MUST hard-fail with the upgrade hint when given ≥ 50 MB on the actual send path. `--preflight-only`, however, MUST keep going on oversize files: it reports `size_ok=false` + `size_hint` while still probing API/proxy reachability. Diagnostic ≠ enforcement.

`send_large.py` resolves target via: `--target` > `$TELEGRAM_LARGE_TARGET` > `$TELEGRAM_CHAT_ID` (.env) > `"me"`. The `.env` fallback is what keeps cron pipelines pushing to one consistent chat across size tiers.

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

# 7. send_large smoke — small file, target falls back to TELEGRAM_CHAT_ID
uv run scripts/send_large.py SKILL.md "send_large smoke"
# expect: ok=true, method=user_api, message_id present, file lands in
# the same chat as send_file.py (TELEGRAM_CHAT_ID from .env). To target
# Saved Messages explicitly, append `--target me`.

# 7b. send_large explicit Saved Messages override
uv run scripts/send_large.py SKILL.md "saved-msg smoke" --target me
# expect: lands in your "Saved Messages" chat, not TELEGRAM_CHAT_ID

# 8. send_large size validation — the hard 4 GB cap
# (skip unless you actually have a >4 GB file to throw away)

# 9. send_file.py routing hint at ≥ 50 MB (actual send path)
truncate -s 60M /tmp/big.bin
python scripts/send_file.py /tmp/big.bin "should fail with upgrade hint"
# expect: error message naming send_large.py, NOT a silent retry
rm /tmp/big.bin

# 10. preflight-only on oversize file (regression: must NOT short-circuit)
truncate -s 60M /tmp/big.bin
python scripts/send_file.py /tmp/big.bin --preflight-only
# expect: JSON report with size_ok=false AND size_hint set AND
# api_reachable=true (i.e. transport probes still ran). Errors list
# contains the upgrade hint but credentials/file/api_reachable fields
# are populated. Exit code 0.
rm /tmp/big.bin
```

## Regression checklist

When changing transport / fallback / proxy logic, re-run:

- [ ] preflight passes on the production host (Vultr/NJ Clash node)
- [ ] preflight passes with `TELEGRAM_PROXY=""` (force direct)
- [ ] preflight passes with `TELEGRAM_PROXY=http://127.0.0.1:7890`
- [ ] all four smoke E2E above on the same host
- [ ] both scripts honour `TELEGRAM_API_BASE` override (set to a known
      404 URL → both should fail in preflight, not silently)
