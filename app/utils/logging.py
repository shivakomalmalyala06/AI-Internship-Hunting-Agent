"""Structured logging and secret redaction for the AI Internship Hunting Agent."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any, Iterable

_RUN_ID_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("run_id", default="no-run-id")

REDACTED = "[REDACTED]"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AIza[0-9A-Za-z\-_]{16,}"),
    re.compile(r"fc-[0-9A-Za-z\-_]{8,}"),
    re.compile(r"sk-[0-9A-Za-z\-_]{10,}"),
    re.compile(r"ya29\.[0-9A-Za-z\-_]{12,}"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(
        r"((?:api_key|apikey|token|secret|password|client_secret)\s*[=:]\s*['\"]?)([^'\",\s}]+)",
        re.IGNORECASE,
    ),
    re.compile(r"gh[pousr]_[0-9A-Za-z]{16,}"),
    re.compile(r"github_pat_[0-9A-Za-z_]{20,}"),
)

_EMAIL_PATTERN = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_RESUME_FILENAME_PATTERN = re.compile(
    r"[A-Za-z0-9._-]*_Resume\.(?:pdf|docx)", re.IGNORECASE
)
_REDACTED_EMAIL = "[REDACTED_EMAIL]"
_REDACTED_FILENAME = "[REDACTED_FILENAME]"


def set_run_id_context(run_id: str) -> None:
    """Bind the active run_id to the current execution context."""
    _RUN_ID_CTX.set(run_id)


def get_run_id_context() -> str:
    """Return the active run_id from context."""
    return _RUN_ID_CTX.get()


def redact_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Redact known secret values and common credential patterns from text."""
    if not text:
        return text

    sanitized = text
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            sanitized = sanitized.replace(secret, REDACTED)

    for index, pattern in enumerate(_SECRET_PATTERNS):
        if index in (4, 5):
            sanitized = pattern.sub(rf"\1{REDACTED}", sanitized)
        else:
            sanitized = pattern.sub(REDACTED, sanitized)

    return sanitized


def redact_pii_text(text: str, extra_terms: Iterable[str] = ()) -> str:
    """Redact secrets plus candidate-like PII from operational text.

    Email addresses and generated resume filenames are removed in addition to
    the secret shapes handled by :func:`redact_text`.  ``extra_terms`` can carry
    configured candidate-name tokens for history/error sanitization.
    """
    if not text:
        return text
    terms = [term for term in extra_terms if term and len(term.strip()) >= 2]
    # Redact filenames before literal candidate-name terms so a resume filename
    # such as "Company_Role_Shiva_Resume.pdf" is replaced as one unit.
    sanitized = _RESUME_FILENAME_PATTERN.sub(_REDACTED_FILENAME, text)
    sanitized = _EMAIL_PATTERN.sub(_REDACTED_EMAIL, sanitized)
    sanitized = redact_text(sanitized, terms)
    # redact_text enforces a minimum length for secret patterns, but explicit
    # candidate-name terms may legitimately be two or three characters long.
    for term in terms:
        cleaned = term.strip()
        if 2 <= len(cleaned) < 4:
            sanitized = sanitized.replace(cleaned, REDACTED)
    return sanitized


def _redact_value(value: Any, extra_secrets: tuple[str, ...]) -> Any:
    """Recursively sanitize strings, dicts, and lists before logging."""
    if isinstance(value, str):
        return redact_pii_text(value, extra_secrets)
    if isinstance(value, dict):
        return {
            key: (
                REDACTED
                if any(tok in str(key).lower() for tok in ("key", "token", "secret", "password"))
                and isinstance(val, str)
                and val != ""
                else _redact_value(val, extra_secrets)
            )
            for key, val in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_value(item, extra_secrets) for item in value]
    return value


class SecretRedactionFilter(logging.Filter):
    """Logging filter that strips secrets and assigns run_id to every record."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets: tuple[str, ...] = tuple(s for s in secrets if s)

    def update_secrets(self, secrets: Iterable[str]) -> None:
        """Update explicit secret values to redact from logs."""
        self._secrets = tuple(s for s in secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "run_id") or not getattr(record, "run_id"):
            record.run_id = get_run_id_context()

        if isinstance(record.msg, str):
            record.msg = redact_pii_text(record.msg, self._secrets)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(_redact_value(arg, self._secrets) for arg in record.args)
            elif isinstance(record.args, dict):
                record.args = _redact_value(record.args, self._secrets)

        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            record.extra_fields = _redact_value(extra_fields, self._secrets)

        return True


class JsonLogFormatter(logging.Formatter):
    """Formats log records as single-line JSON for local and CI observability."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "run_id": getattr(record, "run_id", get_run_id_context()),
            "message": record.getMessage(),
        }
        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict) and extra_fields:
            payload["details"] = extra_fields
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class TextLogFormatter(logging.Formatter):
    """Human-readable structured console formatter."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        run_id = getattr(record, "run_id", get_run_id_context())
        base = f"{ts} | {record.levelname:<8} | run={run_id} | {record.name} | {record.getMessage()}"
        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict) and extra_fields:
            base += f" | details={json.dumps(extra_fields, default=str)}"
        if record.exc_info:
            base += f"\n{self.formatException(record.exc_info)}"
        return base


def setup_logging(
    level: str = "INFO",
    log_format: str = "json",
    run_id: str | None = None,
    secrets: Iterable[str] = (),
) -> logging.Logger:
    """Configure root application logger with structured output and secret redaction."""
    if run_id:
        set_run_id_context(run_id)

    app_logger = logging.getLogger("internship_agent")
    app_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    app_logger.propagate = False

    # Replace existing handlers cleanly so repeated setup calls (e.g., tests) don't duplicate logs.
    for existing in list(app_logger.handlers):
        app_logger.removeHandler(existing)

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(getattr(logging, level.upper(), logging.INFO))
    formatter: logging.Formatter = (
        JsonLogFormatter() if log_format.lower() == "json" else TextLogFormatter()
    )
    handler.setFormatter(formatter)
    handler.addFilter(SecretRedactionFilter(secrets=secrets))
    app_logger.addHandler(handler)
    return app_logger


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the root `internship_agent` namespace."""
    if name.startswith("internship_agent"):
        return logging.getLogger(name)
    return logging.getLogger(f"internship_agent.{name}")


def log_stage(
    logger: logging.Logger,
    stage: str,
    status: str,
    *,
    error_category: str | None = None,
    **counts_or_fields: Any,
) -> None:
    """Emit a consistent structured stage event (start/end/error)."""
    details: dict[str, Any] = {"stage": stage, "status": status}
    if error_category:
        details["error_category"] = error_category
    details.update(counts_or_fields)
    level = logging.ERROR if status.lower() in {"failed", "error"} else logging.INFO
    logger.log(level, f"stage={stage} status={status}", extra={"extra_fields": details})
