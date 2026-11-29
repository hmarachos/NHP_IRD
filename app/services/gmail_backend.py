"""Django email backend backed by Gmail's send-only API."""

from __future__ import annotations

from django.core.mail.backends.base import BaseEmailBackend

from app.services.gmail_api import send_raw_message


class GmailApiEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        sent = 0
        for email_message in email_messages:
            try:
                message = email_message.message()
                send_raw_message(message.as_bytes())
                sent += 1
            except Exception:
                if not self.fail_silently:
                    raise
        return sent
