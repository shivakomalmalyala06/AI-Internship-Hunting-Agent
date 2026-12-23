"""Preflight validation for scheduled GitHub Actions deployment (Phase 9).

This runs before configuration validation and before any agent API quota is
spent.  It checks that the required secrets and repository context are present
and structurally plausible, and never prints secret values.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any, Callable, Mapping, Sequence, TextIO

from app.storage.google_auth import (
    DRIVE_FILE_SCOPE,
    GMAIL_SEND_SCOPE,
    GoogleCredentialError,
    load_google_credentials_from_raw,
    validate_authorized_user_token_json,
)
from app.utils.validation import is_valid_email_address

_REPOSITORY_RE = re.compile(r"^[^/\s]+/[^/\s]+$")


def _text(environ: Mapping[str, str], key: str) -> str:
    value = environ.get(key)
    return "" if value is None else str(value).strip()


def _parse_bool(value: Any, default: bool) -> bool | None:
    if value is None or str(value).strip() == "":
        return default
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return None


def _check_google_token(raw_token: str) -> tuple[list[str], list[str]]:
    """Validate OAuth token structure using the shared value-free validator."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        validate_authorized_user_token_json(
            raw_token, (DRIVE_FILE_SCOPE, GMAIL_SEND_SCOPE)
        )
    except GoogleCredentialError as exc:
        errors.append(str(exc))
    return errors, warnings


def _default_credential_loader(raw_token: str, scopes: Sequence[str]) -> Any:
    return load_google_credentials_from_raw(raw_token, scopes)


def run_preflight(
    environ: Mapping[str, str] | None = None,
    *,
    credential_loader: Callable[[str, Sequence[str]], Any] | None = None,
) -> dict[str, Any]:
    """Return a safe, structured preflight report for a deployment run.

    When all delivery configuration is structurally valid, credentials are
    constructed/refreshed through the shared loader so expired, revoked, or
    otherwise unusable tokens fail before any AI/discovery quota is spent.
    Tests inject ``credential_loader`` to keep verification offline.
    """
    env = os.environ if environ is None else environ
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, str] = {}

    mock_mode = _parse_bool(env.get("MOCK_MODE"), default=True)
    if mock_mode is None:
        checks["live_mode"] = "invalid"
        errors.append(
            "MOCK_MODE must be a boolean value; set MOCK_MODE=false for deployment runs."
        )
    elif mock_mode:
        checks["live_mode"] = "mock_enabled"
        errors.append("MOCK_MODE must be false for scheduled deployment runs.")
    else:
        checks["live_mode"] = "ok"

    for key in ("GEMINI_API_KEY", "FIRECRAWL_API_KEY"):
        check_name = key.lower()
        if _text(env, key):
            checks[check_name] = "configured"
        else:
            checks[check_name] = "missing"
            errors.append(f"{key} is not configured as a GitHub Actions secret.")

    raw_delivery = env.get("DELIVERY_ENABLED")
    delivery_enabled = _parse_bool(raw_delivery, default=True)
    if delivery_enabled is None:
        checks["delivery_enabled"] = "invalid"
        errors.append("DELIVERY_ENABLED must be true or false.")
        delivery_enabled = True
    else:
        checks["delivery_enabled"] = "true" if delivery_enabled else "false"

    if delivery_enabled:
        delivery_errors_before = len(errors)
        raw_google_token = _text(env, "GOOGLE_OAUTH_TOKEN_JSON")
        token_errors, token_warnings = _check_google_token(raw_google_token)
        errors.extend(token_errors)
        warnings.extend(token_warnings)
        if not raw_google_token:
            checks["google_oauth_token"] = "missing"
        elif token_errors:
            checks["google_oauth_token"] = "invalid"
        else:
            checks["google_oauth_token"] = "configured"

        recipient = _text(env, "GMAIL_RECIPIENT_EMAIL")
        if not recipient:
            checks["gmail_recipient"] = "missing"
            errors.append(
                "GMAIL_RECIPIENT_EMAIL is not configured as a GitHub Actions secret."
            )
        elif not is_valid_email_address(recipient):
            checks["gmail_recipient"] = "invalid"
            errors.append(
                "GMAIL_RECIPIENT_EMAIL does not look like a valid email address "
                "(value not shown)."
            )
        else:
            checks["gmail_recipient"] = "configured"

        sender = _text(env, "GMAIL_SENDER_EMAIL")
        if not sender:
            checks["gmail_sender"] = "missing"
            errors.append(
                "GMAIL_SENDER_EMAIL is not configured. The least-privilege "
                "gmail.send-only OAuth token cannot read the Gmail profile; set "
                "GMAIL_SENDER_EMAIL to the authenticated Gmail account or a verified "
                "Gmail send-as alias."
            )
        elif not is_valid_email_address(sender):
            checks["gmail_sender"] = "invalid"
            errors.append(
                "GMAIL_SENDER_EMAIL does not look like a valid email address "
                "(value not shown)."
            )
        else:
            checks["gmail_sender"] = "configured"

        if (
            raw_google_token
            and not token_errors
            and len(errors) == delivery_errors_before
        ):
            loader = credential_loader or _default_credential_loader
            try:
                loader(raw_google_token, (DRIVE_FILE_SCOPE, GMAIL_SEND_SCOPE))
            except GoogleCredentialError as exc:
                errors.append(str(exc))
                checks["google_oauth_token"] = "unusable"
            except Exception:
                errors.append(
                    "GOOGLE_OAUTH_TOKEN_JSON could not be validated safely "
                    "(value not shown)."
                )
                checks["google_oauth_token"] = "unusable"
    else:
        checks["google_oauth_token"] = "delivery_disabled"
        checks["gmail_recipient"] = "delivery_disabled"
        checks["gmail_sender"] = "delivery_disabled"

    if _text(env, "GITHUB_TOKEN"):
        checks["github_token"] = "configured"
    else:
        checks["github_token"] = "missing"
        errors.append(
            "GITHUB_TOKEN is not available; the workflow must pass secrets.GITHUB_TOKEN."
        )

    repository = _text(env, "GITHUB_REPOSITORY")
    if not repository:
        checks["github_repository"] = "missing"
        errors.append("GITHUB_REPOSITORY is not set (expected 'owner/repo').")
    elif not _REPOSITORY_RE.match(repository):
        checks["github_repository"] = "invalid"
        errors.append("GITHUB_REPOSITORY must use the 'owner/repo' format.")
    else:
        checks["github_repository"] = "ok"

    backend = _text(env, "JOB_HISTORY_BACKEND").lower() or "auto"
    if backend not in {"github", "auto"}:
        checks["job_history_backend"] = "invalid"
        errors.append(
            "JOB_HISTORY_BACKEND must be 'github' (recommended) or 'auto' so "
            "Actions job history is durable."
        )
    else:
        checks["job_history_backend"] = backend

    for key, minimum, maximum in (
        ("GMAIL_MAX_RETRIES", 1, 6),
        ("GOOGLE_DRIVE_MAX_RETRIES", 1, 6),
        ("JOB_HISTORY_RETENTION_DAYS", 0, 3650),
    ):
        raw_value = _text(env, key)
        check_name = key.lower()
        if not raw_value:
            checks[check_name] = "default"
            continue
        try:
            parsed = int(raw_value)
        except ValueError:
            checks[check_name] = "invalid"
            errors.append(f"{key} must be an integer (value not shown).")
            continue
        if parsed < minimum or parsed > maximum:
            checks[check_name] = "invalid"
            errors.append(
                f"{key} must be between {minimum} and {maximum} (value not shown)."
            )
        else:
            checks[check_name] = str(parsed)

    return {
        "status": "ok" if not errors else "preflight_error",
        "checks": checks,
        "warnings": warnings,
        "errors": errors,
    }


def main(
    environ: Mapping[str, str] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    *,
    credential_loader: Callable[[str, Sequence[str]], Any] | None = None,
) -> int:
    """CLI entry point; exits non-zero with a value-free error report on failure."""
    report = run_preflight(environ, credential_loader=credential_loader)
    rendered = json.dumps(report, indent=2)
    if report["status"] == "ok":
        print(rendered, file=out or sys.stdout)
        return 0
    print(rendered, file=err or sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
