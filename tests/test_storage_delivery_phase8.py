"""Phase 8 tests: durable job history, duplicate suppression, and Drive/Gmail delivery."""

from __future__ import annotations

import base64
import email
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from app.agent.runner import run_agent
from app.config.settings import load_settings
from app.database.history import (
    GitHubContentsHistoryBackend,
    HistoryConflictError,
    JobHistoryRepository,
    JobHistoryService,
    LocalJsonHistoryBackend,
    build_history_repository,
    find_history_record,
    merge_histories,
    partition_previously_reported,
    upsert_discovered_jobs,
    upsert_verifications,
)
from app.database.models import (
    DeliveryChannelResult,
    DeliveryStatus,
    Job,
    JobHistory,
    JobHistoryRecord,
    JobProcessingStatus,
    JobVerification,
    VerificationStatus,
)
from app.discovery.mock_firecrawl import MockFirecrawlClient
from app.intelligence.mock_gemini import MockGeminiClient
from app.main import main
from app.notifications.gmail_client import (
    GmailClient,
    GmailError,
    MockEmailClient,
    build_email_client,
    build_mime_message,
)
from app.storage.delivery import _finalize_channel
from app.storage.drive_client import DriveError, MockDriveClient
from app.storage.google_auth import (
    DRIVE_FILE_SCOPE,
    GMAIL_SEND_SCOPE,
    GoogleCredentialError,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_JOBS = PROJECT_ROOT / "data" / "sample_jobs" / "sample_jobs.json"
NOW = datetime(2026, 12, 14, 7, 30, tzinfo=timezone.utc)


def _settings(tmp_path: Path, **overrides: str):
    environ = {
        "MOCK_MODE": "true",
        "GENERATED_OUTPUT_DIR": str(tmp_path / "generated"),
        "JOB_HISTORY_BACKEND": "local",
        "JOB_HISTORY_PATH": str(tmp_path / "history.json"),
        "GMAIL_RECIPIENT_EMAIL": "owner@example.com",
    }
    environ.update(overrides)
    return load_settings(env_file=tmp_path / "missing.env", environ=environ)


def _job(fingerprint: str = "fp1", **overrides: object) -> Job:
    values: dict[str, object] = {
        "job_id": f"job_{fingerprint}",
        "fingerprint": fingerprint,
        "company": f"Company {fingerprint}",
        "title": "Java Backend Intern",
        "location": "Hyderabad",
        "work_mode": "Hybrid",
        "description": "Java, Spring Boot",
        "source_url": f"https://jobs.example.com/{fingerprint}",
        "employer_url": f"https://careers.example.com/{fingerprint}",
        "apply_url": f"https://careers.example.com/{fingerprint}/apply",
        "canonical_url": f"https://jobs.example.com/{fingerprint}",
        "discovered_at": NOW,
    }
    values.update(overrides)
    return Job(**values)


def _record(fingerprint: str = "fp1", **overrides: object) -> JobHistoryRecord:
    values: dict[str, object] = {
        "fingerprint": fingerprint,
        "job_id": f"job_{fingerprint}",
        "company": f"Company {fingerprint}",
        "title": "Java Backend Intern",
        "location": "Hyderabad",
        "work_mode": "Hybrid",
        "canonical_url": f"https://jobs.example.com/{fingerprint}",
        "source_url": f"https://jobs.example.com/{fingerprint}",
        "employer_url": f"https://careers.example.com/{fingerprint}",
        "apply_url": f"https://careers.example.com/{fingerprint}/apply",
        "verification_status": VerificationStatus.VERIFIED_OPEN,
        "processing_status": JobProcessingStatus.REPORTED,
        "first_seen_at": NOW - timedelta(days=10),
        "last_seen_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return JobHistoryRecord(**values)


class FakeGitHubContentsAPI:
    """In-memory stand-in for the GitHub Contents API with SHA conflict checks."""

    def __init__(self) -> None:
        self.content: bytes | None = None
        self.sha = ""
        self.put_calls = 0
        self.forced_conflicts = 0

    def __call__(
        self,
        url: str,
        method: str,
        headers: dict[str, str],
        data: bytes | None,
    ) -> tuple[int, dict[str, str], bytes]:
        if method == "GET":
            if self.content is None:
                return 404, {}, b'{"message": "Not Found"}'
            payload = {
                "content": base64.b64encode(self.content).decode("ascii"),
                "sha": self.sha,
            }
            return 200, {}, json.dumps(payload).encode("utf-8")

        assert method == "PUT" and data is not None
        payload = json.loads(data.decode("utf-8"))
        if self.forced_conflicts:
            self.forced_conflicts -= 1
            return 409, {}, b'{"message": "sha does not match"}'
        if self.sha and payload.get("sha") != self.sha:
            return 409, {}, b'{"message": "sha does not match"}'
        self.content = base64.b64decode(payload["content"])
        self.sha = f"sha-{self.put_calls}-{len(self.content)}"
        self.put_calls += 1
        return 200, {}, json.dumps({"content": {"sha": self.sha}}).encode("utf-8")


def test_local_history_persists_verification_status_across_instances(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    job = _job("fp1")

    repo = JobHistoryRepository(LocalJsonHistoryBackend(path))
    repo.update(lambda history: upsert_discovered_jobs(history, [job], "run_1", now=NOW))
    repo.update(
        lambda history: upsert_verifications(
            history,
            [job],
            [
                JobVerification(
                    job_id=job.job_id,
                    status=VerificationStatus.VERIFIED_OPEN,
                    checked_at=NOW,
                    evidence="Official careers page lists the role as open.",
                    reason="Open on employer site.",
                )
            ],
            "run_1",
            now=NOW,
        )
    )

    reopened = JobHistoryRepository(LocalJsonHistoryBackend(path))
    history = reopened.load()
    record = find_history_record(history, job)

    assert record is not None
    assert record.processing_status == JobProcessingStatus.VERIFIED_OPEN
    assert record.verification_status == VerificationStatus.VERIFIED_OPEN
    assert record.last_verified_at == NOW
    assert record.discovered_run_ids == ["run_1"]
    assert path.is_file()

    raw = path.read_text(encoding="utf-8")
    assert "Shiva" not in raw
    assert "owner@example.com" not in raw


def test_github_history_retries_after_conflict_and_keeps_concurrent_records() -> None:
    api = FakeGitHubContentsAPI()
    backend = GitHubContentsHistoryBackend(
        token="test-token",
        repository="owner/private-repo",
        request_fn=api,
    )
    repo = JobHistoryRepository(backend, sleep_fn=lambda _seconds: None)

    repo.update(
        lambda history: history.model_copy(update={"records": [_record("fp1")]})
    )
    stale_snapshot = backend.load()

    # Another workflow run commits a new record using the same revision.
    concurrent = stale_snapshot.history.model_copy(
        update={"records": [*stale_snapshot.history.records, _record("fp2")]}
    )
    backend.save(concurrent, stale_snapshot.revision)

    # A stale write must be rejected rather than silently overwriting.
    with pytest.raises(HistoryConflictError):
        backend.save(
            stale_snapshot.history.model_copy(
                update={"records": [*stale_snapshot.history.records, _record("fp3")]}
            ),
            stale_snapshot.revision,
        )

    merged = repo.update(
        lambda history: history.model_copy(
            update={"records": [*history.records, _record("fp4")]}
        )
    )

    assert {record.fingerprint for record in merged.records} == {"fp1", "fp2", "fp4"}
    assert api.put_calls >= 3
    assert api.sha


def test_merge_histories_unions_links_and_run_ids() -> None:
    left = JobHistory(
        records=[
            _record(
                "fp1",
                report_links=["https://drive.example/a"],
                report_run_ids=["run_1"],
                report_count=1,
                last_reported_at=NOW,
            )
        ],
        updated_at=NOW,
    )
    right = JobHistory(
        records=[
            _record(
                "fp1",
                report_links=["https://drive.example/b"],
                report_run_ids=["run_2"],
                report_count=2,
                last_reported_at=NOW + timedelta(days=1),
            )
        ],
        updated_at=NOW + timedelta(days=1),
    )

    merged = merge_histories(left, right)
    record = merged.records[0]

    assert set(record.report_links) == {
        "https://drive.example/a",
        "https://drive.example/b",
    }
    assert set(record.report_run_ids) == {"run_1", "run_2"}
    assert record.report_count == 2
    assert record.last_reported_at == NOW + timedelta(days=1)


def test_duplicate_suppression_only_skips_recent_successful_deliveries() -> None:
    jobs = [_job(fp) for fp in ("recent", "failed", "expired", "closed")]
    history = JobHistory(
        records=[
            _record("recent", last_reported_at=NOW - timedelta(days=3)),
            _record(
                "failed",
                processing_status=JobProcessingStatus.GENERATED,
                last_reported_at=None,
            ),
            _record("expired", last_reported_at=NOW - timedelta(days=45)),
            _record(
                "closed",
                verification_status=VerificationStatus.CLOSED,
                processing_status=JobProcessingStatus.CLOSED,
                last_reported_at=NOW - timedelta(days=3),
            ),
        ],
        updated_at=NOW,
    )

    fresh, skipped = partition_previously_reported(
        jobs, history, now=NOW, dedupe_days=30
    )

    assert [job.fingerprint for job in skipped] == ["recent"]
    assert {job.fingerprint for job in fresh} == {"failed", "expired", "closed"}


def test_reverification_keeps_reported_status_for_duplicate_suppression() -> None:
    job = _job("fp1")
    history = JobHistory(
        records=[_record("fp1", last_reported_at=NOW - timedelta(days=2))],
        updated_at=NOW,
    )

    updated = upsert_verifications(
        history,
        [job],
        [
            JobVerification(
                job_id=job.job_id,
                status=VerificationStatus.VERIFIED_OPEN,
                checked_at=NOW,
                evidence="Still open.",
                reason="Open.",
            )
        ],
        "run_2",
        now=NOW,
    )

    record = find_history_record(updated, job)
    assert record is not None
    assert record.processing_status == JobProcessingStatus.REPORTED
    assert record.verification_status == VerificationStatus.VERIFIED_OPEN


def test_auto_backend_avoids_persistent_state_in_mock_mode(tmp_path: Path) -> None:
    mock_settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={"MOCK_MODE": "true"},
        validate_secrets=False,
    )
    assert build_history_repository(mock_settings).enabled is False

    live_github = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "MOCK_MODE": "false",
            "GITHUB_TOKEN": "ghp_test",
            "GITHUB_REPOSITORY": "owner/private-repo",
        },
        validate_secrets=False,
    )
    assert build_history_repository(live_github).describe().startswith("github:")

    live_local = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "MOCK_MODE": "false",
            "JOB_HISTORY_PATH": str(tmp_path / "local.json"),
        },
        validate_secrets=False,
    )
    assert build_history_repository(live_local).describe().startswith("local_json:")


def test_cli_show_job_history_prints_pii_free_summary(
    tmp_path: Path, capsys
) -> None:
    path = tmp_path / "history.json"
    repo = JobHistoryRepository(LocalJsonHistoryBackend(path))
    repo.update(
        lambda history: upsert_discovered_jobs(history, [_job("fp1")], "run_1", now=NOW)
    )

    exit_code = main(
        [
            "--show-job-history",
            "--job-history-file",
            str(path),
            "--env-file",
            "nonexistent.env",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["enabled"] is True
    assert payload["backend"].startswith("local_json:")
    assert payload["history"]["record_count"] == 1
    assert "Company fp1" not in json.dumps(payload)


def test_gmail_mime_message_attaches_binary_pdf_without_corruption(tmp_path: Path) -> None:
    pdf_bytes = b"%PDF-1.4\n\x00\xff\xfe binary payload\n%%EOF\n"
    pdf_path = tmp_path / "report.pdf"
    pdf_path.write_bytes(pdf_bytes)

    message = build_mime_message(
        recipient="owner@example.com",
        subject="Internship report",
        html_body="<p>Hello</p>",
        text_body="Hello",
        attachments=[pdf_path],
        sender_email="sender@example.com",
    )
    parsed = email.message_from_bytes(message.as_bytes())
    attachments = [part for part in parsed.walk() if part.get_filename()]

    assert parsed["From"] == "sender@example.com"
    assert parsed["To"] == "owner@example.com"
    assert parsed["Subject"] == "Internship report"
    assert len(attachments) == 1
    assert attachments[0].get_filename() == "report.pdf"
    assert attachments[0].get_payload(decode=True) == pdf_bytes


class _FakeExecutable:
    def __init__(self, payload: dict[str, str]) -> None:
        self._payload = payload

    def execute(self) -> dict[str, str]:
        return self._payload


class _FakeGmailService:
    def __init__(
        self,
        failures: list[Any],
        email_address: str = "owner@example.com",
        send_as_entries: list[dict[str, object]] | None = None,
    ) -> None:
        self.failures = list(failures)
        self.attempts = 0
        self.profile_calls = 0
        self.send_as_calls = 0
        self.email_address = email_address
        self.send_as_entries = list(send_as_entries or [])
        self.last_body: dict[str, object] = {}

    def users(self) -> "_FakeGmailService":
        return self

    def messages(self) -> "_FakeGmailService":
        return self

    def settings(self) -> "_FakeGmailService":
        return self

    def sendAs(self) -> "_FakeGmailService":
        return self

    def list(self, **_kwargs: object) -> _FakeExecutable:
        self.send_as_calls += 1
        return _FakeExecutable({"sendAs": self.send_as_entries})

    def getProfile(self, **_kwargs: object) -> _FakeExecutable:
        self.profile_calls += 1
        return _FakeExecutable({"emailAddress": self.email_address})

    def send(self, **kwargs: object) -> _FakeExecutable:
        self.attempts += 1
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, BaseException):
                raise failure
            raise RuntimeError(str(failure))
        raw_body = kwargs.get("body")
        if isinstance(raw_body, dict):
            self.last_body = dict(raw_body)
        return _FakeExecutable({"id": "message-1"})


class _GmailHttpError(RuntimeError):
    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def test_gmail_client_retries_transient_errors_only() -> None:
    retrying = _FakeGmailService(["429 rate limit exceeded"])
    client = GmailClient(
        service=retrying,
        sender_email="owner@example.com",
        max_retries=2,
        sleep_fn=lambda _s: None,
    )
    result = client.send_html(
        recipient="owner@example.com", subject="Report", html_body="<p>Hello</p>"
    )

    assert result.status == DeliveryStatus.SUCCESS
    assert result.message_id == "message-1"
    assert retrying.attempts == 2
    assert retrying.profile_calls == 0
    assert retrying.send_as_calls == 0

    permanent = _FakeGmailService(["400 invalid argument", "should not be used"])
    failing_client = GmailClient(
        service=permanent,
        sender_email="owner@example.com",
        max_retries=3,
        sleep_fn=lambda _s: None,
    )
    failed = failing_client.send_html(
        recipient="owner@example.com", subject="Report", html_body="<p>Hello</p>"
    )

    assert failed.status == DeliveryStatus.FAILED
    assert permanent.attempts == 1
    assert "400 invalid argument" in failed.error


def _decode_sent_message(service: _FakeGmailService) -> email.message.Message:
    raw = str(service.last_body.get("raw", ""))
    assert raw
    return email.message_from_bytes(base64.urlsafe_b64decode(raw))


def test_gmail_client_configured_sender_does_not_call_profile_or_sendas() -> None:
    service = _FakeGmailService([])
    client = GmailClient(
        service=service,
        sender_email="owner@example.com",
        max_retries=1,
        sleep_fn=lambda _s: None,
    )
    result = client.send_html(
        recipient="recipient@example.com",
        subject="Report",
        html_body="<p>Hello</p>",
        text_body="Hello",
    )

    assert result.status == DeliveryStatus.SUCCESS
    assert service.attempts == 1
    assert service.profile_calls == 0
    assert service.send_as_calls == 0
    assert set(service.last_body) == {"raw"}
    parsed = _decode_sent_message(service)
    assert parsed["From"] == "owner@example.com"
    assert parsed["To"] == "recipient@example.com"


def test_gmail_client_accepts_configured_alias_sender_without_api_lookup() -> None:
    service = _FakeGmailService([])
    client = GmailClient(
        service=service,
        sender_email="alerts@example.com",
        max_retries=1,
    )
    result = client.send_html(
        recipient="recipient@example.com", subject="Report", html_body="<p>Hello</p>"
    )

    assert result.status == DeliveryStatus.SUCCESS
    assert service.attempts == 1
    assert service.profile_calls == 0
    assert service.send_as_calls == 0
    assert _decode_sent_message(service)["From"] == "alerts@example.com"


def test_gmail_client_rejected_sender_is_sanitized_and_not_retried() -> None:
    sleeps: list[float] = []
    service = _FakeGmailService(
        [
            _GmailHttpError(
                "403 The from address alias@example.com does not match a "
                "verified SendAs alias",
                403,
            ),
            "should not be used",
        ]
    )
    client = GmailClient(
        service=service,
        sender_email="alias@example.com",
        max_retries=3,
        sleep_fn=sleeps.append,
    )
    result = client.send_html(
        recipient="recipient@example.com", subject="Report", html_body="<p>Hello</p>"
    )

    assert result.status == DeliveryStatus.FAILED
    assert service.attempts == 1
    assert sleeps == []
    assert service.profile_calls == 0
    assert service.send_as_calls == 0
    assert "GMAIL_SENDER_EMAIL" in result.error
    assert "authenticated Gmail account or a verified" in result.error
    assert "alias@example.com" not in result.error


def test_gmail_client_missing_sender_returns_safe_error_without_api_calls() -> None:
    service = _FakeGmailService([])
    client = GmailClient(service=service, max_retries=2, sleep_fn=lambda _s: None)
    result = client.send_html(
        recipient="recipient@example.com", subject="Report", html_body="<p>Hello</p>"
    )

    assert result.status == DeliveryStatus.FAILED
    assert service.attempts == 0
    assert service.profile_calls == 0
    assert service.send_as_calls == 0
    assert "GMAIL_SENDER_EMAIL" in result.error
    assert "gmail.send-only" in result.error
    assert "recipient@example.com" not in result.error


def test_gmail_client_invalid_sender_raises_safe_error() -> None:
    with pytest.raises(GmailError, match="valid address"):
        GmailClient(
            service=_FakeGmailService([]),
            sender_email="not-an-email",
        )


def test_gmail_client_permanent_error_redacts_pii_and_tokens() -> None:
    token = "ya29.SENTINELTOKEN1234567890"
    service = _FakeGmailService(
        [
            _GmailHttpError(
                "400 invalid argument for sender owner@example.com recipient "
                f"recipient@example.com token {token}",
                400,
            )
        ]
    )
    client = GmailClient(
        service=service,
        sender_email="owner@example.com",
        max_retries=3,
        sleep_fn=lambda _s: None,
    )
    result = client.send_html(
        recipient="recipient@example.com", subject="Report", html_body="<p>Hello</p>"
    )

    assert result.status == DeliveryStatus.FAILED
    assert service.attempts == 1
    assert "400 invalid argument" in result.error
    assert "owner@example.com" not in result.error
    assert "recipient@example.com" not in result.error
    assert token not in result.error
    assert "[REDACTED]" in result.error


def test_build_mime_message_rejects_missing_or_invalid_addresses() -> None:
    with pytest.raises(GmailError, match="sender"):
        build_mime_message(
            recipient="recipient@example.com",
            subject="Report",
            html_body="<p>Hello</p>",
            sender_email="",
        )
    with pytest.raises(GmailError, match="sender"):
        build_mime_message(
            recipient="recipient@example.com",
            subject="Report",
            html_body="<p>Hello</p>",
            sender_email="invalid",
        )
    with pytest.raises(GmailError, match="recipient"):
        build_mime_message(
            recipient="invalid",
            subject="Report",
            html_body="<p>Hello</p>",
            sender_email="owner@example.com",
        )


def test_build_email_client_passes_configured_sender_to_gmail_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    sentinel = object()
    calls: list[tuple[object, list[str]]] = []

    def _fake_loader(settings, scopes):
        calls.append((settings, list(scopes)))
        return sentinel

    monkeypatch.setattr(
        "app.notifications.gmail_client.load_google_credentials", _fake_loader
    )
    settings = SimpleNamespace(
        delivery_enabled=True,
        mock_mode=False,
        gmail_recipient_email="recipient@example.com",
        gmail_sender_email="alerts@example.com",
        gmail_max_retries=4,
        google_oauth_token_json=None,
    )
    client = build_email_client(settings)
    assert isinstance(client, GmailClient)
    assert client.sender_email == "alerts@example.com"
    assert client.max_retries == 4
    assert len(calls) == 1
    assert calls[0][1] == ["https://www.googleapis.com/auth/gmail.send"]


def test_build_email_client_missing_sender_fails_safely_at_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    calls: list[list[str]] = []

    def _fake_loader(settings, scopes):
        calls.append(list(scopes))
        return object()

    monkeypatch.setattr(
        "app.notifications.gmail_client.load_google_credentials", _fake_loader
    )
    settings = SimpleNamespace(
        delivery_enabled=True,
        mock_mode=False,
        gmail_recipient_email="recipient@example.com",
        gmail_sender_email="",
        gmail_max_retries=3,
        google_oauth_token_json=None,
    )
    client = build_email_client(settings)
    assert isinstance(client, GmailClient)
    assert client.sender_email == ""
    assert calls == [["https://www.googleapis.com/auth/gmail.send"]]

    result = client.send_html(
        recipient="recipient@example.com", subject="Report", html_body="<p>Hello</p>"
    )
    assert result.status == DeliveryStatus.FAILED
    assert "GMAIL_SENDER_EMAIL" in result.error


def test_build_drive_client_propagates_safe_credential_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    import app.storage.drive_client as drive_module

    sentinel = "TOKEN-SENTINEL-1234567890"
    error_text = (
        "Google OAuth token refresh failed: the refresh token is expired, "
        "revoked, or invalid (invalid_grant); re-authorise locally and verify "
        "connectivity."
    )

    def _failing_loader(_settings: Any, _scopes: Any) -> Any:
        raise GoogleCredentialError(
            error_text,
            reason="refresh_token_expired_or_revoked",
        )

    monkeypatch.setattr(drive_module, "load_google_credentials", _failing_loader)
    settings = SimpleNamespace(
        delivery_enabled=True,
        mock_mode=False,
        google_oauth_token_json=sentinel,
    )
    with pytest.raises(GoogleCredentialError) as excinfo:
        drive_module.build_drive_client(settings)
    assert excinfo.value.reason == "refresh_token_expired_or_revoked"
    assert error_text in str(excinfo.value)
    assert sentinel not in str(excinfo.value)


def test_build_email_client_propagates_configuration_errors_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    import app.notifications.gmail_client as gmail_module

    sentinel = "TOKEN-SENTINEL-1234567890"

    def _failing_loader(_settings: Any, _scopes: Any) -> Any:
        raise GoogleCredentialError(
            "Google OAuth token refresh failed: the refresh token is expired, "
            "revoked, or invalid (invalid_grant); re-authorise locally and verify "
            "connectivity.",
            reason="refresh_token_expired_or_revoked",
        )

    monkeypatch.setattr(gmail_module, "load_google_credentials", _failing_loader)
    base = {
        "delivery_enabled": True,
        "mock_mode": False,
        "gmail_recipient_email": "recipient@example.com",
        "gmail_sender_email": "owner@example.com",
        "gmail_max_retries": 3,
        "google_oauth_token_json": sentinel,
    }
    with pytest.raises(GoogleCredentialError) as excinfo:
        build_email_client(SimpleNamespace(**base))
    assert excinfo.value.reason == "refresh_token_expired_or_revoked"
    assert sentinel not in str(excinfo.value)

    missing_recipient = dict(base, gmail_recipient_email="")
    with pytest.raises(GmailError, match="GMAIL_RECIPIENT_EMAIL is not configured"):
        build_email_client(SimpleNamespace(**missing_recipient))

    invalid_recipient = dict(base, gmail_recipient_email="not-an-email")
    with pytest.raises(GmailError, match="GMAIL_RECIPIENT_EMAIL is not a valid"):
        build_email_client(SimpleNamespace(**invalid_recipient))

    invalid_sender = dict(base, gmail_sender_email="not-an-email")
    with pytest.raises(GmailError, match="valid address"):
        build_email_client(SimpleNamespace(**invalid_sender))


def _live_settings(tmp_path: Path, **overrides: str):
    environ = {
        "MOCK_MODE": "false",
        "GEMINI_API_KEY": "gemini-test-key-1234567890",
        "FIRECRAWL_API_KEY": "fc-test-key-1234567890",
        "GENERATED_OUTPUT_DIR": str(tmp_path / "generated"),
        "JOB_HISTORY_BACKEND": "local",
        "JOB_HISTORY_PATH": str(tmp_path / "history.json"),
        "GOOGLE_OAUTH_TOKEN_JSON": "placeholder-token-json",
        "GMAIL_RECIPIENT_EMAIL": "owner@example.com",
        "GMAIL_SENDER_EMAIL": "owner@example.com",
    }
    environ.update(overrides)
    return load_settings(env_file=tmp_path / "missing.env", environ=environ)


def test_runner_surfaces_exact_google_credential_error_and_fails_delivery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.agent.runner as runner_module

    error_text = (
        "Google OAuth token refresh failed: the refresh token is expired, "
        "revoked, or invalid (invalid_grant); re-authorise locally and verify "
        "connectivity."
    )
    scopes_seen: list[tuple[str, ...]] = []

    def _failing_loader(_settings: Any, scopes: Any) -> Any:
        scopes_seen.append(tuple(scopes))
        raise GoogleCredentialError(
            error_text,
            reason="refresh_token_expired_or_revoked",
        )

    monkeypatch.setattr(runner_module, "load_google_credentials", _failing_loader)
    settings = _live_settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    record = run_agent(
        settings,
        discovery_client=MockFirecrawlClient(sample_jobs_path=SAMPLE_JOBS),
        llm_client=MockGeminiClient(),
        history_repository=repo,
    )

    assert scopes_seen == [(DRIVE_FILE_SCOPE, GMAIL_SEND_SCOPE)]
    assert record.delivery_status == "failed"
    assert record.counts["delivery_failures"] == 2
    config_errors = [
        error for error in record.errors if error["category"] == "delivery_config_error"
    ]
    assert len(config_errors) == 2
    assert all(error_text in error["message"] for error in config_errors)
    assert all("no usable OAuth token was configured" not in error["message"] for error in record.errors)
    assert all(
        "GMAIL_RECIPIENT_EMAIL was configured" not in error["message"]
        for error in record.errors
    )
    history = JobHistoryService(repo).load()
    assert JobProcessingStatus.REPORTED not in {
        item.processing_status for item in history.records
    }
    assert any(
        item.processing_status == JobProcessingStatus.GENERATED
        for item in history.records
    )


def test_runner_marks_partial_when_gmail_config_invalid_and_drive_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.agent.runner as runner_module

    scopes_seen: list[tuple[str, ...]] = []

    def _fake_loader(_settings: Any, scopes: Any) -> Any:
        scopes_seen.append(tuple(scopes))
        return object()

    monkeypatch.setattr(runner_module, "load_google_credentials", _fake_loader)
    settings = _live_settings(tmp_path, GMAIL_RECIPIENT_EMAIL="")
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    drive = MockDriveClient()
    record = run_agent(
        settings,
        discovery_client=MockFirecrawlClient(sample_jobs_path=SAMPLE_JOBS),
        llm_client=MockGeminiClient(),
        history_repository=repo,
        drive_client=drive,
    )

    assert scopes_seen == [(GMAIL_SEND_SCOPE,)]
    assert record.delivery_status == "partial"
    assert record.counts["delivery_failures"] == 1
    assert len(drive.uploaded) > 0
    config_errors = [
        error for error in record.errors if error["category"] == "delivery_config_error"
    ]
    assert any(
        "GMAIL_RECIPIENT_EMAIL is not configured" in error["message"]
        for error in config_errors
    )
    assert all("no usable OAuth token" not in error["message"] for error in record.errors)
    history = JobHistoryService(repo).load()
    generated = [
        item
        for item in history.records
        if item.processing_status == JobProcessingStatus.GENERATED
    ]
    assert generated
    assert all(item.drive_delivered_at for item in generated)
    assert all(item.gmail_delivered_at is None for item in generated)


def test_runner_loads_google_credentials_once_and_shares_for_both_channels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.agent.runner as runner_module

    credentials = object()
    scopes_seen: list[tuple[str, ...]] = []
    builders: dict[str, Any] = {}

    def _fake_loader(_settings: Any, scopes: Any) -> Any:
        scopes_seen.append(tuple(scopes))
        return credentials

    def _fake_drive_builder(settings: Any, *, credentials: Any = None):
        builders["drive"] = credentials
        return MockDriveClient(root_folder=settings.google_drive_root_folder)

    def _fake_email_builder(settings: Any, *, credentials: Any = None):
        builders["email"] = credentials
        return MockEmailClient()

    monkeypatch.setattr(runner_module, "load_google_credentials", _fake_loader)
    monkeypatch.setattr(runner_module, "build_drive_client", _fake_drive_builder)
    monkeypatch.setattr(runner_module, "build_email_client", _fake_email_builder)
    settings = _live_settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    record = run_agent(
        settings,
        discovery_client=MockFirecrawlClient(sample_jobs_path=SAMPLE_JOBS),
        llm_client=MockGeminiClient(),
        history_repository=repo,
    )

    assert record.delivery_status == "success"
    assert scopes_seen == [(DRIVE_FILE_SCOPE, GMAIL_SEND_SCOPE)]
    assert builders == {"drive": credentials, "email": credentials}


def test_runner_unexpected_delivery_config_error_is_safely_classified(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.agent.runner as runner_module

    sentinel = "RAW-PROVIDER-SECRET-1234567890"

    def _exploding_loader(_settings: Any, _scopes: Any) -> Any:
        raise RuntimeError(f"unexpected provider payload {sentinel}")

    monkeypatch.setattr(runner_module, "load_google_credentials", _exploding_loader)
    settings = _live_settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    record = run_agent(
        settings,
        discovery_client=MockFirecrawlClient(sample_jobs_path=SAMPLE_JOBS),
        llm_client=MockGeminiClient(),
        history_repository=repo,
    )

    assert record.delivery_status == "failed"
    config_errors = [
        error for error in record.errors if error["category"] == "delivery_config_error"
    ]
    assert len(config_errors) == 2
    assert all(
        "could not be loaded safely" in error["message"] for error in config_errors
    )
    rendered = json.dumps(record.model_dump(mode="json"))
    assert sentinel not in rendered


def test_runner_retry_after_drive_config_error_and_gmail_success_skips_duplicate_email(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.agent.runner as runner_module

    credentials = object()
    state = {"fail_drive": True}
    mail = MockEmailClient()

    def _fake_loader(_settings: Any, _scopes: Any) -> Any:
        return credentials

    def _fake_drive_builder(
        settings: Any, *, credentials: Any = None
    ) -> MockDriveClient:
        if state["fail_drive"]:
            raise GoogleCredentialError(
                "Google OAuth token refresh failed: the refresh token is expired, "
                "revoked, or invalid (invalid_grant); re-authorise locally and verify "
                "connectivity.",
                reason="refresh_token_expired_or_revoked",
            )
        return MockDriveClient(root_folder=settings.google_drive_root_folder)

    def _fake_email_builder(settings: Any, *, credentials: Any = None) -> MockEmailClient:
        return mail

    monkeypatch.setattr(runner_module, "load_google_credentials", _fake_loader)
    monkeypatch.setattr(runner_module, "build_drive_client", _fake_drive_builder)
    monkeypatch.setattr(runner_module, "build_email_client", _fake_email_builder)
    settings = _live_settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))

    first = run_agent(
        settings,
        discovery_client=MockFirecrawlClient(sample_jobs_path=SAMPLE_JOBS),
        llm_client=MockGeminiClient(),
        history_repository=repo,
    )
    assert first.delivery_status == "partial"
    assert len(mail.sent) == 1
    first_history = JobHistoryService(repo).load()
    generated = [
        item
        for item in first_history.records
        if item.processing_status == JobProcessingStatus.GENERATED
    ]
    assert generated
    assert all(item.drive_delivered_at is None for item in generated)
    assert all(item.gmail_delivered_at is not None for item in generated)

    state["fail_drive"] = False
    second = run_agent(
        settings,
        discovery_client=MockFirecrawlClient(sample_jobs_path=SAMPLE_JOBS),
        llm_client=MockGeminiClient(),
        history_repository=repo,
    )
    assert second.delivery_status == "success"
    assert len(mail.sent) == 1
    retried = JobHistoryService(repo).load()
    reported = [
        item
        for item in retried.records
        if item.processing_status == JobProcessingStatus.REPORTED
    ]
    assert len(reported) == 3
    assert all(item.drive_delivered_at for item in reported)
    assert all(item.gmail_delivered_at for item in reported)


class SingleResumeFailureDrive(MockDriveClient):
    """Mock Drive that fails exactly one tailored resume PDF upload."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._failed = False

    def upload_file(
        self,
        local_path: str | Path,
        folder_id: str,
        *,
        name: str = "",
        mime_type: str = "",
    ):
        remote_name = name or Path(local_path).name
        if remote_name.endswith("_Resume.pdf") and not self._failed:
            self._failed = True
            raise DriveError(f"Simulated single-file Drive failure for {remote_name!r}.")
        return super().upload_file(
            local_path, folder_id, name=name, mime_type=mime_type
        )


def test_runner_uploads_organized_artifacts_emails_links_and_dedupes(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    drive = MockDriveClient()
    mail = MockEmailClient()

    first = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )

    weekday = first.started_at.strftime("%A")
    assert first.counts["recommended"] == 3
    assert first.delivery_status == "success"
    assert first.errors == []
    assert len(mail.sent) == 1

    folders = set(drive.folders)
    assert f"Internship-Agent/Reports/{weekday}" in folders
    assert "Internship-Agent/Tailored-Resumes" in folders
    assert "Internship-Agent/Application-Guides" in folders
    assert "Internship-Agent/Application-Tracker" in folders
    assert "Internship-Agent/Resume-Evolution" in folders
    assert any(
        folder.startswith("Internship-Agent/Tailored-Resumes/")
        and folder.count("/") == 2
        for folder in folders
    )

    html_body = mail.sent[0]["html_body"]
    assert "https://drive.google.com/file" in html_body
    assert "/view" in html_body
    assert "https://drive.google.com/drive/folders/" in html_body
    assert mail.sent[0]["attachments"]
    assert Path(mail.sent[0]["attachments"][0]).suffix == ".pdf"
    assert Path(mail.sent[0]["attachments"][0]).is_file()

    second = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )

    assert second.counts["history_skipped"] == 3
    assert second.counts["recommended"] == 0
    assert second.counts["generated_pdf"] == 0
    assert second.counts["generated_docx"] == 0
    assert second.delivery_status == "success"
    assert len(mail.sent) == 2
    assert "0 qualified roles" in mail.sent[-1]["subject"]

    payload = json.loads((tmp_path / "history.json").read_text(encoding="utf-8"))
    records = payload["records"]
    assert len(records) == 5
    assert sum(1 for record in records if record["processing_status"] == "REPORTED") == 3
    assert len(payload["runs"]) == 2
    assert payload["runs"][0]["history_skipped_count"] == 3
    assert "Shiva" not in json.dumps(payload)


def test_drive_partial_failure_is_isolated_and_email_still_delivered(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    drive = SingleResumeFailureDrive()
    mail = MockEmailClient()

    record = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )

    assert record.counts["recommended"] == 3
    assert record.counts["drive_uploads"] > 0
    assert record.counts["delivery_failures"] >= 1
    assert record.delivery_status == "partial"
    assert len(mail.sent) == 1
    assert any(name.endswith("_Resume.pdf") for _path, name, _link in drive.uploaded)
    assert list((tmp_path / "generated" / "Reports").rglob("*.pdf"))
    assert any("Simulated single-file Drive failure" in error["message"] for error in record.errors)


def test_gmail_failure_keeps_artifacts_and_records_failure(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    drive = MockDriveClient()
    mail = MockEmailClient(simulate_failure=True)

    record = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )

    assert record.delivery_status == "partial"
    assert any(error["category"] == "delivery_error" for error in record.errors)
    assert list((tmp_path / "generated" / "Reports").rglob("*.pdf"))
    assert len(drive.uploaded) > 0

    payload = json.loads((tmp_path / "history.json").read_text(encoding="utf-8"))
    reported = [
        record
        for record in payload["records"]
        if record["processing_status"] == "REPORTED"
    ]
    # Gmail failed, so jobs must remain retryable (GENERATED, not REPORTED).
    assert reported == []
    generated = [
        record
        for record in payload["records"]
        if record["processing_status"] == "GENERATED"
    ]
    assert len(generated) == 3
    assert all(record["delivery_failures"] for record in generated)
    assert all(record["drive_delivered_at"] for record in generated)
    assert all(record["gmail_delivered_at"] is None for record in generated)


def test_total_delivery_failure_leaves_jobs_retryable(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    drive = MockDriveClient(fail_all=True)
    mail = MockEmailClient(simulate_failure=True)

    record = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )

    assert record.delivery_status == "failed"
    assert record.counts["recommended"] == 3
    assert list((tmp_path / "generated" / "Reports").rglob("*.pdf"))
    assert list((tmp_path / "generated" / "Tailored-Resumes").rglob("*.pdf"))

    service = JobHistoryService(repo)
    history = service.load()
    statuses = [record.processing_status for record in history.records]
    assert statuses.count(JobProcessingStatus.GENERATED) == 3
    assert JobProcessingStatus.REPORTED not in statuses
    verified = [_job(record.fingerprint) for record in history.records]
    fresh, skipped = service.filter_new_verified_jobs(verified, history)
    assert skipped == []
    assert len(fresh) == len(verified)


def test_retry_after_drive_succeeded_gmail_failed_sends_email_and_marks_reported(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    drive = MockDriveClient()
    mail = MockEmailClient(simulate_failure=True)

    first = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )
    assert first.delivery_status == "partial"
    assert len(mail.sent) == 1
    history = JobHistoryService(repo).load()
    generated = [
        record
        for record in history.records
        if record.processing_status == JobProcessingStatus.GENERATED
    ]
    assert len(generated) == 3
    assert all(record.drive_delivered_at for record in generated)
    assert all(record.gmail_delivered_at is None for record in generated)
    assert JobProcessingStatus.REPORTED not in {
        record.processing_status for record in history.records
    }

    mail.simulate_failure = False
    second = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )
    assert second.delivery_status == "success"
    assert len(mail.sent) == 2
    retried = JobHistoryService(repo).load()
    reported = [
        record
        for record in retried.records
        if record.processing_status == JobProcessingStatus.REPORTED
    ]
    assert len(reported) == 3
    assert all(record.gmail_delivered_at for record in reported)
    assert all(record.resume_pdf_url for record in reported)


def test_retry_after_gmail_succeeded_drive_failed_skips_duplicate_email(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    drive = MockDriveClient(fail_all=True)
    mail = MockEmailClient()

    first = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )
    assert first.delivery_status == "partial"
    assert len(mail.sent) == 1
    history = JobHistoryService(repo).load()
    generated = [
        record
        for record in history.records
        if record.processing_status == JobProcessingStatus.GENERATED
    ]
    assert len(generated) == 3
    assert all(record.gmail_delivered_at for record in generated)
    assert all(record.drive_delivered_at is None for record in generated)
    assert JobProcessingStatus.REPORTED not in {
        record.processing_status for record in history.records
    }

    drive.fail_all = False
    second = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )
    assert second.delivery_status == "success"
    # Email was already delivered on the first attempt; do not resend it.
    assert len(mail.sent) == 1
    retried = JobHistoryService(repo).load()
    reported = [
        record
        for record in retried.records
        if record.processing_status == JobProcessingStatus.REPORTED
    ]
    assert len(reported) == 3
    assert all(record.drive_delivered_at for record in reported)
    assert all(record.gmail_delivered_at for record in reported)
    assert all(record.resume_pdf_url for record in reported)


def test_both_channels_fail_then_retry_and_then_dedupe(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    drive = MockDriveClient(fail_all=True)
    mail = MockEmailClient(simulate_failure=True)

    first = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )
    assert first.delivery_status == "failed"
    failed_history = JobHistoryService(repo).load()
    generated = [
        record
        for record in failed_history.records
        if record.processing_status == JobProcessingStatus.GENERATED
    ]
    assert len(generated) == 3
    assert all(record.drive_delivered_at is None for record in generated)
    assert all(record.gmail_delivered_at is None for record in generated)
    assert JobProcessingStatus.REPORTED not in {
        record.processing_status for record in failed_history.records
    }

    drive.fail_all = False
    mail.simulate_failure = False
    second = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )
    assert second.delivery_status == "success"
    assert len(mail.sent) == 2

    third = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )
    assert third.counts["history_skipped"] == 3
    assert third.counts["recommended"] == 0
    assert len(mail.sent) == 3
    assert "0 qualified roles" in mail.sent[-1]["subject"]


def test_finalize_channel_never_masks_failures_as_skipped() -> None:
    folder_failures = DeliveryChannelResult(channel="google_drive", failed=3)
    assert _finalize_channel(folder_failures, label="Google Drive").status == (
        DeliveryStatus.FAILED
    )

    partial = DeliveryChannelResult(channel="google_drive", failed=1, succeeded=1)
    assert _finalize_channel(partial, label="Google Drive").status == (
        DeliveryStatus.PARTIAL
    )

    success = DeliveryChannelResult(channel="google_drive", succeeded=2)
    assert _finalize_channel(success, label="Google Drive").status == (
        DeliveryStatus.SUCCESS
    )

    skipped = DeliveryChannelResult(channel="google_drive")
    assert _finalize_channel(skipped, label="Google Drive").status == (
        DeliveryStatus.SKIPPED
    )

    root_failure = DeliveryChannelResult(
        channel="google_drive", status=DeliveryStatus.FAILED
    )
    assert _finalize_channel(root_failure, label="Google Drive").status == (
        DeliveryStatus.FAILED
    )


class SubfolderFailureDrive(MockDriveClient):
    """Mock Drive whose nested folder creation always fails."""

    def ensure_folder(self, path):
        if len([segment for segment in path if str(segment).strip()]) > 1:
            raise DriveError("Simulated nested folder creation failure.")
        return super().ensure_folder(path)


def test_all_drive_folder_failures_are_reported_as_failed_not_skipped(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    drive = SubfolderFailureDrive()
    mail = MockEmailClient()

    record = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=drive,
        email_client=mail,
    )

    assert record.delivery_status == "partial"
    assert record.counts["drive_uploads"] == 0
    assert record.counts["delivery_failures"] >= 1
    assert any(error["category"] == "delivery_error" for error in record.errors)
    assert len(mail.sent) == 1
