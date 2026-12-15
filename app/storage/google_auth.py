"""Google OAuth credential loading for Drive and Gmail (Phase 8).

Only a refresh-capable OAuth token is used in CI.  Client-secret JSON is kept for
the one-time local authorisation flow described in `docs/google-workspace-setup.md`.
No credential is ever logged or written to generated artifacts.
"""

from __future__ import annotations

import json
from typing import Any, Sequence

DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
DEFAULT_GOOGLE_SCOPES = (DRIVE_FILE_SCOPE, GMAIL_SEND_SCOPE)
_REQUIRED_AUTHORIZED_USER_FIELDS = ("client_id", "client_secret", "refresh_token")


class GoogleCredentialError(RuntimeError):
    """Raised when Google OAuth credentials are missing or unusable."""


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
        raise GoogleCredentialError("GOOGLE_OAUTH_TOKEN_JSON must be a JSON object.")

    missing_fields = [
        field
        for field in _REQUIRED_AUTHORIZED_USER_FIELDS
        if not str(info.get(field, "") or "").strip()
    ]
    if missing_fields:
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON is missing required authorised-user fields: "
            + ", ".join(missing_fields)
            + "."
        )

    token_scopes = info.get("scopes")
    if not isinstance(token_scopes, list):
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON must include a 'scopes' list; re-authorise locally."
        )
    granted = {str(scope).strip() for scope in token_scopes}
    missing_scopes = [scope for scope in requested_scopes if scope not in granted]
    if missing_scopes:
        raise GoogleCredentialError(
            "Google OAuth token is missing required OAuth scope(s): "
            + ", ".join(missing_scopes)
            + "."
        )
    return info


def load_google_credentials(
    settings: Any,
    scopes: Sequence[str] = DEFAULT_GOOGLE_SCOPES,
) -> Any:
    """Build refreshable Google credentials from `GOOGLE_OAUTH_TOKEN_JSON`.

    Raises :class:`GoogleCredentialError` with a safe message when the optional
    Google client libraries or the token are unavailable.  Exception messages never
    include token values or raw provider payloads.
    """
    raw = _secret_text(getattr(settings, "google_oauth_token_json", None))
    if not raw:
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON is not configured; Drive/Gmail delivery is skipped."
        )

    try:
        info = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON must contain valid authorised-user token JSON."
        ) from None
    validated = _validate_authorized_user_info(info, list(scopes))

    try:
        from google.auth.transport.requests import Request  # type: ignore[import-not-found]
        from google.oauth2.credentials import Credentials  # type: ignore[import-not-found]
    except ImportError:
        raise GoogleCredentialError(
            "Google API libraries are not installed. Run "
            "`python -m pip install -r requirements.txt`."
        ) from None

    try:
        credentials = Credentials.from_authorized_user_info(validated, list(scopes))
    except Exception:
        raise GoogleCredentialError(
            "Google OAuth token JSON is malformed or has an unsupported field format; "
            "re-authorise locally."
        ) from None

    if getattr(credentials, "expired", False):
        refresh_token = getattr(credentials, "refresh_token", "")
        if not refresh_token:
            raise GoogleCredentialError(
                "Google OAuth token is expired and has no refresh token; re-authorise locally."
            )
        try:
            credentials.refresh(Request())
        except Exception as exc:
            # Include only a provider-safe classification, never raw token values.
            reason = type(exc).__name__
            if reason in {"RefreshError", "TransportError", "ConnectionError", "TimeoutError"}:
                detail = "the token may be expired or revoked, or the network is unavailable"
            else:
                detail = "the token could not be refreshed"
            raise GoogleCredentialError(
                f"Google OAuth token refresh failed because {detail}; "
                "re-authorise locally and verify connectivity."
            ) from None
    return credentials


def build_google_service(service_name: str, version: str, credentials: Any) -> Any:
    """Build a Google API client lazily so mock mode never imports network clients."""
    try:
        from googleapiclient.discovery import build  # type: ignore[import-not-found]
    except ImportError as exc:
        raise GoogleCredentialError(
            "google-api-python-client is not installed. Run "
            "`python -m pip install -r requirements.txt`."
        ) from exc
    return build(service_name, version, credentials=credentials, cache_discovery=False)
