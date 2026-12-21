"""Register the bot webhook with its secret token.

Usage: python scripts/set_telegram_webhook.py https://<api-host>/api/telegram/webhook
Reads TELEGRAM_BOT_TOKEN and TELEGRAM_WEBHOOK_SECRET from the environment / .env.
"""

import sys

import httpx

from app.config import settings

if __name__ == "__main__":
    url = sys.argv[1]
    resp = httpx.post(
        f"https://api.telegram.org/bot{settings.telegram_bot_token}/setWebhook",
        json={
            "url": url,
            "secret_token": settings.telegram_webhook_secret,
            "allowed_updates": ["callback_query", "message"],
        },
        timeout=15,
    )
    print(resp.status_code, resp.json().get("description"))
