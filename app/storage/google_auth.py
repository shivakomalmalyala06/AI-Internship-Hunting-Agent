"""Google OAuth credential loading for Drive and Gmail (Phase 8).

Only a refresh-capable OAuth token is used in CI.  Client-secret JSON is kept for
the one-time local authorisation flow described in `docs/google-workspace-setup.md`.
No credential is ever logged or written to generated artifacts.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
DEFAULT_GOOGLE_SCOPES = (DRIVE_FILE_SCOPE, GMAIL_SEND_SCOPE)
_REQUIRED_AUTHORIZED_USER_FIELDS = ("client_id", "client_secret", "refresh_token")


class GoogleCredentialError(RuntimeError):
    """Raised when Google OAuth credentials are missing or unusable."""

    def __init__(self, message: str, *, reason: str = "credential_error") -> None:
        super().__init__(message)
        self.reason = reason


def _secret_text(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "get_secret_value"):
        return str(value.get_secret_value()).strip()
    return str(value).strip()


def _validate_authorized_user_info(
    info: Any,
    requested_scopes: Sequence[str],
) -> dict[str, Any]:
    if not isinstance(info, dict):
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON must be a JSON object.",
            reason="malformed_json",
        )

    missing_fields = [
        field
        for field in _REQUIRED_AUTHORIZED_USER_FIELDS
        if not str(info.get(field, "") or "").strip()
    ]
    if missing_fields:
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON is missing required authorised-user fields: "
            + ", ".join(missing_fields)
            + ".",
            reason="missing_fields",
        )

    token_scopes = info.get("scopes")
    if not isinstance(token_scopes, list):
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON must include a 'scopes' list; re-authorise locally.",
            reason="missing_scopes",
        )
    granted = {str(scope).strip() for scope in token_scopes}
    missing_scopes = [scope for scope in requested_scopes if scope not in granted]
    if missing_scopes:
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON is missing required OAuth scopes: "
            + ", ".join(missing_scopes)
            + ".",
            reason="missing_scope",
        )
    return info


def validate_authorized_user_token_json(
    raw_token: Any,
    scopes: Sequence[str] = DEFAULT_GOOGLE_SCOPES,
) -> dict[str, Any]:
    """Validate token JSON structure, fields, and scopes without network access.

    The returned mapping is the parsed authorised-user token.  Error messages are
    fixed, safe descriptions and never contain token values.
    """
    raw = _secret_text(raw_token)
    if not raw:
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON is not configured; Drive/Gmail delivery is skipped.",
            reason="missing",
        )

    try:
        info = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON is not valid JSON (value not shown).",
            reason="malformed_json",
        ) from None
    return _validate_authorized_user_info(info, list(scopes))


def _credentials_need_refresh(credentials: Any) -> bool:
    """Return True only when the access token is missing or actually expired.

    Google-auth's ``expired`` property refreshes several minutes before the
    recorded expiry.  For this retry-safe delivery path we avoid an unnecessary
    refresh while the access token is still valid and refresh once it is missing
    or its expiry has passed.
    """
    if hasattr(credentials, "token"):
        token = getattr(credentials, "token", None)
        if token is None or not str(token).strip():
            return True

    expiry = getattr(credentials, "expiry", None)
    if expiry is not None:
        now = datetime.now(timezone.utc)
        if getattr(expiry, "tzinfo", None) is None:
            return bool(expiry <= now.replace(tzinfo=None))
        return bool(expiry <= now)

    if hasattr(credentials, "expired"):
        try:
            return bool(getattr(credentials, "expired"))
        except Exception:
            return True
    return False


def _classify_refresh_error(exc: Exception) -> tuple[str, str]:
    """Classify refresh failures using fixed safe text, never raw provider payloads."""
    name = type(exc).__name__
    text = str(exc).lower()

    if "invalid_grant" in text:
        return (
            "refresh_token_expired_or_revoked",
            "the refresh token is expired, revoked, or invalid (invalid_grant)",
        )
    if "invalid_client" in text or "unauthorized_client" in text:
        return (
            "oauth_client_rejected",
            "the OAuth client credentials were rejected (invalid_client)",
        )
    if "invalid_request" in text:
        return (
            "malformed_refresh_request",
            "the OAuth refresh request was invalid (invalid_request)",
        )
    if name in {"ConnectionError", "TimeoutError", "TransportError"} or any(
        marker in text
        for marker in ("network", "timed out", "timeout", "connection")
    ):
        return (
            "network_unavailable",
            "the network is unavailable while refreshing the token",
        )
    if name == "RefreshError":
        return (
            "refresh_rejected",
            "the token may be expired or revoked, or the provider rejected the refresh",
        )
    return "refresh_failed", "the token could not be refreshed"


def load_google_credentials_from_raw(
    raw_token: Any,
    scopes: Sequence[str] = DEFAULT_GOOGLE_SCOPES,
    *,
    request_factory: Callable[[], Any] | None = None,
) -> Any:
    """Build refreshable credentials from raw token JSON (or a SecretStr)."""
    validated = validate_authorized_user_token_json(raw_token, scopes)

    try:
        from google.auth.transport.requests import Request  # type: ignore[import-not-found]
        from google.oauth2.credentials import Credentials  # type: ignore[import-not-found]
    except ImportError:
        raise GoogleCredentialError(
            "Google API libraries are not installed. Run "
            "`python -m pip install -r requirements.txt`.",
            reason="library_missing",
        ) from None

    try:
        credentials = Credentials.from_authorized_user_info(validated, list(scopes))
    except Exception:
        raise GoogleCredentialError(
            "Google OAuth token JSON is malformed or has an unsupported field format; "
            "re-authorise locally.",
            reason="malformed_credentials",
        ) from None

    if not _credentials_need_refresh(credentials):
        return credentials

    refresh_token = getattr(credentials, "refresh_token", "") or validated.get(
        "refresh_token", ""
    )
    if not str(refresh_token).strip():
        raise GoogleCredentialError(
            "Google OAuth token is expired and has no refresh token; re-authorise locally.",
            reason="expired_no_refresh_token",
        )

    try:
        request = request_factory() if request_factory is not None else Request()
        credentials.refresh(request)
    except Exception as exc:
        reason_code, detail = _classify_refresh_error(exc)
        raise GoogleCredentialError(
            f"Google OAuth token refresh failed: {detail}; "
            "re-authorise locally and verify connectivity.",
            reason=reason_code,
        ) from None
    return credentials


def load_google_credentials(
    settings: Any,
    scopes: Sequence[str] = DEFAULT_GOOGLE_SCOPES,
) -> Any:
    """Build refreshable Google credentials from `GOOGLE_OAUTH_TOKEN_JSON`.

    Raises :class:`GoogleCredentialError` with a safe message when the optional
    Google client libraries or the token are unavailable.  Exception messages never
    include token values or raw provider payloads.
    """
    raw = getattr(settings, "google_oauth_token_json", None)
    return load_google_credentials_from_raw(raw, scopes)


def build_google_service(service_name: str, version: str, credentials: Any) -> Any:
    """Build a Google API client lazily so mock mode never imports network clients."""
    try:
        from googleapiclient.discovery import build  # type: ignore[import-not-found]
    except ImportError as exc:
        raise GoogleCredentialError(
            "google-api-python-client is not installed. Run "
            "`python -m pip install -r requirements.txt`.",
            reason="library_missing",
        ) from exc
    return build(service_name, version, credentials=credentials, cache_discovery=False)
