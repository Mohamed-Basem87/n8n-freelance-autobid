import asyncio
import logging
import os
import sys
import time

import qrcode
import requests
from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION = "/data/n8n_listener_alt"
N8N_WEBHOOK_URL = os.environ["N8N_WEBHOOK_URL"]
# n8n can take well over 15s to accept a webhook on a loaded host; a short
# timeout aborts the request body and the workflow never starts.
N8N_TIMEOUT = float(os.environ.get("N8N_TIMEOUT", "180"))
N8N_RETRIES = max(1, int(os.environ.get("N8N_RETRIES", "3")))
N8N_RETRY_DELAYS = (10, 30)

client = TelegramClient(
    SESSION,
    API_ID,
    API_HASH,
    device_model="n8n Telethon Listener",
    system_version="Linux",
    app_version="1.0",
)


def forward_to_n8n(payload, timeout=None):
    """POST the payload to n8n, retrying transient failures.

    Retries cover timeouts and connection errors. A raised-for-status error
    (4xx/5xx) is retried as well because the webhook may still be warming up.
    """
    timeout = N8N_TIMEOUT if timeout is None else timeout
    last_error = None

    for attempt in range(1, N8N_RETRIES + 1):
        try:
            response = requests.post(
                N8N_WEBHOOK_URL,
                json=payload,
                timeout=timeout,
            )
            response.raise_for_status()
            return response
        except Exception as error:
            last_error = error
            if attempt >= N8N_RETRIES:
                break
            delay = N8N_RETRY_DELAYS[
                min(attempt - 1, len(N8N_RETRY_DELAYS) - 1)
            ]
            logging.warning(
                "n8n webhook attempt %s/%s failed for message %s: %s; "
                "retrying in %ss",
                attempt,
                N8N_RETRIES,
                payload.get("telegram_message_id"),
                error,
                delay,
            )
            time.sleep(delay)

    raise last_error


async def login():
    await client.connect()

    if await client.is_user_authorized():
        return

    qr = await client.qr_login()

    while True:
        print("\nScan this QR with Telegram:")
        code = qrcode.QRCode(border=1)
        code.add_data(qr.url)
        code.print_ascii(invert=True)
        print(
            "Telegram → Settings → Devices → Link Desktop Device",
            flush=True,
        )

        try:
            await qr.wait(timeout=20)
            logging.info("QR login successful.")
            return
        except asyncio.TimeoutError:
            logging.info("QR expired; generating a fresh one.")
            await qr.recreate()
        except SessionPasswordNeededError:
            password = input(
                "Enter your Telegram two-step verification password: "
            )
            await client.sign_in(password=password)
            return


async def main():
    await login()

    me = await client.get_me()
    logging.info("Logged in as %s (ID %s)", me.first_name, me.id)

    target_bot_id = None

    async for dialog in client.iter_dialogs():
        entity = dialog.entity

        if (
            dialog.is_user
            and dialog.name
            and dialog.name.casefold() == "loki"
            and getattr(entity, "bot", False)
        ):
            target_bot_id = entity.id
            logging.info(
                "Found Loki bot: %s (ID %s)",
                dialog.name,
                target_bot_id,
            )
            break

    if target_bot_id is None:
        raise RuntimeError(
            "Could not find Loki's private bot chat. "
            "Open the bot chat with this Telegram account first."
        )

    @client.on(events.NewMessage)
    async def handle_message(event):
        if event.sender_id != target_bot_id:
            return

        message = event.message

        buttons = []
        if message.buttons:
            for row in message.buttons:
                for button in row:
                    if getattr(button, "url", None):
                        buttons.append({
                            "text": button.text,
                            "url": button.url,
                        })

        payload = {
            "source": "Loki",
            "telegram_chat_id": event.chat_id,
            "telegram_message_id": message.id,
            "date": message.date.isoformat() if message.date else None,
            "text": message.message or "",
            "buttons": buttons,
        }

        try:
            response = await asyncio.to_thread(
                forward_to_n8n,
                payload,
            )
            logging.info(
                "Forwarded Loki message %s (HTTP %s)",
                message.id,
                response.status_code,
            )
        except Exception:
            logging.exception(
                "Failed to forward Loki message %s after %s attempt(s)",
                message.id,
                N8N_RETRIES,
            )

    logging.info("Listening for new Loki messages...")
    await client.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Listener stopped.")
    except Exception:
        logging.exception("Listener failed.")
        sys.exit(1)
