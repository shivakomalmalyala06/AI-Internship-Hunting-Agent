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
from app.utils.logging import redact_pii_text
from app.utils.validation import is_valid_email_address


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


def _error_status(exc: Exception) -> int | None:
    status = (
        getattr(exc, "status_code", None)
        or getattr(getattr(exc, "resp", None), "status", None)
        or getattr(exc, "code", None)
    )
    if status is None:
        return None
    try:
        return int(status)
    except (TypeError, ValueError):
        return None


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, GmailTransientError):
        return True
    status = _error_status(exc)
    if status is not None:
        return status in {429, 500, 502, 503, 504}
    text = str(exc).lower()
    return any(token in text for token in ("429", "rate limit", "temporarily unavailable", "timeout"))


def _is_sender_rejection(exc: Exception) -> bool:
    """Detect Gmail rejecting the From address as an unauthorised sender."""
    status = _error_status(exc)
    text = str(exc).lower()
    if status is not None and status not in {400, 403}:
        return False
    if status is None and not any(code in text for code in ("400", "403")):
        return False
    markers = (
        "from address",
        "from header",
        "sendas",
        "send-as",
        "send as",
        "alias",
        "not allowed to send",
        "sender address",
        "invalid sender",
        "sender not allowed",
        "sender is not allowed",
        "unauthorized sender",
        "unauthorised sender",
    )
    return any(marker in text for marker in markers)


def _safe_error_text(
    exc: Exception,
    *,
    sender: str = "",
    recipient: str = "",
    limit: int = 500,
) -> str:
    """Return a redacted, bounded error message safe for results and history."""
    raw = " ".join(str(exc).split()) or type(exc).__name__
    redacted = redact_pii_text(raw, extra_terms=(sender, recipient))
    if len(redacted) > limit:
        redacted = redacted[: limit - 3] + "..."
    return redacted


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
    sender = sender_email.strip()
    if not sender:
        raise GmailError(
            "Gmail sender email is required. Configure GMAIL_SENDER_EMAIL with the "
            "authenticated Gmail account or a verified Gmail send-as alias."
        )
    if not is_valid_email_address(sender):
        raise GmailError("Configured Gmail sender email is not a valid address.")
    if not recipient or not is_valid_email_address(recipient):
        raise GmailError("Gmail recipient email is not a valid address.")
    message = MIMEMultipart("mixed")
    message["From"] = sender
    message["To"] = recipient.strip()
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
        self.sender_email = sender_email.strip()
        if self.sender_email and not is_valid_email_address(self.sender_email):
            raise GmailError("Configured Gmail sender email is not a valid address.")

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

    def _resolve_sender(self) -> str:
        """Return the required configured sender without extra-scope API calls.

        The least-privilege ``gmail.send`` scope allows ``users.messages.send`` only;
        it does not permit ``users.getProfile`` or ``users.settings.sendAs.list``.
        Gmail itself enforces that the MIME From address is the authenticated account
        or a verified send-as alias when the message is sent.
        """
        candidate = self.sender_email.strip()
        if not candidate:
            raise GmailError(
                "GMAIL_SENDER_EMAIL is not configured. The gmail.send-only OAuth scope "
                "cannot read the Gmail profile; set GMAIL_SENDER_EMAIL to the "
                "authenticated Gmail account or a verified Gmail send-as alias."
            )
        if not is_valid_email_address(candidate):
            raise GmailError("Configured Gmail sender email is not a valid address.")
        self.sender_email = candidate
        return candidate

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
            sender = self._resolve_sender()
            service = self._get_service()
            message = build_mime_message(
                recipient=recipient,
                subject=subject,
                html_body=html_body,
                text_body=text_body,
                attachments=attachments,
                sender_email=sender,
            )
            raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        except GmailError as exc:
            return EmailSendResult(
                status=DeliveryStatus.FAILED,
                recipient=recipient,
                subject=subject,
                error=str(exc),
                attachment_count=len(attachments),
            )
        except Exception:
            return EmailSendResult(
                status=DeliveryStatus.FAILED,
                recipient=recipient,
                subject=subject,
                error="Could not build Gmail message safely.",
                attachment_count=len(attachments),
            )

        last_error = ""
        for attempt in range(self.max_retries):
            try:
                result = _execute(
                    service.users()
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
                if _is_sender_rejection(exc):
                    return EmailSendResult(
                        status=DeliveryStatus.FAILED,
                        recipient=recipient,
                        subject=subject,
                        error=(
                            "Gmail rejected the configured sender address. Set "
                            "GMAIL_SENDER_EMAIL to the authenticated Gmail account "
                            "or a verified Gmail send-as alias."
                        ),
                        attachment_count=len(attachments),
                    )
                last_error = _safe_error_text(exc, sender=sender, recipient=recipient)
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


def build_email_client(
    settings: Any,
    *,
    credentials: Any | None = None,
) -> EmailClient | None:
    """Return a Gmail client for the current mode, or None when delivery is off.

    In live mode with delivery enabled, missing recipient or unusable Google
    credentials raise a safe error so the caller can report the exact cause.
    A blank ``GMAIL_SENDER_EMAIL`` remains a safe send-time configuration error,
    preserving existing delivery isolation behavior.
    """
    if not getattr(settings, "delivery_enabled", True):
        return None
    if getattr(settings, "mock_mode", True):
        return MockEmailClient()
    recipient = str(getattr(settings, "gmail_recipient_email", "") or "").strip()
    if not recipient:
        raise GmailError("GMAIL_RECIPIENT_EMAIL is not configured.")
    if not is_valid_email_address(recipient):
        raise GmailError("GMAIL_RECIPIENT_EMAIL is not a valid email address.")
    sender = str(getattr(settings, "gmail_sender_email", "") or "").strip()
    if sender and not is_valid_email_address(sender):
        raise GmailError("Configured Gmail sender email is not a valid address.")
    if credentials is None:
        credentials = load_google_credentials(settings, [GMAIL_SEND_SCOPE])
    return GmailClient(
        credentials=credentials,
        max_retries=int(getattr(settings, "gmail_max_retries", 3)),
        sender_email=sender,
    )
