"""Gmail HTML report delivery with safe retries and failure isolation (Phase 8).

Email failures never delete or hide local/Drive artifacts.  The delivery layer
records the failure and the runner retains the artifacts plus a delivery note so
the user can resend or inspect the report without losing data.
"""

from __future__ import annotations

import base64
import mimetypes
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

from app.database.models import DeliveryStatus
from app.storage.google_auth import GMAIL_SEND_SCOPE, GoogleCredentialError, load_google_credentials


class GmailError(RuntimeError):
    """Raised when Gmail message construction or delivery fails."""


class GmailTransientError(GmailError):
    """Raised for retryable delivery failures (rate limit / transient 5xx)."""


@dataclass
class EmailSendResult:
    status: DeliveryStatus
    recipient: str = ""
    subject: str = ""
    message_id: str = ""
    error: str = ""
    attachment_count: int = 0
    attempted_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class EmailClient(Protocol):
    """Minimal email interface used by the delivery orchestrator."""

    def send_html(
        self,
        *,
        recipient: str,
        subject: str,
        html_body: str,
        text_body: str = "",
        attachments: Sequence[str | Path] = (),
    ) -> EmailSendResult: ...


def _execute(request: Any) -> dict[str, Any]:
    if hasattr(request, "execute"):
        return request.execute()
    if isinstance(request, dict):
        return request
    raise GmailError("Gmail API request did not return an executable or result object.")


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, GmailTransientError):
        return True
    status = (
        getattr(exc, "status_code", None)
        or getattr(getattr(exc, "resp", None), "status", None)
        or getattr(exc, "code", None)
    )
    if status is not None:
        try:
            return int(status) in {429, 500, 502, 503, 504}
        except (TypeError, ValueError):
            return False
    text = str(exc).lower()
    return any(token in text for token in ("429", "rate limit", "temporarily unavailable", "timeout"))


def build_mime_message(
    *,
    recipient: str,
    subject: str,
    html_body: str,
    text_body: str = "",
    attachments: Sequence[str | Path] = (),
    sender_email: str = "",
) -> MIMEMultipart:
    """Build a private HTML+plain-text email, optionally attaching the report PDF."""
    message = MIMEMultipart("mixed")
    if sender_email:
        message["From"] = sender_email
    message["To"] = recipient
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain="internship-agent.local")

    alternative = MIMEMultipart("alternative")
    plain = text_body or "Open this email in an HTML-capable client for the full internship report."
    alternative.attach(MIMEText(plain, "plain", "utf-8"))
    alternative.attach(MIMEText(html_body, "html", "utf-8"))
    message.attach(alternative)

    for attachment in attachments:
        path = Path(attachment)
        if not path.is_file():
            continue
        guessed, _encoding = mimetypes.guess_type(str(path))
        part = MIMEApplication(path.read_bytes(), _subtype=_subtype_for(path, guessed))
        part.add_header(
            "Content-Disposition",
            "attachment",
            filename=path.name,
        )
        message.attach(part)

    return message


def _subtype_for(path: Path, guessed: str | None) -> str:
    if guessed and "/" in guessed:
        return guessed.split("/", 1)[1]
    return "octet-stream"


class GmailClient:
    """Gmail API sender using the authenticated user's `gmail.send` scope."""

    def __init__(
        self,
        *,
        credentials: Any | None = None,
        service: Any | None = None,
        max_retries: int = 3,
        sleep_fn: Callable[[float], None] = time.sleep,
        sender_email: str = "",
    ) -> None:
        self._credentials = credentials
        self._service = service
        self.max_retries = max(1, max_retries)
        self._sleep = sleep_fn
        self.sender_email = sender_email

    def describe(self) -> str:
        return "gmail"

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service
        if self._credentials is None:
            raise GmailError("Gmail credentials are not configured.")
        try:
            from googleapiclient.discovery import build  # type: ignore[import-not-found]
        except ImportError as exc:
            raise GmailError(
                "google-api-python-client is not installed; cannot send Gmail."
            ) from exc
        self._service = build(
            "gmail", "v1", credentials=self._credentials, cache_discovery=False
        )
        return self._service

    def send_html(
        self,
        *,
        recipient: str,
        subject: str,
        html_body: str,
        text_body: str = "",
        attachments: Sequence[str | Path] = (),
    ) -> EmailSendResult:
        if not recipient.strip():
            return EmailSendResult(
                status=DeliveryStatus.SKIPPED,
                subject=subject,
                error="No Gmail recipient configured.",
            )
        try:
            message = build_mime_message(
                recipient=recipient,
                subject=subject,
                html_body=html_body,
                text_body=text_body,
                attachments=attachments,
                sender_email=self.sender_email,
            )
            raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        except Exception as exc:
            return EmailSendResult(
                status=DeliveryStatus.FAILED,
                recipient=recipient,
                subject=subject,
                error=f"Could not build email: {exc}",
                attachment_count=len(attachments),
            )

        last_error = ""
        for attempt in range(self.max_retries):
            try:
                result = _execute(
                    self._get_service()
                    .users()
                    .messages()
                    .send(userId="me", body={"raw": raw})
                )
                return EmailSendResult(
                    status=DeliveryStatus.SUCCESS,
                    recipient=recipient,
                    subject=subject,
                    message_id=str(result.get("id", "")),
                    attachment_count=len(attachments),
                )
            except Exception as exc:
                last_error = str(exc)
                if _is_transient(exc) and attempt + 1 < self.max_retries:
                    self._sleep(min(4.0, 0.5 * (2**attempt)))
                    continue
                break

        return EmailSendResult(
            status=DeliveryStatus.FAILED,
            recipient=recipient,
            subject=subject,
            error=f"Gmail delivery failed: {last_error}",
            attachment_count=len(attachments),
        )


@dataclass
class MockEmailClient:
    """In-memory Gmail client for mock mode and failure-path tests."""

    simulate_failure: bool = False
    failure_message: str = "Simulated Gmail delivery failure."
    sent: list[dict[str, Any]] = field(default_factory=list)

    def describe(self) -> str:
        return "mock_gmail"

    def send_html(
        self,
        *,
        recipient: str,
        subject: str,
        html_body: str,
        text_body: str = "",
        attachments: Sequence[str | Path] = (),
    ) -> EmailSendResult:
        record = {
            "recipient": recipient,
            "subject": subject,
            "html_body": html_body,
            "text_body": text_body,
            "attachments": [str(path) for path in attachments],
        }
        self.sent.append(record)
        if not recipient.strip():
            return EmailSendResult(
                status=DeliveryStatus.SKIPPED,
                subject=subject,
                error="No Gmail recipient configured.",
                attachment_count=len(attachments),
            )
        if self.simulate_failure:
            return EmailSendResult(
                status=DeliveryStatus.FAILED,
                recipient=recipient,
                subject=subject,
                error=self.failure_message,
                attachment_count=len(attachments),
            )
        return EmailSendResult(
            status=DeliveryStatus.SUCCESS,
            recipient=recipient,
            subject=subject,
            message_id=f"mock-{uuid.uuid4().hex[:12]}",
            attachment_count=len(attachments),
        )


def build_email_client(settings: Any) -> EmailClient | None:
    """Return a Gmail client for the current mode, or None when delivery is off."""
    if not getattr(settings, "delivery_enabled", True):
        return None
    if getattr(settings, "mock_mode", True):
        return MockEmailClient()
    recipient = str(getattr(settings, "gmail_recipient_email", "") or "").strip()
    if not recipient:
        return None
    try:
        credentials = load_google_credentials(settings, [GMAIL_SEND_SCOPE])
    except GoogleCredentialError:
        return None
    return GmailClient(
        credentials=credentials,
        max_retries=int(getattr(settings, "gmail_max_retries", 3)),
    )
