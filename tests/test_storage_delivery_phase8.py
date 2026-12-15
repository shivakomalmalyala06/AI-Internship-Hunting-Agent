"""Phase 8 tests: durable job history, duplicate suppression, and Drive/Gmail delivery."""

from __future__ import annotations

import base64
import email
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
    DeliveryStatus,
    Job,
    JobHistory,
    JobHistoryRecord,
    JobProcessingStatus,
    JobVerification,
    VerificationStatus,
)
from app.main import main
from app.notifications.gmail_client import (
    GmailClient,
    MockEmailClient,
    build_mime_message,
)
from app.storage.drive_client import DriveError, MockDriveClient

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
    )
    parsed = email.message_from_bytes(message.as_bytes())
    attachments = [part for part in parsed.walk() if part.get_filename()]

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
    def __init__(self, failures: list[str]) -> None:
        self.failures = list(failures)
        self.attempts = 0

    def users(self) -> "_FakeGmailService":
        return self

    def messages(self) -> "_FakeGmailService":
        return self

    def send(self, **_kwargs: object) -> _FakeExecutable:
        self.attempts += 1
        if self.failures:
            raise RuntimeError(self.failures.pop(0))
        return _FakeExecutable({"id": "message-1"})


def test_gmail_client_retries_transient_errors_only() -> None:
    retrying = _FakeGmailService(["429 rate limit exceeded"])
    client = GmailClient(service=retrying, max_retries=2, sleep_fn=lambda _s: None)
    result = client.send_html(
        recipient="owner@example.com", subject="Report", html_body="<p>Hello</p>"
    )

    assert result.status == DeliveryStatus.SUCCESS
    assert result.message_id == "message-1"
    assert retrying.attempts == 2

    permanent = _FakeGmailService(["400 invalid argument", "should not be used"])
    failing_client = GmailClient(
        service=permanent, max_retries=3, sleep_fn=lambda _s: None
    )
    failed = failing_client.send_html(
        recipient="owner@example.com", subject="Report", html_body="<p>Hello</p>"
    )

    assert failed.status == DeliveryStatus.FAILED
    assert permanent.attempts == 1
    assert "400 invalid argument" in failed.error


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
    assert len(reported) == 3
    assert all(record["delivery_failures"] for record in reported)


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
