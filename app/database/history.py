"""Durable job history with local and GitHub-repository persistence backends.

GitHub Actions runners are ephemeral, so a runner-local SQLite file cannot be
treated as durable state.  This module provides a small, dependency-free history
document plus two backends:

* :class:`LocalJsonHistoryBackend` for local development and tests.
* :class:`GitHubContentsHistoryBackend` which commits the history JSON through
  the GitHub Contents API using optimistic concurrency (blob SHA + retry/merge).
  This survives independent workflow runs and uses no paid service.

The history document stores job fingerprints, verification status, processing
history, report IDs, and delivered document links, but never candidate PII.
"""

from __future__ import annotations

import base64
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.database.models import (
    ApplicationStatus,
    DeliveryStatus,
    HistoryRunRecord,
    Job,
    JobHistory,
    JobHistoryRecord,
    JobProcessingStatus,
    JobVerification,
    ReportEntry,
    RunRecord,
    VerificationStatus,
)
from app.utils.logging import redact_pii_text, redact_text

_VERIFICATION_TO_PROCESSING: dict[VerificationStatus, JobProcessingStatus] = {
    VerificationStatus.VERIFIED_OPEN: JobProcessingStatus.VERIFIED_OPEN,
    VerificationStatus.CLOSED: JobProcessingStatus.CLOSED,
    VerificationStatus.UNVERIFIED: JobProcessingStatus.UNVERIFIED,
    VerificationStatus.REJECTED: JobProcessingStatus.REJECTED,
    VerificationStatus.DUPLICATE: JobProcessingStatus.DUPLICATE,
}

_REPORTED_STATUSES = {JobProcessingStatus.REPORTED}
_MAX_HISTORY_RUNS = 200
_HISTORY_ERROR_MAX_LENGTH = 500
_PRUNEABLE_PROCESSING_STATUSES = {
    JobProcessingStatus.DISCOVERED,
    JobProcessingStatus.CLOSED,
    JobProcessingStatus.UNVERIFIED,
    JobProcessingStatus.REJECTED,
    JobProcessingStatus.DUPLICATE,
}


def _safe_history_text(text: Any, redaction_terms: Sequence[str] = ()) -> str:
    """Sanitize operational text before storing it in durable history."""
    return redact_pii_text(str(text or ""), redaction_terms)[
        :_HISTORY_ERROR_MAX_LENGTH
    ]


def _normalized_datetime(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def prune_history(
    history: JobHistory,
    *,
    now: datetime | None = None,
    retention_days: int = 365,
) -> JobHistory:
    """Prune only stale, never-reported discovery records from durable history.

    Reported/delivered jobs, generated artifacts, active application records,
    notes, and any record with links or failures are always preserved.  Setting
    ``retention_days`` to 0 disables pruning entirely.
    """
    if retention_days <= 0:
        return history
    timestamp = _normalized_datetime(now or utcnow())
    cutoff = timestamp - timedelta(days=retention_days)
    kept: list[JobHistoryRecord] = []
    for record in history.records:
        last_seen = _normalized_datetime(record.last_seen_at)
        has_activity = bool(
            record.last_reported_at
            or record.report_count
            or record.report_links
            or record.resume_pdf_url
            or record.resume_docx_url
            or record.drive_folder_url
            or record.notes
            or record.delivery_failures
            or record.application_status != ApplicationStatus.NEW
        )
        is_stale_unreported = (
            not has_activity
            and record.verification_status != VerificationStatus.VERIFIED_OPEN
            and record.processing_status in _PRUNEABLE_PROCESSING_STATUSES
            and last_seen < cutoff
        )
        if not is_stale_unreported:
            kept.append(record)
    if len(kept) == len(history.records):
        return history
    return history.model_copy(update={"records": kept, "updated_at": timestamp})


def utcnow() -> datetime:
    """Return the current UTC timestamp."""
    return datetime.now(timezone.utc)


class HistoryBackendError(RuntimeError):
    """Raised when a durable history backend cannot be read or written."""


class HistoryConflictError(HistoryBackendError):
    """Raised when an optimistic-concurrency write loses a race and should retry."""


class HistoryPersistenceError(HistoryBackendError):
    """Raised after retries are exhausted while persisting job history."""


class HistoryBackend(Protocol):
    """Minimal storage contract used by :class:`JobHistoryRepository`."""

    name: str
    enabled: bool
    max_retries: int

    def describe(self) -> str: ...

    def load(self) -> "HistorySnapshot": ...

    def save(self, history: JobHistory, revision: str) -> str: ...


@dataclass
class HistorySnapshot:
    """Loaded history document plus the backend revision token used for writes."""

    history: JobHistory
    revision: str = ""


class NullHistoryBackend:
    """No-op backend used when persistence is intentionally disabled (e.g. mock tests)."""

    name = "disabled"
    enabled = False
    max_retries = 1

    def describe(self) -> str:
        return "disabled"

    def load(self) -> HistorySnapshot:
        return HistorySnapshot(history=JobHistory(updated_at=utcnow()))

    def save(self, history: JobHistory, revision: str) -> str:
        return ""


class LocalJsonHistoryBackend:
    """Atomic local JSON history backend for local runs and tests.

    This is intentionally *not* described as durable for GitHub Actions: a fresh
    runner does not retain this file.  Production uses the GitHub backend.
    """

    name = "local_json"
    enabled = True
    max_retries = 3

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def describe(self) -> str:
        return f"local_json:{self.path}"

    def load(self) -> HistorySnapshot:
        if not self.path.is_file():
            return HistorySnapshot(history=JobHistory(updated_at=utcnow()))
        try:
            payload = self.path.read_text(encoding="utf-8")
            history = JobHistory.model_validate_json(payload)
        except (OSError, ValueError) as exc:
            raise HistoryBackendError(f"Could not read local job history: {exc}") from exc
        return HistorySnapshot(history=history)

    def save(self, history: JobHistory, revision: str) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_name(f".{self.path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            temp_path.write_text(history.model_dump_json(indent=2), encoding="utf-8")
            os.replace(temp_path, self.path)
        except OSError as exc:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise HistoryBackendError(f"Could not write local job history: {exc}") from exc
        return ""


RequestFn = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, str], bytes]]


def _default_github_request(
    url: str, method: str, headers: dict[str, str], data: bytes | None
) -> tuple[int, dict[str, str], bytes]:
    request = Request(url=url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:  # noqa: S310 - fixed GitHub API host
            return int(response.status), dict(response.headers), response.read()
    except HTTPError as exc:
        return int(exc.code), dict(exc.headers or {}), exc.read()
    except URLError as exc:
        raise HistoryBackendError(f"GitHub history request failed: {exc.reason}") from exc


class GitHubContentsHistoryBackend:
    """Persist the history JSON in a private repository via the GitHub Contents API.

    Optimistic concurrency is enforced with the file blob SHA returned by GET.
    A write with a stale SHA raises :class:`HistoryConflictError`; the repository
    reloads and merges before retrying.  This is the mechanism that lets state
    survive separate GitHub Actions workflow runs without paid infrastructure.
    """

    name = "github_contents"
    enabled = True

    def __init__(
        self,
        *,
        token: str,
        repository: str,
        path: str = "state/job_history.json",
        branch: str = "",
        api_url: str = "https://api.github.com",
        request_fn: RequestFn | None = None,
        max_retries: int = 3,
        commit_message: str = "chore: update internship job history [skip ci]",
    ) -> None:
        if not token.strip():
            raise HistoryPersistenceError("GitHub history backend requires a token.")
        if "/" not in repository:
            raise HistoryPersistenceError(
                "GitHub history backend requires GITHUB_REPOSITORY as 'owner/repo'."
            )
        self._token = token.strip()
        self.repository = repository.strip()
        self.path = path.strip().lstrip("/")
        self.branch = branch.strip()
        self.api_url = api_url.rstrip("/")
        self._request = request_fn or _default_github_request
        self.max_retries = max(1, max_retries)
        self.commit_message = commit_message

    def _api_url(self) -> str:
        return (
            f"{self.api_url}/repos/{self.repository}/contents/"
            f"{quote(self.path, safe='/')}"
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-internship-hunting-agent",
        }

    def describe(self) -> str:
        branch = self.branch or "default-branch"
        return f"github:{self.repository}:{self.path}@{branch}"

    def load(self) -> HistorySnapshot:
        url = self._api_url()
        if self.branch:
            url = f"{url}?ref={quote(self.branch, safe='')}"
        status, _headers, body = self._request(url, "GET", self._headers(), None)
        if status == 404:
            return HistorySnapshot(history=JobHistory(updated_at=utcnow()))
        if status != 200:
            raise HistoryBackendError(
                f"GitHub history GET failed with HTTP {status}: "
                f"{redact_text(body.decode('utf-8', errors='replace')[:300])}"
            )
        try:
            payload = json.loads(body.decode("utf-8"))
            content = base64.b64decode(payload["content"]).decode("utf-8")
            history = JobHistory.model_validate_json(content)
            return HistorySnapshot(history=history, revision=str(payload.get("sha", "")))
        except (KeyError, ValueError, TypeError) as exc:
            raise HistoryBackendError(f"Invalid GitHub history payload: {exc}") from exc

    def save(self, history: JobHistory, revision: str) -> str:
        payload: dict[str, Any] = {
            "message": self.commit_message,
            "content": base64.b64encode(
                history.model_dump_json(indent=2).encode("utf-8")
            ).decode("ascii"),
        }
        if self.branch:
            payload["branch"] = self.branch
        if revision:
            payload["sha"] = revision

        status, _headers, body = self._request(
            self._api_url(),
            "PUT",
            {**self._headers(), "Content-Type": "application/json"},
            json.dumps(payload).encode("utf-8"),
        )
        if status in {409, 422}:
            raise HistoryConflictError(
                "GitHub history write conflict; reloading and merging."
            )
        if status not in {200, 201}:
            raise HistoryBackendError(
                f"GitHub history PUT failed with HTTP {status}: "
                f"{redact_text(body.decode('utf-8', errors='replace')[:300])}"
            )
        try:
            result = json.loads(body.decode("utf-8"))
            return str(result.get("content", {}).get("sha", ""))
        except (ValueError, TypeError):
            return ""


class JobHistoryRepository:
    """Read/write a durable history document with conflict-safe updates."""

    def __init__(
        self,
        backend: HistoryBackend,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.backend = backend
        self._sleep = sleep_fn

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.backend, "enabled", False))

    def describe(self) -> str:
        return self.backend.describe()

    def load(self) -> JobHistory:
        if not self.enabled:
            return JobHistory(updated_at=utcnow())
        return self.backend.load().history

    def update(
        self,
        mutator: Callable[[JobHistory], JobHistory],
        *,
        retries: int | None = None,
    ) -> JobHistory:
        """Load the latest document, apply ``mutator``, and save with retries.

        ``mutator`` may be called more than once if another writer wins a race,
        so it must be a pure function of its input history.
        """
        if not self.enabled:
            return mutator(JobHistory(updated_at=utcnow()))

        attempts = retries or self.backend.max_retries
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            snapshot = self.backend.load()
            candidate = mutator(snapshot.history)
            candidate = candidate.model_copy(
                update={
                    "updated_at": utcnow(),
                    "revision": snapshot.history.revision + 1,
                }
            )
            try:
                self.backend.save(candidate, snapshot.revision)
                return candidate
            except HistoryConflictError as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    self._sleep(min(2.0, 0.25 * (2**attempt)))
                continue
            except HistoryBackendError:
                raise
        raise HistoryPersistenceError(
            f"Could not persist job history after {attempts} attempt(s): {last_error}"
        )


# ---------------------------------------------------------------------------
# Pure history transformations
# ---------------------------------------------------------------------------


def _unique(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _norm_url(value: str) -> str:
    return (value or "").strip().lower().rstrip("/")


def _record_urls(record: JobHistoryRecord) -> set[str]:
    return {
        url
        for url in (
            _norm_url(record.canonical_url),
            _norm_url(record.employer_url),
            _norm_url(record.apply_url),
            _norm_url(record.source_url),
        )
        if url
    }


def _job_urls(job: Job) -> set[str]:
    return {
        url
        for url in (
            _norm_url(job.canonical_url),
            _norm_url(job.employer_url),
            _norm_url(job.apply_url),
            _norm_url(job.source_url),
        )
        if url
    }


def _find_record_index(records: Sequence[JobHistoryRecord], job: Job) -> int:
    for index, record in enumerate(records):
        if record.fingerprint and record.fingerprint == job.fingerprint:
            return index
    job_urls = _job_urls(job)
    if job_urls:
        for index, record in enumerate(records):
            if job_urls & _record_urls(record):
                return index
    return -1


def find_history_record(history: JobHistory, job: Job) -> JobHistoryRecord | None:
    """Find a history record by fingerprint or canonical/employer/apply URL."""
    index = _find_record_index(history.records, job)
    return history.records[index] if index >= 0 else None


def is_previously_reported(
    record: JobHistoryRecord | None,
    *,
    now: datetime | None = None,
    dedupe_days: int = 30,
) -> bool:
    """Return True when a job was already delivered and should not be re-sent.

    Only a successful delivery marks a record ``REPORTED``.  Closed/rejected jobs
    are never skipped, so a genuinely re-opened listing can be reported again.
    """
    if record is None or record.last_reported_at is None:
        return False
    if record.processing_status not in _REPORTED_STATUSES:
        return False
    if record.verification_status in {
        VerificationStatus.CLOSED,
        VerificationStatus.REJECTED,
        VerificationStatus.DUPLICATE,
    }:
        return False
    if dedupe_days <= 0:
        return True
    observed = now or utcnow()
    return observed - record.last_reported_at < timedelta(days=dedupe_days)


def partition_previously_reported(
    jobs: Sequence[Job],
    history: JobHistory,
    *,
    now: datetime | None = None,
    dedupe_days: int = 30,
) -> tuple[list[Job], list[Job]]:
    """Split verified jobs into new and already-reported groups."""
    fresh: list[Job] = []
    skipped: list[Job] = []
    for job in jobs:
        record = find_history_record(history, job)
        if is_previously_reported(record, now=now, dedupe_days=dedupe_days):
            skipped.append(job)
        else:
            fresh.append(job)
    return fresh, skipped


def _base_record(job: Job, *, now: datetime) -> JobHistoryRecord:
    return JobHistoryRecord(
        fingerprint=job.fingerprint,
        job_id=job.job_id,
        company=job.company,
        title=job.title,
        location=job.location,
        work_mode=job.work_mode,
        canonical_url=job.canonical_url or job.employer_url,
        source_url=job.source_url,
        employer_url=job.employer_url,
        apply_url=job.apply_url,
        first_seen_at=now,
        last_seen_at=now,
        updated_at=now,
        discovered_run_ids=[],
    )


def upsert_discovered_jobs(
    history: JobHistory,
    jobs: Sequence[Job],
    run_id: str,
    *,
    now: datetime | None = None,
) -> JobHistory:
    """Create or refresh history records for normalized discovery results."""
    timestamp = now or utcnow()
    records = list(history.records)
    for job in jobs:
        index = _find_record_index(records, job)
        if index < 0:
            record = _base_record(job, now=timestamp)
            record = record.model_copy(
                update={
                    "discovered_run_ids": _unique([run_id]),
                    "seen_count": 1,
                }
            )
            records.append(record)
            continue
        current = records[index]
        records[index] = current.model_copy(
            update={
                "job_id": job.job_id or current.job_id,
                "company": job.company or current.company,
                "title": job.title or current.title,
                "location": job.location or current.location,
                "work_mode": job.work_mode or current.work_mode,
                "canonical_url": job.canonical_url or job.employer_url or current.canonical_url,
                "source_url": job.source_url or current.source_url,
                "employer_url": job.employer_url or current.employer_url,
                "apply_url": job.apply_url or current.apply_url,
                "last_seen_at": timestamp,
                "seen_count": current.seen_count + 1,
                "discovered_run_ids": _unique([*current.discovered_run_ids, run_id]),
                "updated_at": timestamp,
            }
        )
    return history.model_copy(
        update={"records": records, "updated_at": timestamp}
    )


def upsert_verifications(
    history: JobHistory,
    jobs: Sequence[Job],
    verifications: Sequence[JobVerification],
    run_id: str,
    *,
    now: datetime | None = None,
) -> JobHistory:
    """Record verification status and timestamps while preserving report history."""
    timestamp = now or utcnow()
    jobs_by_id = {job.job_id: job for job in jobs}
    records = list(history.records)

    for verification in verifications:
        job = jobs_by_id.get(verification.job_id)
        if job is None:
            continue
        index = _find_record_index(records, job)
        if index < 0:
            current = _base_record(job, now=timestamp).model_copy(
                update={"discovered_run_ids": _unique([run_id])}
            )
            records.append(current)
            index = len(records) - 1
        current = records[index]

        mapped_status = _VERIFICATION_TO_PROCESSING.get(
            verification.status, JobProcessingStatus.UNVERIFIED
        )
        if (
            verification.status == VerificationStatus.VERIFIED_OPEN
            and current.processing_status
            in {JobProcessingStatus.REPORTED, JobProcessingStatus.RECOMMENDED}
        ):
            # Keep the stronger lifecycle state so duplicate suppression still works.
            processing_status = current.processing_status
        else:
            processing_status = mapped_status

        records[index] = current.model_copy(
            update={
                "verification_status": verification.status,
                "last_verified_at": verification.checked_at or timestamp,
                "processing_status": processing_status,
                "updated_at": timestamp,
            }
        )

    return history.model_copy(
        update={"records": records, "updated_at": timestamp}
    )


def mark_recommended(
    history: JobHistory,
    jobs: Sequence[Job],
    *,
    now: datetime | None = None,
) -> JobHistory:
    """Mark matched jobs as recommended before artifact generation."""
    timestamp = now or utcnow()
    records = list(history.records)
    for job in jobs:
        index = _find_record_index(records, job)
        if index < 0:
            records.append(_base_record(job, now=timestamp))
            index = len(records) - 1
        current = records[index]
        records[index] = current.model_copy(
            update={
                "processing_status": JobProcessingStatus.RECOMMENDED,
                "updated_at": timestamp,
            }
        )
    return history.model_copy(
        update={"records": records, "updated_at": timestamp}
    )


def mark_generated(
    history: JobHistory,
    entries: Sequence[ReportEntry],
    *,
    report_id: str,
    now: datetime | None = None,
) -> JobHistory:
    """Mark artifacts as generated locally, before delivery succeeds."""
    timestamp = now or utcnow()
    records = list(history.records)
    for entry in entries:
        job = entry.job
        index = _find_record_index(records, job)
        if index < 0:
            records.append(_base_record(job, now=timestamp))
            index = len(records) - 1
        current = records[index]
        records[index] = current.model_copy(
            update={
                "processing_status": JobProcessingStatus.GENERATED,
                "last_report_id": report_id,
                "report_run_ids": _unique([*current.report_run_ids, report_id]),
                "updated_at": timestamp,
            }
        )
    return history.model_copy(
        update={"records": records, "updated_at": timestamp}
    )


def mark_reported(
    history: JobHistory,
    entries: Sequence[ReportEntry],
    *,
    report_id: str,
    report_links: dict[str, str],
    resume_links: dict[str, dict[str, str]],
    drive_folder_url: str = "",
    delivery_failures: Sequence[str] = (),
    drive_delivered: bool = True,
    gmail_delivered: bool = True,
    redaction_terms: Sequence[str] = (),
    now: datetime | None = None,
) -> JobHistory:
    """Mark jobs as successfully delivered and store Drive/document links."""
    timestamp = now or utcnow()
    safe_failures = [
        _safe_history_text(failure, redaction_terms) for failure in delivery_failures
    ]
    records = list(history.records)
    for entry in entries:
        job = entry.job
        index = _find_record_index(records, job)
        if index < 0:
            records.append(_base_record(job, now=timestamp))
            index = len(records) - 1
        current = records[index]
        links = resume_links.get(job.job_id, {})
        drive_ts = current.drive_delivered_at or (timestamp if drive_delivered else None)
        gmail_ts = current.gmail_delivered_at or (timestamp if gmail_delivered else None)
        records[index] = current.model_copy(
            update={
                "processing_status": JobProcessingStatus.REPORTED,
                "last_reported_at": timestamp,
                "last_report_id": report_id,
                "report_count": current.report_count + 1,
                "report_run_ids": _unique([*current.report_run_ids, report_id]),
                "resume_pdf_url": links.get("pdf", current.resume_pdf_url),
                "resume_docx_url": links.get("docx", current.resume_docx_url),
                "drive_folder_url": drive_folder_url or current.drive_folder_url,
                "report_links": _unique(
                    [*current.report_links, *report_links.values()]
                ),
                "delivery_failures": _unique(
                    [*current.delivery_failures, *safe_failures]
                ),
                "drive_delivered_at": drive_ts,
                "gmail_delivered_at": gmail_ts,
                "updated_at": timestamp,
            }
        )
    return history.model_copy(
        update={"records": records, "updated_at": timestamp}
    )


def mark_delivery_partial(
    history: JobHistory,
    entries: Sequence[ReportEntry],
    *,
    report_id: str,
    report_links: dict[str, str],
    resume_links: dict[str, dict[str, str]],
    drive_folder_url: str = "",
    delivery_failures: Sequence[str] = (),
    drive_delivered: bool = False,
    gmail_delivered: bool = False,
    redaction_terms: Sequence[str] = (),
    now: datetime | None = None,
) -> JobHistory:
    """Record a partial delivery while keeping jobs retryable.

    Successful channel timestamps and links are preserved so the next run can
    retry only the incomplete channel without losing prior artifacts or resending
    an already-delivered report email.
    """
    timestamp = now or utcnow()
    safe_failures = [
        _safe_history_text(failure, redaction_terms) for failure in delivery_failures
    ]
    records = list(history.records)
    for entry in entries:
        job = entry.job
        index = _find_record_index(records, job)
        if index < 0:
            records.append(_base_record(job, now=timestamp))
            index = len(records) - 1
        current = records[index]
        links = resume_links.get(job.job_id, {})
        next_status = (
            current.processing_status
            if current.processing_status == JobProcessingStatus.REPORTED
            else JobProcessingStatus.GENERATED
        )
        drive_ts = current.drive_delivered_at or (timestamp if drive_delivered else None)
        gmail_ts = current.gmail_delivered_at or (timestamp if gmail_delivered else None)
        records[index] = current.model_copy(
            update={
                "processing_status": next_status,
                "last_report_id": report_id,
                "report_run_ids": _unique([*current.report_run_ids, report_id]),
                "resume_pdf_url": links.get("pdf", current.resume_pdf_url),
                "resume_docx_url": links.get("docx", current.resume_docx_url),
                "drive_folder_url": drive_folder_url or current.drive_folder_url,
                "report_links": _unique(
                    [*current.report_links, *report_links.values()]
                ),
                "delivery_failures": _unique(
                    [*current.delivery_failures, *safe_failures]
                ),
                "drive_delivered_at": drive_ts,
                "gmail_delivered_at": gmail_ts,
                "updated_at": timestamp,
            }
        )
    return history.model_copy(
        update={"records": records, "updated_at": timestamp}
    )


def record_delivery_failure(
    history: JobHistory,
    jobs: Sequence[Job],
    failures: Sequence[str],
    *,
    redaction_terms: Sequence[str] = (),
    now: datetime | None = None,
) -> JobHistory:
    """Retain delivery failures without falsely marking jobs as reported."""
    timestamp = now or utcnow()
    safe_failures = [
        _safe_history_text(failure, redaction_terms) for failure in failures
    ]
    records = list(history.records)
    for job in jobs:
        index = _find_record_index(records, job)
        if index < 0:
            records.append(_base_record(job, now=timestamp))
            index = len(records) - 1
        current = records[index]
        next_status = (
            current.processing_status
            if current.processing_status == JobProcessingStatus.REPORTED
            else JobProcessingStatus.GENERATED
        )
        records[index] = current.model_copy(
            update={
                "processing_status": next_status,
                "delivery_failures": _unique(
                    [*current.delivery_failures, *safe_failures]
                ),
                "updated_at": timestamp,
            }
        )
    return history.model_copy(
        update={"records": records, "updated_at": timestamp}
    )


def append_run_record(
    history: JobHistory,
    run_record: RunRecord,
    *,
    history_skipped_count: int = 0,
    delivery_status: str = "not_attempted",
    retention_days: int = 365,
    redaction_terms: Sequence[str] = (),
    now: datetime | None = None,
) -> JobHistory:
    """Append or replace a compact run audit entry and apply safe retention."""
    timestamp = now or utcnow()
    counts = run_record.counts
    error_messages: list[str] = []
    error_categories: list[str] = []
    for error in run_record.errors:
        message = error.get("message")
        if not message:
            continue
        category = str(error.get("category") or "unknown").strip() or "unknown"
        safe_message = _safe_history_text(message, redaction_terms)
        error_messages.append(f"{category}: {safe_message}")
        if category not in error_categories:
            error_categories.append(category)
    history_run = HistoryRunRecord(
        run_id=run_record.run_id,
        started_at=run_record.started_at,
        completed_at=run_record.completed_at,
        discovered_count=int(counts.get("discovered", 0)),
        verified_count=int(counts.get("verified", 0)),
        recommended_count=int(counts.get("recommended", 0)),
        reported_count=int(counts.get("reported", counts.get("recommended", 0))),
        history_skipped_count=max(0, int(history_skipped_count)),
        quota_status=run_record.quota_status,
        delivery_status=delivery_status,
        errors=error_messages[-20:],
        error_categories=error_categories[-20:],
    )
    runs = {run.run_id: run for run in history.runs}
    runs[history_run.run_id] = history_run
    ordered = sorted(runs.values(), key=lambda item: item.started_at, reverse=True)
    pruned = prune_history(history, now=timestamp, retention_days=retention_days)
    return pruned.model_copy(
        update={"runs": ordered[:_MAX_HISTORY_RUNS], "updated_at": timestamp}
    )


def _merge_record(left: JobHistoryRecord, right: JobHistoryRecord) -> JobHistoryRecord:
    latest = left if left.updated_at >= right.updated_at else right
    application_status = latest.application_status
    if application_status == ApplicationStatus.NEW:
        for candidate in (left, right):
            if candidate.application_status != ApplicationStatus.NEW:
                application_status = candidate.application_status
                break

    def _max_dt(
        a: datetime | None, b: datetime | None
    ) -> datetime | None:
        values = [value for value in (a, b) if value is not None]
        return max(values) if values else None

    notes = _unique([left.notes, right.notes])
    return latest.model_copy(
        update={
            "first_seen_at": min(left.first_seen_at, right.first_seen_at),
            "last_seen_at": max(left.last_seen_at, right.last_seen_at),
            "last_verified_at": _max_dt(left.last_verified_at, right.last_verified_at),
            "last_reported_at": _max_dt(left.last_reported_at, right.last_reported_at),
            "drive_delivered_at": _max_dt(
                left.drive_delivered_at, right.drive_delivered_at
            ),
            "gmail_delivered_at": _max_dt(
                left.gmail_delivered_at, right.gmail_delivered_at
            ),
            "updated_at": max(left.updated_at, right.updated_at),
            "report_count": max(left.report_count, right.report_count),
            "seen_count": max(left.seen_count, right.seen_count),
            "discovered_run_ids": _unique(
                [*left.discovered_run_ids, *right.discovered_run_ids]
            ),
            "report_run_ids": _unique([*left.report_run_ids, *right.report_run_ids]),
            "report_links": _unique([*left.report_links, *right.report_links]),
            "delivery_failures": _unique(
                [*left.delivery_failures, *right.delivery_failures]
            ),
            "resume_pdf_url": latest.resume_pdf_url or left.resume_pdf_url or right.resume_pdf_url,
            "resume_docx_url": latest.resume_docx_url or left.resume_docx_url or right.resume_docx_url,
            "drive_folder_url": latest.drive_folder_url or left.drive_folder_url or right.drive_folder_url,
            "application_status": application_status,
            "notes": "; ".join(notes),
        }
    )


def merge_histories(base: JobHistory, incoming: JobHistory) -> JobHistory:
    """Union two history documents, preserving the latest status and all run IDs."""
    records = list(base.records)
    for record in incoming.records:
        index = -1
        for candidate_index, candidate in enumerate(records):
            if candidate.fingerprint == record.fingerprint:
                index = candidate_index
                break
            if _record_urls(candidate) & _record_urls(record):
                index = candidate_index
                break
        if index >= 0:
            records[index] = _merge_record(records[index], record)
        else:
            records.append(record)

    runs = {run.run_id: run for run in base.runs}
    for run in incoming.runs:
        runs[run.run_id] = run
    ordered_runs = sorted(runs.values(), key=lambda item: item.started_at, reverse=True)

    return JobHistory(
        schema_version=max(base.schema_version, incoming.schema_version),
        revision=max(base.revision, incoming.revision),
        updated_at=max(base.updated_at, incoming.updated_at),
        records=records,
        runs=ordered_runs[:_MAX_HISTORY_RUNS],
    )


class JobHistoryService:
    """High-level history operations used by the agent runner."""

    def __init__(
        self,
        repository: JobHistoryRepository,
        *,
        dedupe_days: int = 30,
        retention_days: int = 365,
        redaction_terms: Sequence[str] = (),
        now_fn: Callable[[], datetime] = utcnow,
    ) -> None:
        self.repository = repository
        self.dedupe_days = max(0, dedupe_days)
        self.retention_days = max(0, retention_days)
        self._redaction_terms = tuple(
            term.strip() for term in redaction_terms if term and term.strip()
        )
        self._now = now_fn

    @property
    def enabled(self) -> bool:
        return self.repository.enabled

    def describe(self) -> str:
        return self.repository.describe()

    def load(self) -> JobHistory:
        return self.repository.load()

    def record_discovery(self, jobs: Sequence[Job], run_id: str) -> JobHistory:
        timestamp = self._now()
        return self.repository.update(
            lambda history: upsert_discovered_jobs(
                history, jobs, run_id, now=timestamp
            )
        )

    def record_verifications(
        self,
        jobs: Sequence[Job],
        verifications: Sequence[JobVerification],
        run_id: str,
    ) -> JobHistory:
        timestamp = self._now()
        return self.repository.update(
            lambda history: upsert_verifications(
                history, jobs, verifications, run_id, now=timestamp
            )
        )

    def record_discovery_and_verification(
        self,
        jobs: Sequence[Job],
        verifications: Sequence[JobVerification],
        run_id: str,
    ) -> JobHistory:
        timestamp = self._now()

        def _mutate(history: JobHistory) -> JobHistory:
            discovered = upsert_discovered_jobs(history, jobs, run_id, now=timestamp)
            return upsert_verifications(
                discovered, jobs, verifications, run_id, now=timestamp
            )

        return self.repository.update(_mutate)

    def filter_new_verified_jobs(
        self,
        jobs: Sequence[Job],
        history: JobHistory,
    ) -> tuple[list[Job], list[Job]]:
        return partition_previously_reported(
            jobs,
            history,
            now=self._now(),
            dedupe_days=self.dedupe_days,
        )

    def record_recommended(self, jobs: Sequence[Job]) -> JobHistory:
        timestamp = self._now()
        return self.repository.update(
            lambda history: mark_recommended(history, jobs, now=timestamp)
        )

    def record_generated(self, entries: Sequence[ReportEntry], report_id: str) -> JobHistory:
        timestamp = self._now()
        return self.repository.update(
            lambda history: mark_generated(
                history, entries, report_id=report_id, now=timestamp
            )
        )

    def record_reported(
        self,
        entries: Sequence[ReportEntry],
        *,
        report_id: str,
        report_links: dict[str, str],
        resume_links: dict[str, dict[str, str]],
        drive_folder_url: str = "",
        delivery_failures: Sequence[str] = (),
        drive_delivered: bool = True,
        gmail_delivered: bool = True,
    ) -> JobHistory:
        timestamp = self._now()
        return self.repository.update(
            lambda history: mark_reported(
                history,
                entries,
                report_id=report_id,
                report_links=report_links,
                resume_links=resume_links,
                drive_folder_url=drive_folder_url,
                delivery_failures=delivery_failures,
                drive_delivered=drive_delivered,
                gmail_delivered=gmail_delivered,
                redaction_terms=self._redaction_terms,
                now=timestamp,
            )
        )

    def record_delivery_partial(
        self,
        entries: Sequence[ReportEntry],
        *,
        report_id: str,
        report_links: dict[str, str],
        resume_links: dict[str, dict[str, str]],
        drive_folder_url: str = "",
        delivery_failures: Sequence[str] = (),
        drive_delivered: bool = False,
        gmail_delivered: bool = False,
    ) -> JobHistory:
        timestamp = self._now()
        return self.repository.update(
            lambda history: mark_delivery_partial(
                history,
                entries,
                report_id=report_id,
                report_links=report_links,
                resume_links=resume_links,
                drive_folder_url=drive_folder_url,
                delivery_failures=delivery_failures,
                drive_delivered=drive_delivered,
                gmail_delivered=gmail_delivered,
                redaction_terms=self._redaction_terms,
                now=timestamp,
            )
        )

    def record_delivery_failure(
        self, jobs: Sequence[Job], failures: Sequence[str]
    ) -> JobHistory:
        timestamp = self._now()
        return self.repository.update(
            lambda history: record_delivery_failure(
                history,
                jobs,
                failures,
                redaction_terms=self._redaction_terms,
                now=timestamp,
            )
        )

    def record_run(
        self,
        run_record: RunRecord,
        *,
        history_skipped_count: int = 0,
        delivery_status: str = "not_attempted",
    ) -> JobHistory:
        timestamp = self._now()
        return self.repository.update(
            lambda history: append_run_record(
                history,
                run_record,
                history_skipped_count=history_skipped_count,
                delivery_status=delivery_status,
                retention_days=self.retention_days,
                redaction_terms=self._redaction_terms,
                now=timestamp,
            )
        )


def build_history_repository(settings: Any) -> JobHistoryRepository:
    """Select a history backend from validated settings.

    ``auto`` chooses GitHub when credentials/repository are available in live
    mode, and otherwise falls back to local JSON.  Mock mode is intentionally
    no-op unless ``JOB_HISTORY_BACKEND`` is explicitly set to ``local`` or
    ``github``, so the mock test suite remains order-independent.
    """
    backend_name = getattr(settings, "job_history_backend", "auto")
    if backend_name == "disabled":
        return JobHistoryRepository(NullHistoryBackend())
    if backend_name == "local":
        return JobHistoryRepository(
            LocalJsonHistoryBackend(getattr(settings, "job_history_path"))
        )
    if backend_name == "github":
        return JobHistoryRepository(_build_github_backend(settings))

    # auto
    if getattr(settings, "mock_mode", True):
        return JobHistoryRepository(NullHistoryBackend())
    github = _maybe_build_github_backend(settings)
    if github is not None:
        return JobHistoryRepository(github)
    return JobHistoryRepository(
        LocalJsonHistoryBackend(getattr(settings, "job_history_path"))
    )


def _github_token(settings: Any) -> str:
    secret = getattr(settings, "github_token", None)
    if secret is None:
        return ""
    return secret.get_secret_value().strip() if hasattr(secret, "get_secret_value") else str(secret).strip()


def _maybe_build_github_backend(settings: Any) -> GitHubContentsHistoryBackend | None:
    token = _github_token(settings)
    repository = str(getattr(settings, "github_repository", "") or "").strip()
    if not token or not repository:
        return None
    return _build_github_backend(settings)


def _build_github_backend(settings: Any) -> GitHubContentsHistoryBackend:
    token = _github_token(settings)
    repository = str(getattr(settings, "github_repository", "") or "").strip()
    if not token:
        raise HistoryPersistenceError(
            "GitHub job history requires GITHUB_TOKEN (or GH_TOKEN) with contents:write."
        )
    if not repository:
        raise HistoryPersistenceError(
            "GitHub job history requires GITHUB_REPOSITORY as 'owner/repo'."
        )
    return GitHubContentsHistoryBackend(
        token=token,
        repository=repository,
        path=str(getattr(settings, "github_history_path", "state/job_history.json")),
        branch=str(getattr(settings, "github_history_branch", "") or ""),
        api_url=str(getattr(settings, "github_api_url", "https://api.github.com")),
        max_retries=int(getattr(settings, "github_history_max_retries", 3)),
    )


def history_summary(
    history: JobHistory, *, include_errors: bool = True
) -> dict[str, Any]:
    """Return a compact, PII-free history summary for CLI/log output."""
    status_counts: dict[str, int] = {}
    for record in history.records:
        key = record.processing_status.value
        status_counts[key] = status_counts.get(key, 0) + 1
    last_run = history.runs[0] if history.runs else None
    last_run_summary: dict[str, Any] | None = None
    if last_run is not None:
        last_run_summary = last_run.model_dump(mode="json")
        errors = last_run_summary.get("errors") or []
        last_run_summary["error_count"] = len(errors) if isinstance(errors, list) else 0
        if not include_errors:
            last_run_summary.pop("errors", None)
    return {
        "schema_version": history.schema_version,
        "revision": history.revision,
        "updated_at": history.updated_at.isoformat(),
        "record_count": len(history.records),
        "reported_count": status_counts.get(JobProcessingStatus.REPORTED.value, 0),
        "status_counts": status_counts,
        "run_count": len(history.runs),
        "last_run": last_run_summary,
    }
