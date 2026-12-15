"""Unit tests for Phase 2 discovery queries, normalisation, deduplication, verification, and FirecrawlClient."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.config.settings import load_settings
from app.database.models import (
    DiscoveredJobRaw,
    Job,
    VerificationStatus,
    VerifiedPageResult,
)
from app.discovery.base import DiscoveryQuotaError
from app.discovery.firecrawl_client import DiscoveryAuthError, FirecrawlClient
from app.discovery.normalizer import (
    canonicalize_url,
    compute_job_fingerprint,
    normalize_and_deduplicate,
    normalize_location,
)
from app.discovery.queries import build_discovery_queries
from app.discovery.verifier import verify_jobs


def test_query_builder_respects_priority_and_budget() -> None:
    settings = load_settings(
        env_file=None,
        environ={
            "MOCK_MODE": "true",
            "MAX_FIRECRAWL_CALLS_PER_RUN": "12",
            "PREFERRED_LOCATIONS": "Hyderabad,Remote India,Bengaluru",
        },
    )
    queries = build_discovery_queries(settings)
    assert len(queries) == 3
    assert queries[0].location == "Hyderabad"
    assert "Java Developer Intern" in queries[0].query_text


def test_canonicalize_url_strips_tracking_and_preserves_job_id() -> None:
    raw = "HTTPS://Careers.Example.com/jobs/view/?id=42&utm_source=linkedin&ref=feed/"
    assert canonicalize_url(raw) == "https://careers.example.com/jobs/view?id=42"
    assert canonicalize_url("https://example.com/intern/") == "https://example.com/intern"


def test_normalize_location_and_fingerprint_stability() -> None:
    assert normalize_location("Bangalore") == "Bengaluru"
    assert normalize_location("Hyd") == "Hyderabad"
    assert normalize_location("Remote (India)") == "Remote India"

    fp1 = compute_job_fingerprint("Deccan Cloud Systems", "Java Backend Intern", "Hyderabad")
    fp2 = compute_job_fingerprint("Deccan Cloud Systems Pvt. Ltd.", "Java Backend Intern", "Hyd")
    assert fp1 == fp2


def test_deduplication_prefers_newer_posting_and_preserves_provenance() -> None:
    older = DiscoveredJobRaw(
        source_url="https://board1.example.com/job/1?utm_source=x",
        title="Java Backend Intern",
        company="Deccan Cloud Systems",
        location="Hyd",
        work_mode="Unknown",
        stipend_text="Not stated",
        employer_url="https://careers.example.com/deccan/1",
        raw_text="Java Backend Intern short text.",
        discovered_at=datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc),
    )
    newer = DiscoveredJobRaw(
        source_url="https://board2.example.org/job/1",
        title="Java Backend Intern",
        company="Deccan Cloud Systems Pvt Ltd",
        location="Hyderabad",
        work_mode="Hybrid",
        stipend_text="INR 20,000/month",
        employer_url="https://careers.example.com/deccan/1?ref=board2",
        raw_text="Java Backend Intern detailed description for 2028 batch.",
        discovered_at=datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc),
    )

    result = normalize_and_deduplicate([older, newer])
    assert len(result.jobs) == 1
    assert len(result.duplicate_records) == 1
    assert result.duplicate_records[0].status == VerificationStatus.DUPLICATE

    job = result.jobs[0]
    assert job.location == "Hyderabad"
    assert job.work_mode == "Hybrid"
    assert job.stipend_text == "INR 20,000/month"
    assert job.is_paid is True
    assert job.is_internship is True
    assert len(job.provenance) == 2
    assert job.provenance[0].source_url == "https://board2.example.org/job/1"
    assert job.provenance[1].source_url == "https://board1.example.com/job/1"


class _CountingFakeClient:
    def __init__(self, responses: dict[str, VerifiedPageResult]) -> None:
        self.responses = responses
        self.calls_used = 0
        self.visited_urls: list[str] = []

    def search_internships(self, roles, locations, limit=10):
        return []

    def verify_employer_page(self, url: str) -> VerifiedPageResult:
        self.calls_used += 1
        self.visited_urls.append(url)
        return self.responses[url]


def test_verify_jobs_classifies_all_states_and_caches_duplicate_urls() -> None:
    jobs = [
        Job(
            job_id="j1",
            fingerprint="fp1",
            company="Alpha",
            title="Java Intern",
            location="Hyderabad",
            description="Java internship",
            source_url="https://src.example.com/1",
            employer_url="https://careers.example.com/open",
            apply_url="https://careers.example.com/open/apply",
        ),
        Job(
            job_id="j2",
            fingerprint="fp2",
            company="Alpha",
            title="Java Intern Copy",
            location="Hyderabad",
            description="Java internship",
            source_url="https://src.example.com/2",
            employer_url="https://careers.example.com/open?utm_source=repeat",
            apply_url="https://careers.example.com/open/apply",
        ),
        Job(
            job_id="j3",
            fingerprint="fp3",
            company="Beta",
            title="Backend Intern",
            location="Bengaluru",
            description="Closed",
            source_url="https://src.example.com/3",
            employer_url="https://careers.example.com/closed",
            apply_url="https://careers.example.com/closed",
        ),
        Job(
            job_id="j4",
            fingerprint="fp4",
            company="Gamma",
            title="SDE Intern",
            location="Remote India",
            description="Blocked",
            source_url="https://src.example.com/4",
            employer_url="https://careers.example.com/blocked",
            apply_url="https://careers.example.com/blocked",
        ),
        Job(
            job_id="j5",
            fingerprint="fp5",
            company="Delta",
            title="Full-time Java Engineer",
            location="Pune",
            description="Full-time role",
            source_url="https://src.example.com/5",
            employer_url="https://careers.example.com/fulltime",
            apply_url="https://careers.example.com/fulltime",
        ),
    ]

    client = _CountingFakeClient(
        {
            "https://careers.example.com/open": VerifiedPageResult(
                url="https://careers.example.com/open",
                status=VerificationStatus.VERIFIED_OPEN,
                is_open=True,
                extracted_text="Java Developer Intern open for 2028 batch.",
                evidence="Open internship page",
                reason="Open",
            ),
            "https://careers.example.com/closed": VerifiedPageResult(
                url="https://careers.example.com/closed",
                status=VerificationStatus.CLOSED,
                is_open=False,
                extracted_text="Applications closed.",
                evidence="Closed notice",
                reason="Closed",
            ),
            "https://careers.example.com/blocked": VerifiedPageResult(
                url="https://careers.example.com/blocked",
                status=VerificationStatus.VERIFIED_OPEN,
                is_open=True,
                extracted_text="Please solve CAPTCHA to continue.",
                evidence="Gate detected",
                reason="Open",
            ),
            "https://careers.example.com/fulltime": VerifiedPageResult(
                url="https://careers.example.com/fulltime",
                status=VerificationStatus.VERIFIED_OPEN,
                is_open=True,
                extracted_text="Full-time Senior Engineer position.",
                evidence="Full-time only",
                reason="Open",
            ),
        }
    )

    batch = verify_jobs(jobs, client)
    assert len(batch.verified_open) == 2
    assert len(batch.closed) == 1
    assert len(batch.unverified) == 1
    assert len(batch.rejected) == 1
    # j1 and j2 share canonical URL -> only 1 verify call for both!
    assert client.calls_used == 4


def test_live_firecrawl_client_mocked_http_transport() -> None:
    def fake_http(url, payload, headers, timeout):
        assert headers["Authorization"] == "Bearer fc-live-test"
        if url.endswith("/search"):
            return 200, {
                "data": [
                    {
                        "url": "https://careers.example.com/java-intern",
                        "title": "Java Intern",
                        "markdown": "Java Spring Boot Internship in Hyderabad",
                        "metadata": {"ogSiteName": "Example Tech"},
                    }
                ]
            }
        if payload["url"].endswith("/blocked"):
            return 403, {"error": "Forbidden"}
        return 200, {
            "data": {
                "markdown": "Java Intern open for 2028 students.",
                "metadata": {"statusCode": 200},
            }
        }

    client = FirecrawlClient("fc-live-test", max_calls=5, http_post=fake_http)
    leads = client.search_internships(["Java Intern"], ["Hyderabad"], limit=5)
    assert len(leads) == 1
    assert leads[0].company == "Example Tech"
    assert leads[0].location == "Unknown"

    verified = client.verify_employer_page("https://careers.example.com/java-intern")
    assert verified.status == VerificationStatus.VERIFIED_OPEN

    blocked = client.verify_employer_page("https://careers.example.com/blocked")
    assert blocked.status == VerificationStatus.UNVERIFIED
    assert client.calls_used == 3


def test_live_firecrawl_client_handles_auth_and_quota_errors() -> None:
    client_401 = FirecrawlClient(
        "fc-bad",
        http_post=lambda u, p, h, t: (401, {"error": "Invalid key"}),
    )
    with pytest.raises(DiscoveryAuthError):
        client_401.search_internships(["Java"], ["Hyderabad"])

    client_429 = FirecrawlClient(
        "fc-limit",
        http_post=lambda u, p, h, t: (429, {"error": "Rate limit"}),
    )
    with pytest.raises(DiscoveryQuotaError):
        client_429.verify_employer_page("https://careers.example.com/1")
