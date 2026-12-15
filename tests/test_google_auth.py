"""Unit tests for Google OAuth credential loading and error hardening."""

from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from app.storage.google_auth import (
    DEFAULT_GOOGLE_SCOPES,
    DRIVE_FILE_SCOPE,
    GMAIL_SEND_SCOPE,
    GoogleCredentialError,
    load_google_credentials,
)

SENTINEL = "SENTINEL-SECRET-1234567890"


def _token_info(**overrides: Any) -> dict[str, Any]:
    info: dict[str, Any] = {
        "token": f"access-{SENTINEL}",
        "refresh_token": f"refresh-{SENTINEL}",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": f"client-id-{SENTINEL}",
        "client_secret": f"client-secret-{SENTINEL}",
        "scopes": [DRIVE_FILE_SCOPE, GMAIL_SEND_SCOPE],
        "type": "authorized_user",
    }
    info.update(overrides)
    return info


def _settings(token: Any) -> SimpleNamespace:
    return SimpleNamespace(google_oauth_token_json=token)


def _install_fake_google(
    monkeypatch: pytest.MonkeyPatch,
    *,
    expired: bool = False,
    refresh_error: Exception | None = None,
    construction_error: Exception | None = None,
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "refreshes": 0,
        "info": None,
        "scopes": None,
        "request_created": 0,
    }

    class FakeCredentials:
        def __init__(self) -> None:
            self.expired = expired
            self.refresh_token = "refresh-token"

        @classmethod
        def from_authorized_user_info(cls, info: Any, scopes: Any) -> "FakeCredentials":
            state["info"] = info
            state["scopes"] = scopes
            if construction_error is not None:
                raise construction_error
            return cls()

        def refresh(self, request: Any) -> None:
            state["refreshes"] += 1
            if refresh_error is not None:
                raise refresh_error

    class FakeRequest:
        def __init__(self) -> None:
            state["request_created"] += 1

    google_mod = types.ModuleType("google")
    auth_mod = types.ModuleType("google.auth")
    transport_mod = types.ModuleType("google.auth.transport")
    requests_mod = types.ModuleType("google.auth.transport.requests")
    requests_mod.Request = FakeRequest  # type: ignore[attr-defined]
    oauth2_mod = types.ModuleType("google.oauth2")
    credentials_mod = types.ModuleType("google.oauth2.credentials")
    credentials_mod.Credentials = FakeCredentials  # type: ignore[attr-defined]

    for name, module in {
        "google": google_mod,
        "google.auth": auth_mod,
        "google.auth.transport": transport_mod,
        "google.auth.transport.requests": requests_mod,
        "google.oauth2": oauth2_mod,
        "google.oauth2.credentials": credentials_mod,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    return state


def test_default_google_scopes_remain_least_privilege() -> None:
    assert DEFAULT_GOOGLE_SCOPES == (DRIVE_FILE_SCOPE, GMAIL_SEND_SCOPE)


def test_missing_token_raises_safe_error() -> None:
    with pytest.raises(GoogleCredentialError, match="not configured"):
        load_google_credentials(_settings(None))


def test_malformed_json_does_not_leak_token_contents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_google(monkeypatch)
    with pytest.raises(GoogleCredentialError) as excinfo:
        load_google_credentials(_settings(f"not-json-{SENTINEL}"))
    assert SENTINEL not in str(excinfo.value)


@pytest.mark.parametrize("bad_payload", [[], "text", 42])
def test_non_object_token_json_is_rejected(
    bad_payload: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_google(monkeypatch)
    with pytest.raises(GoogleCredentialError, match="JSON object"):
        load_google_credentials(_settings(json.dumps(bad_payload)))


@pytest.mark.parametrize("missing", ["client_id", "client_secret", "refresh_token"])
def test_missing_required_fields_are_reported_safely(
    missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_google(monkeypatch)
    info = _token_info()
    info[missing] = ""
    with pytest.raises(GoogleCredentialError) as excinfo:
        load_google_credentials(_settings(json.dumps(info)))
    message = str(excinfo.value)
    assert missing in message
    assert SENTINEL not in message


def test_missing_or_invalid_scopes_list_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_google(monkeypatch)
    info = _token_info()
    info.pop("scopes")
    with pytest.raises(GoogleCredentialError, match="scopes"):
        load_google_credentials(_settings(json.dumps(info)))

    info["scopes"] = "not-a-list"
    with pytest.raises(GoogleCredentialError, match="scopes"):
        load_google_credentials(_settings(json.dumps(info)))


def test_missing_required_oauth_scope_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_google(monkeypatch)
    info = _token_info(scopes=[DRIVE_FILE_SCOPE])
    with pytest.raises(GoogleCredentialError) as excinfo:
        load_google_credentials(
            _settings(json.dumps(info)), scopes=[DRIVE_FILE_SCOPE, GMAIL_SEND_SCOPE]
        )
    assert "missing required OAuth scope" in str(excinfo.value)
    assert GMAIL_SEND_SCOPE in str(excinfo.value)


def test_valid_token_loads_without_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_fake_google(monkeypatch, expired=False)
    credentials = load_google_credentials(
        _settings(SecretStr(json.dumps(_token_info()))),
        scopes=[DRIVE_FILE_SCOPE],
    )
    assert credentials is not None
    assert state["refreshes"] == 0
    assert state["scopes"] == [DRIVE_FILE_SCOPE]


def test_expired_token_refreshes_successfully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_fake_google(monkeypatch, expired=True)
    credentials = load_google_credentials(_settings(json.dumps(_token_info())))
    assert credentials is not None
    assert state["refreshes"] == 1
    assert state["request_created"] == 1


@pytest.mark.parametrize(
    "refresh_error",
    [
        RuntimeError(f"RefreshError: {SENTINEL}"),
        ConnectionError(f"network down {SENTINEL}"),
        TimeoutError(f"timed out {SENTINEL}"),
        ValueError(f"invalid_grant {SENTINEL}"),
    ],
)
def test_refresh_failures_raise_safe_error_without_leaking_secrets(
    refresh_error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_fake_google(monkeypatch, expired=True, refresh_error=refresh_error)
    with pytest.raises(GoogleCredentialError) as excinfo:
        load_google_credentials(_settings(json.dumps(_token_info())))
    message = str(excinfo.value)
    assert state["refreshes"] == 1
    assert "refresh failed" in message
    assert SENTINEL not in message
    assert "RefreshError" not in message


def test_credential_construction_failure_does_not_leak_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_google(
        monkeypatch,
        construction_error=ValueError(f"bad token {SENTINEL}"),
    )
    with pytest.raises(GoogleCredentialError) as excinfo:
        load_google_credentials(_settings(json.dumps(_token_info())))
    message = str(excinfo.value)
    assert SENTINEL not in message
    assert "malformed" in message


def test_missing_google_library_import_error_is_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Setting a module entry to None makes Python's import machinery raise ImportError.
    for name in (
        "google.auth.transport.requests",
        "google.oauth2.credentials",
    ):
        monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(GoogleCredentialError) as excinfo:
        load_google_credentials(_settings(json.dumps(_token_info())))
    assert "not installed" in str(excinfo.value)
    assert SENTINEL not in str(excinfo.value)
