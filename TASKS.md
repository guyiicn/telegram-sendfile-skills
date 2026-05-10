# TASKS — Follow-ups

Things deliberately deferred. Each entry has enough context to pick up
without re-reading the codebase.

## ⚪ Self-host Bot API server to lift 50 MB cap to 2 GB — **deprioritised**

**Status**: hooks landed; server not stood up; **superseded for most use
cases by `scripts/send_large.py`** (user API, 4 GB cap, no ops cost).
Keep this entry as a fallback for the specific case where you need a
*bot* (not your user account) to send > 50 MB — e.g. group-channel
distribution that can't be linked to a personal account.

The cloud Bot API rejects uploads ≥ 50 MB outright. Telegram publishes
a self-hostable Bot API server (https://github.com/tdlib/telegram-bot-api)
that accepts files up to **2 GB**. Both `scripts/*.py` already pick up
the alternate base URL via env, so flipping this on is purely an ops
task.

### What's already wired (no code change needed)

* `scripts/send_file.py:_api_base()` reads `TELEGRAM_API_BASE`
  (default `https://api.telegram.org`).
* `scripts/send_file.py:_max_size_bytes()` reads `TELEGRAM_MAX_MB`
  (default `50`); `validate_file()` enforces it before upload.
* `scripts/send_message.py:_api_base()` reads the same env so
  `sendMessage` works against the same server.
* Preflight (`getMe` via curl) hits whatever `_api_base()` returns,
  so it'll surface a wrong / unreachable server before the upload
  burns time.

### What still needs doing

1. **Apply for `api_id` + `api_hash`** at https://my.telegram.org/apps
   (one-time, account-level — *not* the bot token).
2. **Build & run the server** on the host that's currently exiting to
   telegram.org cleanly:
   ```bash
   git clone --recursive https://github.com/tdlib/telegram-bot-api.git
   cd telegram-bot-api && mkdir build && cd build
   cmake -DCMAKE_BUILD_TYPE=Release .. && cmake --build . --target install
   telegram-bot-api --api-id=$TG_API_ID --api-hash=$TG_API_HASH \
       --local --http-port=8081
   ```
   `--local` is what unlocks the 2 GB ceiling.
3. **Smoke the new endpoint** with a known-large file (≥ 100 MB):
   ```bash
   export TELEGRAM_API_BASE=http://127.0.0.1:8081
   export TELEGRAM_MAX_MB=2048
   python scripts/send_file.py /path/to/big.mp4 --preflight-only
   python scripts/send_file.py /path/to/big.mp4 "2gb test"
   ```
   `getMe` should return `ok: true` from `127.0.0.1:8081`; upload
   should succeed even at >50 MB.
4. **Decide single-tenant vs daemon-per-bot**: a single server can
   front multiple bots; if you want full isolation, run one process
   per bot and pin per-bot via `TELEGRAM_API_BASE` in each `.env`.
5. **Document the result** by appending the working invocation +
   any host-specific gotchas to this file's "post-mortem" section.

### Why deferred

* Cloud API covers 100% of current use cases (PDF reports ~500 KB,
  charts ~200 KB, paper-trading messages a few KB).
* Need to verify direct egress to `core.telegram.org:443` (the
  Bot API server itself reaches into Telegram's MTProto layer, not
  just HTTPS) before it's worth standing up.
* `api_id` / `api_hash` provisioning is a manual web step.

### Acceptance criteria

- [ ] `scripts/send_file.py /tmp/100mb.bin --preflight-only` reports
      `api_reachable=true` against the local server
- [ ] `scripts/send_file.py /tmp/500mb.bin "test"` succeeds and the
      file shows up in Telegram as a single message
- [ ] regression: `TELEGRAM_API_BASE` unset still uses cloud (both
      scripts), not the local server
- [ ] EVAL.md regression checklist passes against both endpoints
