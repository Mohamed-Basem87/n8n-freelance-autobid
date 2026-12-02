# Telegram Listener — Loki → n8n

A small Telethon service that watches the private Loki bot chat and forwards every new job notification to the n8n webhook. It exists because the job feed is delivered over Telegram, while n8n only understands HTTP.

The listener is deliberately tiny: it does not parse, filter, or bid on anything. It forwards the message text, the attached URL buttons, and the Telegram message ID, and leaves every decision to the workflow.

```
Telegram (Loki bot)
        │  new message
        ▼
loki-telegram-listener (this service)
        │  POST /webhook/loki-job   JSON over HTTP
        ▼
n8n workflow — parse → inspect → AI proposal → submit → Telegram alert
```

**Contents**

1. [How it works](#1-how-it-works)
2. [Setup](#2-setup)
3. [Configuration](#3-configuration)
4. [Why the timeout and retries are generous](#4-why-the-timeout-and-retries-are-generous)
5. [Replaying a missed job](#5-replaying-a-missed-job)
6. [Operations](#6-operations)
7. [Security](#7-security)

---

## 1. How it works

1. On start, the service connects with the saved Telethon session. If there is no authorized session, it prints a QR code to link the account (`Settings → Devices → Link Desktop Device`) and waits for the scan. Two-step verification is prompted on stdin.
2. It resolves the Loki bot dynamically: the first dialog that is a private chat, is a bot, and is named `loki` (case-insensitive). The numeric ID is never hard-coded.
3. Every new message from that bot becomes a JSON payload:

   ```json
   {
     "source": "Loki",
     "telegram_chat_id": -100…,
     "telegram_message_id": 8382,
     "date": "2026-12-02T16:10:43+00:00",
     "text": "…job notification…",
     "buttons": [{ "text": "View job", "url": "https://…" }]
   }
   ```

4. The payload is POSTed to `N8N_WEBHOOK_URL`. The message ID is logged on success, and the full exception is logged after the final failed attempt. The listener never blocks the Telegram event loop: the HTTP call runs in a worker thread.

The session file is stored under `/data` so it survives container rebuilds.

## 2. Setup

1. Create a Telegram API application at <https://my.telegram.org> and note the `api_id` and `api_hash`.
2. Copy the example environment file and fill it in:

   ```bash
   cp .env.example .env
   ```

3. Start the container:

   ```bash
   docker compose up -d --build
   docker compose logs -f
   ```

4. On first run, scan the QR code from the log. The session is written to `./sessions` and reused on the next start.
5. Open the Loki bot chat at least once with the same Telegram account. The listener searches existing dialogs and cannot create the chat itself.

The container mounts the project directory at `/app` and the session directory at `/data`, so edits to `listener.py` take effect after a restart without rebuilding the image. The image installs only `Telethon`, `requests`, and `qrcode`.

## 3. Configuration

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `TG_API_ID` | yes | — | Telegram API ID |
| `TG_API_HASH` | yes | — | Telegram API hash |
| `N8N_WEBHOOK_URL` | yes | — | Full URL of the n8n webhook, e.g. `http://n8n:5678/webhook/loki-job` |
| `N8N_TIMEOUT` | no | `180` | Seconds to wait for n8n to accept one POST |
| `N8N_RETRIES` | no | `3` | Total attempts per message, minimum 1 |
| `LOKI_BOT_ID` | replay only | — | Numeric bot ID for `replay_latest_loki_job.py` |
| `TG_SESSION` | replay only | `/data/n8n_listener` | Session path for the replay script |

The listener itself always uses `/data/n8n_listener_alt`; the replay script defaults to `/data/n8n_listener`. Set `TG_SESSION` if your main session lives somewhere else.

## 4. Why the timeout and retries are generous

On a loaded host, n8n can take 9–22 seconds just to accept a webhook. A 15-second read timeout aborted the request while n8n was still reading the body, which produced:

```
Error in handling webhook request POST /webhook/loki-job:
Request body stream was aborted or is not readable
```

No execution was created, so no alert was sent and the job was silently lost. The current defaults are a 180-second timeout and three attempts with 10 s and 30 s backoff. Retries cover timeouts, connection errors, and 4xx/5xx responses, because the webhook may still be warming up after an n8n restart.

The workflow does **not** deduplicate by Telegram message ID. If a timeout is followed by a successful retry, n8n may have accepted the first attempt after all, so check recent executions before replaying the same message manually. Two accepted runs can mean two bids.

If n8n is genuinely down, the listener logs the failure and moves on; it does not queue messages. Use the replay script below.

## 5. Replaying a missed job

`replay_latest_loki_job.py` reads recent messages from the Loki bot, selects the newest one that has a job URL button, prints the text and buttons, and asks for confirmation before sending. Nothing is sent unless you type `YES`.

```bash
docker compose exec loki-telegram-listener \
  python replay_latest_loki_job.py
```

It shares the environment and session volume with the listener. Set `LOKI_BOT_ID` to the numeric ID shown in the listener log (`Found Loki bot: … (ID …)`).

## 6. Operations

- **Logs:** `docker compose logs -f loki-telegram-listener`
- **Restart:** `docker compose restart loki-telegram-listener`
- **Session lost / logged out:** stop the container, remove the matching file under `sessions/`, then start it again and scan the new QR code.
- **Bot not found:** open the Loki bot chat manually in the Telegram app, then restart the listener so it re-reads the dialog list.
- **n8n wedged:** look for `Task runner failed heartbeat check` in the n8n log. Restart n8n and wait for `Registered runner "JS Task Runner"` before replaying; a replay sent during startup can be accepted and then crash with `Workflow did not finish`.

## 7. Security

- `.env` and `sessions/` are git-ignored. Never commit either: the environment file holds the Telegram API hash, and a session file is a full login that can be used without a password.
- Treat the session as a credential. If a session file leaks, terminate that device from Telegram (`Settings → Devices`) and log in again.
- The n8n webhook is unauthenticated by default. Keep it on a private network or behind a reverse proxy; anyone who can reach it can start a workflow run.
- The listener has no inbound ports and makes only outbound connections to Telegram and n8n.
