"""Send application mail through Gmail API using the narrow send-only scope."""

from __future__ import annotations

import base64
import threading

from django.conf import settings


GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
_service = None
_service_lock = threading.Lock()


def _gmail_service():
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                from google.oauth2.credentials import Credentials
                from googleapiclient.discovery import build

                required = (
                    settings.GOOGLE_DRIVE_CLIENT_ID,
                    settings.GOOGLE_DRIVE_CLIENT_SECRET,
                    settings.GOOGLE_DRIVE_REFRESH_TOKEN,
                )
                if not all(required):
                    raise RuntimeError("Gmail API не настроен: отсутствуют OAuth credentials.")
                credentials = Credentials(
                    token=None,
                    refresh_token=settings.GOOGLE_DRIVE_REFRESH_TOKEN,
                    token_uri="https://oauth2.googleapis.com/token",
                    client_id=settings.GOOGLE_DRIVE_CLIENT_ID,
                    client_secret=settings.GOOGLE_DRIVE_CLIENT_SECRET,
                    scopes=[GMAIL_SEND_SCOPE],
                )
                _service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
    return _service


def send_raw_message(message_bytes: bytes) -> None:
    """Send one RFC 2822 message as the authenticated Gmail account."""
    raw = base64.urlsafe_b64encode(message_bytes).decode("ascii").rstrip("=")
    _gmail_service().users().messages().send(
        userId="me", body={"raw": raw},
    ).execute()
