"""Unit tests for MockFirecrawlClient and MockGeminiClient."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.database.models import (
    EligibilityOutcome,
    Job,
    VerificationStatus,
    build_initial_candidate_profile,
)
from app.discovery.base import DiscoveryQuotaError
from app.discovery.mock_firecrawl import MockFirecrawlClient
from app.intelligence.base import IntelligenceQuotaError
from app.intelligence.mock_gemini import MockGeminiClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_JOBS = PROJECT_ROOT / "data" / "sample_jobs" / "sample_jobs.json"


def test_mock_firecrawl_searches_and_verifies_without_api_key() -> None:
    client = MockFirecrawlClient(sample_jobs_path=SAMPLE_JOBS, max_calls=10)
    leads = client.search_internships(
        roles=["Java Backend Intern", "Full Stack Intern"],
        locations=["Hyderabad", "Remote India"],
        limit=10,
    )
    assert len(leads) == 6
    assert client.calls_used == 1

    open_check = client.verify_employer_page(leads[0].employer_url)
    assert open_check.status == VerificationStatus.VERIFIED_OPEN
    assert open_check.is_open is True

    closed_check = client.verify_employer_page(leads[4].employer_url)
    assert closed_check.status == VerificationStatus.CLOSED
    assert closed_check.is_open is False

    gated_check = client.verify_employer_page(leads[5].employer_url)
    assert gated_check.status == VerificationStatus.UNVERIFIED
    assert gated_check.is_open is False

    unknown_check = client.verify_employer_page("https://careers.example.com/unknown")
    assert unknown_check.status == VerificationStatus.UNVERIFIED


def test_mock_firecrawl_enforces_quota_budget() -> None:
    client = MockFirecrawlClient(sample_jobs_path=SAMPLE_JOBS, max_calls=1)
    client.search_internships(roles=["Java"], locations=["Hyderabad"])
    with pytest.raises(DiscoveryQuotaError):
        client.verify_employer_page("https://careers.example.com/deccan-cloud/java-backend-intern")


def test_mock_gemini_analyzes_eligible_and_ineligible_jobs() -> None:
    profile = build_initial_candidate_profile()
    gemini = MockGeminiClient(max_calls=5)

    eligible_job = Job(
        job_id="job_open",
        fingerprint="fp1",
        company="Deccan Cloud Systems",
        title="Java Backend Intern",
        location="Hyderabad",
        description=(
            "Required: Java, Spring Boot, REST APIs, MySQL. Preferred: Git. "
            "B.Tech CSE 2028 batch eligible, CGPA >= 7.0."
        ),
        source_url="https://jobs.example.com/1",
        employer_url="https://careers.example.com/1",
        apply_url="https://careers.example.com/1/apply",
    )
    res_open = gemini.analyze_job(eligible_job, profile)
    assert res_open.eligibility_decision == EligibilityOutcome.ELIGIBLE
    assert "Java" in res_open.required_skills
    assert "Spring Boot" in res_open.required_skills
    assert res_open.min_cgpa == 7.0

    ineligible_job = Job(
        job_id="job_closed",
        fingerprint="fp2",
        company="Legacy Systems Corp",
        title="Associate Java Engineer",
        location="Pune",
        description="2025 graduates only. Requires Kubernetes. Applications closed.",
        source_url="https://jobs.example.com/2",
        employer_url="https://careers.example.com/2",
        apply_url="https://careers.example.com/2/apply",
    )
    res_closed = gemini.analyze_job(ineligible_job, profile)
    assert res_closed.eligibility_decision == EligibilityOutcome.INELIGIBLE


def test_mock_gemini_raises_on_simulated_quota_error() -> None:
    profile = build_initial_candidate_profile()
    gemini = MockGeminiClient(simulate_quota_error=True)
    job = Job(
        job_id="job_x",
        fingerprint="fpx",
        company="Test",
        title="Intern",
        location="Hyderabad",
        description="Java",
        source_url="https://example.com",
        employer_url="https://example.com",
        apply_url="https://example.com",
    )
    with pytest.raises(IntelligenceQuotaError):
        gemini.analyze_job(job, profile)
