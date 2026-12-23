"""Batch 2 security and reliability tests.

Covers history PII/secret redaction and retention, Drive transient retries and
idempotency, workflow action pinning, and preflight validation.  No test performs
real Google, GitHub, or network operations.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.agent.runner import run_agent
from app.config.settings import ConfigurationError, load_settings
from app.database.history import (
    JobHistoryRepository,
    JobHistoryService,
    LocalJsonHistoryBackend,
    append_run_record,
    find_history_record,
    history_summary,
    mark_delivery_partial,
    mark_reported,
    prune_history,
    record_delivery_failure,
)
from app.database.models import (
    ApplicationStatus,
    ApplicationGuide,
    EligibilityOutcome,
    HistoryRunRecord,
    Job,
    JobAnalysisResult,
    JobHistory,
    JobHistoryRecord,
    JobMatch,
    JobProcessingStatus,
    JobVerification,
    ReportEntry,
    ResumeArtifact,
    RunRecord,
    VerificationStatus,
)
from app.deployment import diagnostics, preflight
from app.main import main as cli_main
from app.notifications.gmail_client import MockEmailClient
from app.storage.drive_client import DriveError, GoogleDriveClient, MockDriveClient
from app.utils.logging import REDACTED, redact_pii_text
from app.utils.run_context import RunContext

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_JOBS = PROJECT_ROOT / "data" / "sample_jobs" / "sample_jobs.json"
WORKFLOW_PATH = PROJECT_ROOT / ".github" / "workflows" / "internship-agent.yml"
NOW = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)

SECRET = "batch2-secret-SENTINEL-12345"
EMAIL = "candidate.private@example.com"
CANDIDATE_NAME = "Shiva Komal"
RESUME = "Acme_Backend_Shiva_Resume.pdf"
TERMS = (SECRET, CANDIDATE_NAME, "Shiva", "Komal", EMAIL)

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.send"


def _assert_redacted(text: str) -> None:
    for raw in (SECRET, EMAIL, CANDIDATE_NAME, RESUME, "Shiva", "Komal"):
        assert raw not in text


def _job(fingerprint: str = "fp1") -> Job:
    return Job(
        job_id=f"job_{fingerprint}",
        fingerprint=fingerprint,
        company=f"Company {fingerprint}",
        title="Java Backend Intern",
        location="Hyderabad",
        work_mode="Hybrid",
        description="Java, Spring Boot",
        source_url=f"https://jobs.example.com/{fingerprint}",
        employer_url=f"https://careers.example.com/{fingerprint}",
        apply_url=f"https://careers.example.com/{fingerprint}/apply",
        canonical_url=f"https://jobs.example.com/{fingerprint}",
        discovered_at=NOW,
    )


def _record(fingerprint: str, **overrides: Any) -> JobHistoryRecord:
    values: dict[str, Any] = {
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
        "verification_status": VerificationStatus.REJECTED,
        "processing_status": JobProcessingStatus.REJECTED,
        "first_seen_at": NOW - timedelta(days=400),
        "last_seen_at": NOW - timedelta(days=400),
        "updated_at": NOW - timedelta(days=400),
    }
    values.update(overrides)
    return JobHistoryRecord(**values)


def _entry(job: Job) -> ReportEntry:
    verification = JobVerification(
        job_id=job.job_id,
        status=VerificationStatus.VERIFIED_OPEN,
        checked_at=NOW,
        evidence="Open on careers page",
        reason="Verified open",
    )
    analysis = JobAnalysisResult(
        job_id=job.job_id,
        required_skills=["Java"],
        eligibility_decision=EligibilityOutcome.ELIGIBLE,
    )
    match = JobMatch(
        job_id=job.job_id,
        score=90,
        eligibility=EligibilityOutcome.ELIGIBLE,
        explanation="Strong alignment.",
    )
    artifact = ResumeArtifact(
        job_id=job.job_id,
        pdf_path_or_url=f"generated/Tailored-Resumes/{RESUME}",
        docx_path_or_url=f"generated/Tailored-Resumes/{RESUME.replace('.pdf', '.docx')}",
        version="1.0.0",
        validation_status="PASSED",
        created_at=NOW,
    )
    guide = ApplicationGuide(
        job_id=job.job_id,
        company=job.company,
        role_title=job.title,
        official_employer_url=job.employer_url,
        direct_apply_url=job.apply_url,
        verification_status=VerificationStatus.VERIFIED_OPEN,
        checked_at=NOW,
    )
    return ReportEntry(
        job=job,
        verification=verification,
        analysis=analysis,
        match=match,
        artifact=artifact,
        guide=guide,
    )


# ---------------------------------------------------------------------------
# Configuration, logging, and PII redaction
# ---------------------------------------------------------------------------


def test_new_reliability_settings_defaults_overrides_and_bounds(tmp_path: Path) -> None:
    defaults = load_settings(env_file=tmp_path / "missing.env", environ={})
    assert defaults.gmail_sender_email == ""
    assert defaults.google_drive_max_retries == 3
    assert defaults.job_history_retention_days == 365
    assert defaults.safe_summary()["google_drive_max_retries"] == 3
    assert defaults.safe_summary()["job_history_retention_days"] == 365

    configured = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "GOOGLE_DRIVE_MAX_RETRIES": "5",
            "JOB_HISTORY_RETENTION_DAYS": "0",
            "GMAIL_SENDER_EMAIL": "alerts@example.com",
            "CANDIDATE_NAME": CANDIDATE_NAME,
            "GMAIL_RECIPIENT_EMAIL": EMAIL,
            "GEMINI_API_KEY": SECRET,
        },
    )
    assert configured.google_drive_max_retries == 5
    assert configured.job_history_retention_days == 0
    assert configured.safe_summary()["google_drive_max_retries"] == 5
    assert configured.safe_summary()["job_history_retention_days"] == 0

    terms = configured.get_redaction_terms()
    for expected in (SECRET, EMAIL, "alerts@example.com", CANDIDATE_NAME, "Shiva", "Komal"):
        assert expected in terms

    for env_key, bad_value in (
        ("GOOGLE_DRIVE_MAX_RETRIES", "0"),
        ("GOOGLE_DRIVE_MAX_RETRIES", "7"),
        ("JOB_HISTORY_RETENTION_DAYS", "-1"),
        ("JOB_HISTORY_RETENTION_DAYS", "3651"),
    ):
        with pytest.raises(ConfigurationError):
            load_settings(
                env_file=tmp_path / "missing.env",
                environ={env_key: bad_value},
            )


def test_oauth_client_secrets_removed_from_runtime_secrets_and_docs(tmp_path: Path) -> None:
    example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "GOOGLE_OAUTH_CLIENT_SECRETS_JSON" not in example
    assert "GOOGLE_OAUTH_TOKEN_JSON" in example
    assert "GOOGLE_DRIVE_MAX_RETRIES" in example
    assert "JOB_HISTORY_RETENTION_DAYS" in example
    assert "GMAIL_SENDER_EMAIL" in example

    docs = (PROJECT_ROOT / "docs" / "google-workspace-setup.md").read_text(
        encoding="utf-8"
    )
    assert "GOOGLE_OAUTH_CLIENT_SECRETS_JSON" not in docs
    assert "scripts/google_oauth_setup.py" in docs

    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={"GOOGLE_OAUTH_CLIENT_SECRETS_JSON": "ignored-client-secret"},
    )
    assert not hasattr(settings, "google_oauth_client_secrets_json")
    assert "ignored-client-secret" not in settings.get_secret_values()


def test_docs_document_required_sender_and_partial_delivery_semantics() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    setup_docs = (PROJECT_ROOT / "docs" / "google-workspace-setup.md").read_text(
        encoding="utf-8"
    )
    assert "succeeds or is partially successful" not in readme
    assert "remain `GENERATED` and retryable until both Drive and Gmail" in readme
    assert "derived from OAuth profile" not in readme
    assert "derived from OAuth profile" not in setup_docs
    assert "GMAIL_SENDER_EMAIL" in setup_docs
    assert "`gmail.send`" in setup_docs
    assert "`GMAIL_SENDER_EMAIL` must be configured" in setup_docs


def test_redact_pii_text_handles_email_resume_filename_and_short_name_terms() -> None:
    text = (
        f"failed for {EMAIL} {CANDIDATE_NAME} {RESUME} token {SECRET} "
        f"name=Li"
    )
    sanitized = redact_pii_text(text, [*TERMS, "Li"])
    assert "[REDACTED_EMAIL]" in sanitized
    assert "[REDACTED_FILENAME]" in sanitized
    assert REDACTED in sanitized
    assert "Li" not in sanitized
    _assert_redacted(sanitized)


def test_run_context_errors_are_redacted() -> None:
    ctx = RunContext(redaction_terms=TERMS)
    ctx.record_error(
        "delivery",
        "delivery_error",
        f"failed for {EMAIL} {CANDIDATE_NAME} {RESUME} token {SECRET}",
    )
    error = ctx.errors[0]
    assert error["category"] == "delivery_error"
    assert "[REDACTED_EMAIL]" in error["message"]
    assert "[REDACTED_FILENAME]" in error["message"]
    _assert_redacted(error["message"])


# ---------------------------------------------------------------------------
# History sanitization, structured categories, and safe retention
# ---------------------------------------------------------------------------


def test_run_history_redacts_pii_and_tracks_error_categories(tmp_path: Path) -> None:
    path = tmp_path / "history.json"
    repo = JobHistoryRepository(LocalJsonHistoryBackend(path))
    service = JobHistoryService(
        repo,
        retention_days=365,
        redaction_terms=TERMS,
        now_fn=lambda: NOW,
    )
    run = RunRecord(
        run_id="run_1",
        started_at=NOW,
        completed_at=NOW,
        counts={"discovered": 2, "reported": 0},
        errors=[
            {
                "stage": "pipeline",
                "category": "quota_exceeded",
                "message": (
                    f"quota failed for {EMAIL} {CANDIDATE_NAME} {RESUME} "
                    f"token {SECRET} " + "x" * 900
                ),
            },
            {
                "stage": "delivery",
                "category": "delivery_error",
                "message": f"delivery to {EMAIL} failed",
            },
            {
                "stage": "pipeline",
                "category": "quota_exceeded",
                "message": "duplicate category",
            },
        ],
    )

    history = service.record_run(run, delivery_status="partial")
    stored = history.runs[0]
    assert stored.error_categories == ["quota_exceeded", "delivery_error"]
    assert len(stored.errors) == 3
    assert stored.errors[0].startswith("quota_exceeded: ")
    assert len(stored.errors[0]) <= 520
    _assert_redacted(json.dumps(stored.model_dump(mode="json")))

    summary = history_summary(history, include_errors=False)
    assert "errors" not in summary["last_run"]
    assert summary["last_run"]["error_count"] == 3
    assert summary["last_run"]["error_categories"] == [
        "quota_exceeded",
        "delivery_error",
    ]
    # The default summary still exposes sanitized errors for backward compatibility.
    full_summary = history_summary(history)
    assert full_summary["last_run"]["error_count"] == 3
    assert len(full_summary["last_run"]["errors"]) == 3
    _assert_redacted(json.dumps(full_summary))
    assert path.read_text(encoding="utf-8")
    _assert_redacted(path.read_text(encoding="utf-8"))


def test_delivery_failure_history_is_sanitized() -> None:
    job = _job("fp1")
    entry = _entry(job)
    history = JobHistory(updated_at=NOW)
    failure = f"upload failed for {EMAIL} {CANDIDATE_NAME} {RESUME} token {SECRET}"

    history = record_delivery_failure(
        history,
        [job],
        [failure],
        redaction_terms=TERMS,
        now=NOW,
    )
    record = find_history_record(history, job)
    assert record is not None
    assert record.delivery_failures
    _assert_redacted(json.dumps(record.delivery_failures))

    history = mark_reported(
        history,
        [entry],
        report_id="report_1",
        report_links={"report": "https://drive.example/report_1"},
        resume_links={"pdf": "https://drive.example/resume.pdf"},
        delivery_failures=[failure],
        redaction_terms=TERMS,
        now=NOW,
    )
    record = find_history_record(history, job)
    assert record is not None
    _assert_redacted(json.dumps(record.delivery_failures))

    history = mark_delivery_partial(
        history,
        [entry],
        report_id="report_2",
        report_links={},
        resume_links={},
        delivery_failures=[failure],
        gmail_delivered=True,
        redaction_terms=TERMS,
        now=NOW,
    )
    record = find_history_record(history, job)
    assert record is not None
    _assert_redacted(json.dumps(record.delivery_failures))
    assert record.gmail_delivered_at == NOW


def test_cli_show_job_history_omits_legacy_raw_errors(tmp_path: Path, capsys) -> None:
    path = tmp_path / "history.json"
    repo = JobHistoryRepository(LocalJsonHistoryBackend(path))
    history = JobHistory(
        updated_at=NOW,
        runs=[
            HistoryRunRecord(
                run_id="legacy_run",
                started_at=NOW,
                completed_at=NOW,
                errors=[f"legacy error {EMAIL} {CANDIDATE_NAME} {SECRET} {RESUME}"],
                error_categories=["legacy_error"],
            )
        ],
    )
    repo.update(lambda _existing: history)

    exit_code = cli_main(
        [
            "--show-job-history",
            "--job-history-file",
            str(path),
            "--env-file",
            str(tmp_path / "missing.env"),
        ]
    )
    assert exit_code == 0
    output = capsys.readouterr().out
    payload = json.loads(output)
    last_run = payload["history"]["last_run"]
    assert last_run["error_count"] == 1
    assert last_run["error_categories"] == ["legacy_error"]
    assert "errors" not in last_run
    _assert_redacted(output)


def test_prune_history_preserves_reported_and_activity_records() -> None:
    old = NOW - timedelta(days=400)
    records = [
        _record("stale_discovered", processing_status=JobProcessingStatus.DISCOVERED, verification_status=VerificationStatus.UNVERIFIED),
        _record("stale_rejected"),
        _record("stale_duplicate", processing_status=JobProcessingStatus.DUPLICATE, verification_status=VerificationStatus.DUPLICATE),
        _record("fresh_rejected", last_seen_at=NOW - timedelta(days=5), updated_at=NOW - timedelta(days=5)),
        _record(
            "reported",
            processing_status=JobProcessingStatus.REPORTED,
            verification_status=VerificationStatus.VERIFIED_OPEN,
            last_reported_at=old,
            report_count=1,
        ),
        _record("generated", processing_status=JobProcessingStatus.GENERATED, verification_status=VerificationStatus.VERIFIED_OPEN),
        _record("with_notes", notes="Follow up next week"),
        _record("with_failure", delivery_failures=["gmail failed"]),
        _record("applied", application_status=ApplicationStatus.APPLIED),
        _record(
            "verified_open",
            processing_status=JobProcessingStatus.VERIFIED_OPEN,
            verification_status=VerificationStatus.VERIFIED_OPEN,
        ),
        _record("with_links", report_links=["https://drive.example/report"]),
    ]
    history = JobHistory(updated_at=NOW, records=records)

    preserved = prune_history(history, now=NOW, retention_days=0)
    assert len(preserved.records) == len(records)

    pruned = prune_history(history, now=NOW, retention_days=365)
    fingerprints = {record.fingerprint for record in pruned.records}
    assert fingerprints == {
        "fresh_rejected",
        "reported",
        "generated",
        "with_notes",
        "with_failure",
        "applied",
        "verified_open",
        "with_links",
    }
    assert {"stale_discovered", "stale_rejected", "stale_duplicate"}.isdisjoint(
        fingerprints
    )


def test_record_run_applies_retention_and_preserves_reported_jobs() -> None:
    old = NOW - timedelta(days=400)
    history = JobHistory(
        updated_at=NOW,
        records=[
            _record("stale_rejected"),
            _record(
                "reported",
                processing_status=JobProcessingStatus.REPORTED,
                verification_status=VerificationStatus.VERIFIED_OPEN,
                last_reported_at=old,
                report_count=1,
            ),
        ],
    )
    # Use append_run_record directly to exercise retention without touching disk.
    updated = append_run_record(
        history,
        RunRecord(run_id="run_2", started_at=NOW, completed_at=NOW),
        retention_days=365,
        now=NOW,
    )
    assert [record.fingerprint for record in updated.records] == ["reported"]
    assert updated.runs[0].run_id == "run_2"
    assert history.runs == []


# ---------------------------------------------------------------------------
# End-to-end runner sanitization
# ---------------------------------------------------------------------------


class _PiiFailingDrive(MockDriveClient):
    def upload_file(
        self,
        local_path: str | Path,
        folder_id: str,
        *,
        name: str = "",
        mime_type: str = "",
    ):
        raise DriveError(
            f"Simulated Drive upload failure for {EMAIL} {CANDIDATE_NAME} "
            f"{RESUME} token {SECRET}"
        )


def test_runner_error_paths_and_history_do_not_persist_pii(
    tmp_path: Path,
) -> None:
    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "MOCK_MODE": "true",
            "GENERATED_OUTPUT_DIR": str(tmp_path / "generated"),
            "JOB_HISTORY_BACKEND": "local",
            "JOB_HISTORY_PATH": str(tmp_path / "history.json"),
            "GMAIL_RECIPIENT_EMAIL": EMAIL,
            "CANDIDATE_NAME": CANDIDATE_NAME,
            "GEMINI_API_KEY": SECRET,
        },
    )
    repo = JobHistoryRepository(LocalJsonHistoryBackend(tmp_path / "history.json"))
    record = run_agent(
        settings,
        sample_jobs_path=SAMPLE_JOBS,
        history_repository=repo,
        drive_client=_PiiFailingDrive(),
        email_client=MockEmailClient(),
    )
    assert record.errors
    _assert_redacted(json.dumps(record.model_dump(mode="json")))
    history_text = (tmp_path / "history.json").read_text(encoding="utf-8")
    assert history_text
    _assert_redacted(history_text)


# ---------------------------------------------------------------------------
# Drive retry/backoff/idempotency
# ---------------------------------------------------------------------------


class _FakeExecutable:
    def __init__(self, fn):
        self._fn = fn

    def execute(self) -> dict[str, Any]:
        return self._fn()


class _StatusError(RuntimeError):
    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class _FakeDriveService:
    """Minimal Drive v3 service supporting list/create/update with fault plans."""

    def __init__(
        self,
        *,
        list_plan: list[Any] | None = None,
        create_plan: list[str] | None = None,
        update_plan: list[Any] | None = None,
    ) -> None:
        self.files_store: dict[str, dict[str, Any]] = {}
        self.folders_store: dict[str, dict[str, Any]] = {}
        self.list_plan = list(list_plan or [])
        self.create_plan = list(create_plan or [])
        self.update_plan = list(update_plan or [])
        self.calls = {"list": 0, "create": 0, "update": 0}
        self._next_id = 1

    def files(self) -> "_FakeDriveService":
        return self

    def list(self, **kwargs: Any) -> _FakeExecutable:
        self.calls["list"] += 1
        action = self.list_plan.pop(0) if self.list_plan else None

        def run() -> dict[str, Any]:
            if isinstance(action, Exception):
                raise action
            query = str(kwargs.get("q", ""))
            name_match = re.search(r"name = '([^']*)'", query)
            parent_match = re.search(r"'([^']*)' in parents", query)
            want_folder = "application/vnd.google-apps.folder" in query
            pool = (
                self.folders_store.values()
                if want_folder
                else self.files_store.values()
            )
            matches = []
            for item in pool:
                if name_match and item.get("name") != name_match.group(1):
                    continue
                if parent_match and parent_match.group(1) not in item.get(
                    "parents", []
                ):
                    continue
                matches.append(dict(item))
            return {"files": matches[:1]}

        return _FakeExecutable(run)

    def create(
        self, *, body: dict[str, Any], media_body: Any = None, fields: str = ""
    ) -> _FakeExecutable:
        self.calls["create"] += 1
        action = self.create_plan.pop(0) if self.create_plan else "ok"

        def run() -> dict[str, Any]:
            if action == "fail_before":
                raise _StatusError("503 backend unavailable", 503)
            item_id = f"id_{self._next_id}"
            self._next_id += 1
            item = {
                "id": item_id,
                "name": str(body.get("name", "")),
                "parents": list(body.get("parents", [])),
                "mimeType": str(body.get("mimeType", "")),
                "webViewLink": f"https://drive.example/{item_id}",
            }
            if body.get("mimeType") == "application/vnd.google-apps.folder":
                self.folders_store[item_id] = item
            else:
                self.files_store[item_id] = item
            if action == "fail_after":
                raise _StatusError("503 timeout after write", 503)
            return dict(item)

        return _FakeExecutable(run)

    def update(
        self,
        *,
        fileId: str,
        body: dict[str, Any],
        media_body: Any = None,
        fields: str = "",
    ) -> _FakeExecutable:
        self.calls["update"] += 1
        action = self.update_plan.pop(0) if self.update_plan else None

        def run() -> dict[str, Any]:
            if isinstance(action, Exception):
                raise action
            item = self.files_store.get(fileId)
            if item is None:
                raise RuntimeError("404 file not found")
            item["name"] = str(body.get("name", item["name"]))
            return dict(item)

        return _FakeExecutable(run)


def test_build_drive_client_uses_retry_and_redaction_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.storage.drive_client as drive_module

    class DummyCredentials:
        pass

    monkeypatch.setattr(
        drive_module,
        "load_google_credentials",
        lambda settings, scopes: DummyCredentials(),
    )
    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "MOCK_MODE": "false",
            "GOOGLE_DRIVE_MAX_RETRIES": "5",
            "CANDIDATE_NAME": CANDIDATE_NAME,
        },
        validate_secrets=False,
    )
    client = drive_module.build_drive_client(settings)
    assert isinstance(client, GoogleDriveClient)
    assert client.max_retries == 5
    assert CANDIDATE_NAME in client._redaction_terms


def test_drive_upload_retries_transient_failure_and_stays_idempotent(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / RESUME
    file_path.write_bytes(b"%PDF-1.4 sample")
    service = _FakeDriveService(create_plan=["fail_after"])
    sleeps: list[float] = []
    client = GoogleDriveClient(
        service=service,
        media_factory=lambda path, mime: str(path),
        max_retries=3,
        sleep_fn=sleeps.append,
    )

    first = client.upload_file(file_path, "folder_1")
    assert first.id == "id_1"
    assert len(service.files_store) == 1
    assert service.calls["create"] == 1
    assert service.calls["update"] == 1
    assert sleeps == [0.5]

    # A later run updates the existing file instead of creating a duplicate.
    second = client.upload_file(file_path, "folder_1")
    assert second.id == "id_1"
    assert len(service.files_store) == 1
    assert service.calls["create"] == 1
    assert service.calls["update"] == 2


def test_drive_upload_retries_429_then_fails_safely_without_pii(
    tmp_path: Path,
) -> None:
    file_path = tmp_path / RESUME
    file_path.write_bytes(b"%PDF-1.4 sample")
    sensitive_error = _StatusError(
        f"429 rate limit for {EMAIL} {RESUME} token {SECRET}", 429
    )
    service = _FakeDriveService(
        list_plan=[sensitive_error, sensitive_error, sensitive_error]
    )
    sleeps: list[float] = []
    client = GoogleDriveClient(
        service=service,
        media_factory=lambda path, mime: str(path),
        max_retries=2,
        sleep_fn=sleeps.append,
        redaction_terms=TERMS,
    )

    with pytest.raises(DriveError) as exc_info:
        client.upload_file(file_path, "folder_1")
    message = str(exc_info.value)
    assert "after 2 attempt(s)" in message
    assert "[REDACTED_EMAIL]" in message
    assert "[REDACTED_FILENAME]" in message
    _assert_redacted(message)
    assert service.calls["list"] == 2
    assert service.calls["create"] == 0
    assert sleeps == [0.5]


def test_drive_upload_permanent_error_fails_fast_without_retry(tmp_path: Path) -> None:
    file_path = tmp_path / RESUME
    file_path.write_bytes(b"%PDF-1.4 sample")
    service = _FakeDriveService(
        list_plan=[
            _StatusError(
                f"400 invalid argument for {EMAIL} {RESUME}", 400
            )
        ]
    )
    sleeps: list[float] = []
    client = GoogleDriveClient(
        service=service,
        media_factory=lambda path, mime: str(path),
        max_retries=3,
        sleep_fn=sleeps.append,
        redaction_terms=TERMS,
    )

    with pytest.raises(DriveError) as exc_info:
        client.upload_file(file_path, "folder_1")
    message = str(exc_info.value)
    _assert_redacted(message)
    assert "[REDACTED_EMAIL]" in message
    assert service.calls["list"] == 1
    assert service.calls["create"] == 0
    assert sleeps == []


def test_drive_folder_retry_is_idempotent_and_uses_backoff() -> None:
    service = _FakeDriveService(create_plan=["fail_after"])
    sleeps: list[float] = []
    client = GoogleDriveClient(
        service=service,
        media_factory=lambda path, mime: str(path),
        max_retries=3,
        sleep_fn=sleeps.append,
    )

    folder = client.ensure_folder(["Internship-Agent"])
    assert folder.id == "id_1"
    assert folder.web_view_link == "https://drive.example/id_1"
    assert len(service.folders_store) == 1
    assert service.calls["create"] == 1
    assert service.calls["list"] == 2
    assert sleeps == [0.5]

    cached = client.ensure_folder(["Internship-Agent"])
    assert cached.id == folder.id
    assert service.calls["create"] == 1
    assert service.calls["list"] == 2


# ---------------------------------------------------------------------------
# Preflight and workflow hardening
# ---------------------------------------------------------------------------


def _google_token() -> str:
    return json.dumps(
        {
            "token": "access-token",
            "refresh_token": "refresh-token-SENTINEL",
            "token_uri": "https://oauth2.googleapis.com/token",
            "client_id": "client-id.apps.googleusercontent.com",
            "client_secret": "client-secret-SENTINEL",
            "scopes": [DRIVE_SCOPE, GMAIL_SCOPE],
            "type": "authorized_user",
        }
    )


def _live_environment(**overrides: str) -> dict[str, str]:
    env = {
        "APP_ENV": "production",
        "MOCK_MODE": "false",
        "DELIVERY_ENABLED": "true",
        "JOB_HISTORY_BACKEND": "github",
        "GEMINI_API_KEY": "gemini-secret-SENTINEL",
        "FIRECRAWL_API_KEY": "firecrawl-secret-SENTINEL",
        "GOOGLE_OAUTH_TOKEN_JSON": _google_token(),
        "GMAIL_RECIPIENT_EMAIL": EMAIL,
        "GMAIL_SENDER_EMAIL": "alerts@example.com",
        "GITHUB_TOKEN": "github-token-SENTINEL",
        "GITHUB_REPOSITORY": "owner/private-repo",
    }
    env.update(overrides)
    return env


def test_diagnostics_redacts_candidate_name_email_and_configured_secret() -> None:
    env = _live_environment(
        CANDIDATE_NAME=CANDIDATE_NAME,
        GEMINI_API_KEY=SECRET,
    )

    def provider(_env, _secrets):
        return (
            None,
            f"history read warning for {CANDIDATE_NAME} {EMAIL} {SECRET}",
        )

    payload = diagnostics.build_diagnostics_payload(env, history_provider=provider)
    rendered = json.dumps(payload)
    _assert_redacted(rendered)
    assert "[REDACTED_EMAIL]" in payload["history_error"]


def test_preflight_validates_new_retry_and_retention_settings() -> None:
    def _offline_loader(_raw_token: str, _scopes: object) -> object:
        return object()

    env = _live_environment(
        GMAIL_SENDER_EMAIL="alerts@example.com",
        GMAIL_MAX_RETRIES="4",
        GOOGLE_DRIVE_MAX_RETRIES="2",
        JOB_HISTORY_RETENTION_DAYS="0",
    )
    report = preflight.run_preflight(env, credential_loader=_offline_loader)
    assert report["status"] == "ok"
    assert report["checks"]["gmail_sender"] == "configured"
    assert report["checks"]["gmail_max_retries"] == "4"
    assert report["checks"]["google_drive_max_retries"] == "2"
    assert report["checks"]["job_history_retention_days"] == "0"

    for key, value in (
        ("GMAIL_MAX_RETRIES", "0"),
        ("GMAIL_MAX_RETRIES", "7"),
        ("GOOGLE_DRIVE_MAX_RETRIES", "0"),
        ("GOOGLE_DRIVE_MAX_RETRIES", "7"),
        ("GOOGLE_DRIVE_MAX_RETRIES", "not-a-number-SENTINEL"),
        ("JOB_HISTORY_RETENTION_DAYS", "-1"),
        ("JOB_HISTORY_RETENTION_DAYS", "3651"),
        ("JOB_HISTORY_RETENTION_DAYS", "oops-SENTINEL"),
    ):
        bad_env = _live_environment(**{key: value})
        report = preflight.run_preflight(bad_env, credential_loader=_offline_loader)
        assert report["status"] == "preflight_error"
        assert report["checks"][key.lower()] == "invalid"
        assert any(key in message for message in report["errors"])
        rendered = json.dumps(report)
        assert "SENTINEL" not in rendered
        assert "not-a-number" not in rendered
        assert "oops" not in rendered


def test_workflow_pins_actions_to_full_commit_shas_and_wires_new_variables() -> None:
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    workflow = yaml.safe_load(raw)
    assert isinstance(workflow, dict)
    steps = workflow["jobs"]["run-agent"]["steps"]

    used_actions = [step["uses"] for step in steps if "uses" in step]
    assert used_actions
    for reference in used_actions:
        assert re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", reference), reference
    assert any(ref.startswith("actions/checkout@") for ref in used_actions)
    assert any(ref.startswith("actions/setup-python@") for ref in used_actions)
    assert any(ref.startswith("actions/upload-artifact@") for ref in used_actions)
    assert "@v" not in " ".join(used_actions)

    by_name = {str(step.get("name", "")): step for step in steps}
    expected = {
        "GMAIL_SENDER_EMAIL": "${{ vars.GMAIL_SENDER_EMAIL }}",
        "GMAIL_MAX_RETRIES": "${{ vars.GMAIL_MAX_RETRIES }}",
        "GOOGLE_DRIVE_MAX_RETRIES": "${{ vars.GOOGLE_DRIVE_MAX_RETRIES }}",
        "JOB_HISTORY_RETENTION_DAYS": "${{ vars.JOB_HISTORY_RETENTION_DAYS }}",
    }
    preflight_env = by_name["Validate deployment secrets and variables"]["env"]
    config_env = by_name["Validate application configuration"]["env"]
    agent_env = by_name["Run internship agent"]["env"]
    for key, expression in expected.items():
        assert preflight_env[key] == expression
        assert config_env[key] == expression
        assert agent_env[key] == expression
