"""Employer source verification with per-run URL caching and explicit status outcomes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.database.models import (
    Job,
    JobVerification,
    VerificationStatus,
    VerifiedPageResult,
)
from app.discovery.base import DiscoveryClient
from app.discovery.normalizer import canonicalize_url

_CLOSED_MARKERS: tuple[str, ...] = (
    "applications closed",
    "no longer accepting applications",
    "position has been filled",
    "job is closed",
    "this internship is closed",
    "expired listing",
)

_BLOCKED_MARKERS: tuple[str, ...] = (
    "captcha",
    "verify you are human",
    "sign in to view",
    "login required",
    "access denied",
    "cloudflare",
)


@dataclass
class VerificationBatchResult:
    """Categorized verification outcomes for a batch of normalized jobs."""

    verified_open: list[Job] = field(default_factory=list)
    closed: list[Job] = field(default_factory=list)
    unverified: list[Job] = field(default_factory=list)
    rejected: list[Job] = field(default_factory=list)
    verifications: list[JobVerification] = field(default_factory=list)


def _evaluate_page_result(job: Job, page: VerifiedPageResult) -> JobVerification:
    """Apply conservative verification checks to an employer page result."""
    combined_text = f"{page.extracted_text} {page.evidence}".lower()

    if page.status == VerificationStatus.UNVERIFIED or any(
        marker in combined_text for marker in _BLOCKED_MARKERS
    ):
        reason = page.reason or "Employer page blocked, gated, or inaccessible"
        if any(marker in combined_text for marker in _BLOCKED_MARKERS):
            reason = "Employer page gated by login, CAPTCHA, or access control (not bypassed)"
        return JobVerification(
            job_id=job.job_id,
            status=VerificationStatus.UNVERIFIED,
            checked_at=page.checked_at,
            evidence=page.evidence or "Page content could not be verified.",
            reason=reason,
        )

    if page.status == VerificationStatus.CLOSED or any(
        marker in combined_text for marker in _CLOSED_MARKERS
    ):
        return JobVerification(
            job_id=job.job_id,
            status=VerificationStatus.CLOSED,
            checked_at=page.checked_at,
            evidence=page.evidence or "Employer page indicates listing is closed.",
            reason=page.reason or "Applications closed on employer source",
        )

    if page.status == VerificationStatus.REJECTED:
        return JobVerification(
            job_id=job.job_id,
            status=VerificationStatus.REJECTED,
            checked_at=page.checked_at,
            evidence=page.evidence,
            reason=page.reason,
        )

    # Reject explicit non-internship full-time postings
    page_lower = page.extracted_text.lower()
    if page_lower and "intern" not in page_lower and (
        "full-time" in page_lower or "full time" in page_lower
    ):
        return JobVerification(
            job_id=job.job_id,
            status=VerificationStatus.REJECTED,
            checked_at=page.checked_at,
            evidence="Employer page describes a non-internship full-time role.",
            reason="Not an internship listing",
        )

    if page.status == VerificationStatus.VERIFIED_OPEN and page.is_open:
        return JobVerification(
            job_id=job.job_id,
            status=VerificationStatus.VERIFIED_OPEN,
            checked_at=page.checked_at,
            evidence=page.evidence or "Employer page confirms internship is open.",
            reason=page.reason or "Verified open on official employer page",
        )

    return JobVerification(
        job_id=job.job_id,
        status=VerificationStatus.UNVERIFIED,
        checked_at=datetime.now(timezone.utc),
        evidence=page.evidence or "Insufficient confirmation on employer page.",
        reason=page.reason or "Could not confirm open application status",
    )


def verify_jobs(
    jobs: list[Job],
    client: DiscoveryClient,
    *,
    url_cache: dict[str, VerifiedPageResult] | None = None,
) -> VerificationBatchResult:
    """Verify normalized jobs against official employer URLs with per-run caching."""
    cache = url_cache if url_cache is not None else {}
    batch = VerificationBatchResult()

    for job in jobs:
        target_url = canonicalize_url(job.employer_url) or canonicalize_url(job.apply_url) or job.source_url
        if not target_url:
            verification = JobVerification(
                job_id=job.job_id,
                status=VerificationStatus.UNVERIFIED,
                evidence="Missing employer and apply URL.",
                reason="No official employer URL available to verify",
            )
        else:
            if target_url in cache:
                page_result = cache[target_url]
            else:
                page_result = client.verify_employer_page(target_url)
                cache[target_url] = page_result
            verification = _evaluate_page_result(job, page_result)

        batch.verifications.append(verification)
        if verification.status == VerificationStatus.VERIFIED_OPEN:
            batch.verified_open.append(job)
        elif verification.status == VerificationStatus.CLOSED:
            batch.closed.append(job)
        elif verification.status == VerificationStatus.REJECTED:
            batch.rejected.append(job)
        else:
            batch.unverified.append(job)

    return batch
