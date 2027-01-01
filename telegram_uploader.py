import html
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

import requests

from scrapers.common import build_session

BOT_API_LIMIT_MB = 50.0


def _redact_token(text, token):
    encoded = quote(token, safe="")
    redacted = str(text).replace(token, "***").replace(encoded, "***")
    return re.sub(r"/bot[^/\s?#]+/", "/bot***/", redacted)


def build_caption(name, date):
    return (
        f"📰 <b>{html.escape(name)} E-Paper</b>\n"
        f"📅 <b>{date}</b>\n\n"
        "📢 <b>Daily Odisha Newspapers</b>\n"
        '<a href="https://t.me/odisha_newspaper">🔗 @odisha_newspaper</a>'
    )


def send_pdf_to_telegram(pdf_path, caption):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        print("❌ Telegram Bot API credentials are missing.")
        return False

    size_mb = os.path.getsize(pdf_path) / (1024 * 1024)
    if size_mb >= BOT_API_LIMIT_MB:
        print(f"❌ PDF is {size_mb:.2f} MB (>= {BOT_API_LIMIT_MB:.0f} MB Bot API limit); cannot upload.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendDocument"

    with build_session(retries=0) as session:
        for attempt in range(1, 4):
            retry_wait = 3 * attempt
            try:
                with open(pdf_path, "rb") as file:
                    response = session.post(
                        url,
                        data={
                            "chat_id": chat_id,
                            "caption": caption,
                            "parse_mode": "HTML",
                        },
                        files={
                            "document": (
                                Path(pdf_path).name,
                                file,
                                "application/pdf",
                            )
                        },
                        timeout=(15, 300),
                    )

                if response.ok:
                    payload = None
                    try:
                        payload = response.json()
                    except ValueError:
                        pass
                    if isinstance(payload, dict) and payload.get("ok") is True:
                        print("✅ Telegram Bot API upload succeeded.")
                        return True
                    print(f"❌ Telegram Bot API returned non-OK body (attempt {attempt}/3).")
                    return False

                safe_body = _redact_token(response.text, token)[:300]
                print(f"❌ Telegram Bot API upload failed (attempt {attempt}/3): HTTP {response.status_code} {safe_body}")
                if response.status_code == 429:
                    try:
                        retry_after = int(response.json().get("parameters", {}).get("retry_after", 0))
                        if retry_after > 0:
                            retry_wait = min(retry_after + 1, 90)
                    except (ValueError, TypeError, AttributeError):
                        pass
                if response.status_code not in (429, 500, 502, 503, 504):
                    return False
            except requests.RequestException as exc:
                safe_err = _redact_token(exc, token)
                print(f"❌ Telegram Bot API request failed (attempt {attempt}/3): {type(exc).__name__}: {safe_err}")
            if attempt < 3:
                time.sleep(retry_wait)
    return False
