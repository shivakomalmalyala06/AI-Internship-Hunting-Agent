"""Gmail notification delivery (Phase 8)."""

from app.notifications.gmail_client import (
    EmailClient,
    EmailSendResult,
    GmailClient,
    GmailError,
    GmailTransientError,
    MockEmailClient,
    build_email_client,
    build_mime_message,
)

__all__ = [
    "EmailClient",
    "EmailSendResult",
    "GmailClient",
    "GmailError",
    "GmailTransientError",
    "MockEmailClient",
    "build_email_client",
    "build_mime_message",
]
