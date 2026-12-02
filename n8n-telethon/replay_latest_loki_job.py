"""Replay the latest Loki job notification to the n8n webhook.

Useful when the listener could not forward a message (for example, n8n was
restarting). It picks the newest Loki message that has a job URL button and
asks for confirmation before sending anything.
"""

import asyncio
import json
import os
import urllib.error
import urllib.request

from telethon import TelegramClient

API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION = os.environ.get("TG_SESSION", "/data/n8n_listener")
WEBHOOK = os.environ["N8N_WEBHOOK_URL"]
LOKI_BOT_ID = int(os.environ["LOKI_BOT_ID"])
TIMEOUT = float(os.environ.get("N8N_TIMEOUT", "180"))

JOB_BUTTON_LABELS = (
    "view job",
    "view project",
    "عرض الوظيفة",
    "عرض المشروع",
)


def is_job_button(text):
    text = (text or "").lower()
    return any(label in text for label in JOB_BUTTON_LABELS)


async def main():
    client = TelegramClient(SESSION, API_ID, API_HASH)
    await client.connect()

    try:
        if not await client.is_user_authorized():
            raise RuntimeError("Telethon session is not authorized.")

        entity = await client.get_entity(LOKI_BOT_ID)
        print(f"Reading latest messages from Loki bot: {entity.id}")

        selected = None

        async for message in client.iter_messages(entity, limit=100):
            if not message.message:
                continue

            buttons = []

            for row in (message.buttons or []):
                for button in row:
                    url = getattr(button, "url", None)
                    label = getattr(button, "text", "") or ""

                    if url:
                        buttons.append({
                            "text": label,
                            "url": url,
                        })

            if not any(is_job_button(b["text"]) for b in buttons):
                continue

            selected = {
                "source": "Loki",
                "text": message.message,
                "buttons": buttons,
                "telegram_chat_id": message.chat_id,
                "telegram_message_id": message.id,
            }
            break

        if not selected:
            raise RuntimeError(
                "No recent Loki job notification with a URL button found."
            )

        print("\nSelected notification:")
        print("Message ID:", selected["telegram_message_id"])
        print("Chat ID:", selected["telegram_chat_id"])
        print("Text:\n", selected["text"])
        print("Buttons:", json.dumps(selected["buttons"], ensure_ascii=False))

        confirm = input(
            "\nSend this notification to the n8n webhook? Type YES: "
        ).strip()

        if confirm != "YES":
            print("Cancelled; nothing was sent.")
            return

        payload = json.dumps(
            selected, ensure_ascii=False
        ).encode("utf-8")

        request = urllib.request.Request(
            WEBHOOK,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                print("\nWebhook HTTP status:", response.status)
                print(response.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as error:
            print("\nWebhook HTTP error:", error.code)
            print(error.read().decode("utf-8", errors="replace"))
            raise

    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
