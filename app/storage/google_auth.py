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


class GoogleCredentialError(RuntimeError):
    """Raised when Google OAuth credentials are missing or unusable."""


def _secret_text(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "get_secret_value"):
        return str(value.get_secret_value()).strip()
    return str(value).strip()


def load_google_credentials(
    settings: Any,
    scopes: Sequence[str] = DEFAULT_GOOGLE_SCOPES,
) -> Any:
    """Build refreshable Google credentials from `GOOGLE_OAUTH_TOKEN_JSON`.

    Raises :class:`GoogleCredentialError` with a safe message when the optional
    Google client libraries or the token are unavailable.
    """
    raw = _secret_text(getattr(settings, "google_oauth_token_json", None))
    if not raw:
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON is not configured; Drive/Gmail delivery is skipped."
        )

    try:
        info = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GoogleCredentialError(
            "GOOGLE_OAUTH_TOKEN_JSON must contain the authorised-user token JSON."
        ) from exc
    if not isinstance(info, dict):
        raise GoogleCredentialError("GOOGLE_OAUTH_TOKEN_JSON must be a JSON object.")

    try:
        from google.auth.transport.requests import Request  # type: ignore[import-not-found]
        from google.oauth2.credentials import Credentials  # type: ignore[import-not-found]
    except ImportError as exc:
        raise GoogleCredentialError(
            "Google API libraries are not installed. Run "
            "`python -m pip install -r requirements.txt`."
        ) from exc

    credentials = Credentials.from_authorized_user_info(info, list(scopes))
    if getattr(credentials, "expired", False):
        refresh_token = getattr(credentials, "refresh_token", "")
        if not refresh_token:
            raise GoogleCredentialError(
                "Google OAuth token is expired and has no refresh token; re-authorise locally."
            )
        credentials.refresh(Request())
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
