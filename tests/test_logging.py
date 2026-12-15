"""Unit tests for structured logging and secret redaction."""

from __future__ import annotations

import io
import json
import logging

from app.utils.logging import (
    REDACTED,
    JsonLogFormatter,
    SecretRedactionFilter,
    get_logger,
    log_stage,
    redact_pii_text,
    setup_logging,
)


def test_json_logging_includes_run_id_and_redacts_secrets() -> None:
    stream = io.StringIO()
    logger = setup_logging(
        level="INFO",
        log_format="json",
        run_id="run_test_123",
        secrets=["my-super-secret-value"],
    )
    # Redirect handler stream to in-memory buffer for deterministic assertion
    handler = logger.handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)
    assert isinstance(handler.formatter, JsonLogFormatter)

    child = get_logger("test.component")
    child.info(
        "Testing secret AIzaSySecretKey1234567890 and fc-firecrawl12345 and my-super-secret-value",
        extra={"extra_fields": {"api_key": "should-hide", "note": "Bearer ya29.abcdef1234567890"}},
    )
    log_stage(child, "discovery", "completed", discovered=4)

    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2

    first = json.loads(lines[0])
    assert first["run_id"] == "run_test_123"
    assert "AIzaSySecretKey" not in first["message"]
    assert "fc-firecrawl" not in first["message"]
    assert "my-super-secret-value" not in first["message"]
    assert REDACTED in first["message"]
    assert first["details"]["api_key"] == REDACTED
    assert "ya29.abcdef" not in first["details"]["note"]

    second = json.loads(lines[1])
    assert second["details"]["stage"] == "discovery"
    assert second["details"]["discovered"] == 4


def test_logging_and_filter_redact_pii_emails_and_resume_filenames() -> None:
    stream = io.StringIO()
    logger = setup_logging(
        level="INFO",
        log_format="json",
        run_id="run_test_pii",
        secrets=["Shiva", "Komal", "batch2-secret-SENTINEL-12345"],
    )
    handler = logger.handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)

    child = get_logger("test.pii")
    child.error(
        "delivery failed for candidate.private@example.com Shiva Komal "
        "Acme_Backend_Shiva_Resume.pdf token batch2-secret-SENTINEL-12345",
        extra={
            "extra_fields": {
                "recipient": "candidate.private@example.com",
                "resume": "Acme_Backend_Shiva_Resume.pdf",
                "note": "Shiva Komal",
            }
        },
    )

    rendered = stream.getvalue()
    assert "candidate.private@example.com" not in rendered
    assert "Shiva" not in rendered
    assert "Komal" not in rendered
    assert "Acme_Backend_Shiva_Resume.pdf" not in rendered
    assert "batch2-secret-SENTINEL-12345" not in rendered
    payload = json.loads(rendered.splitlines()[0])
    assert "[REDACTED_EMAIL]" in payload["message"]
    assert "[REDACTED_FILENAME]" in payload["message"]
    assert payload["details"]["recipient"] == "[REDACTED_EMAIL]"
    assert payload["details"]["resume"] == "[REDACTED_FILENAME]"

    sanitized = redact_pii_text(
        "resume Acme_Backend_Shiva_Resume.pdf email candidate.private@example.com",
        ["Shiva"],
    )
    assert "Acme_Backend_Shiva_Resume.pdf" not in sanitized
    assert "candidate.private@example.com" not in sanitized


def test_secret_redaction_filter_handles_empty_secrets() -> None:
    flt = SecretRedactionFilter(secrets=["", "abc"])
    record = logging.LogRecord(
        name="internship_agent.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Safe message with token=raw_secret_token_999",
        args=(),
        exc_info=None,
    )
    assert flt.filter(record) is True
    assert "raw_secret_token_999" not in str(record.msg)
    assert REDACTED in str(record.msg)
