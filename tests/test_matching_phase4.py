"""Unit and integration tests for Phase 4 deterministic filtering, scoring, and GeminiClient."""

from __future__ import annotations

import json

import pytest

from app.config.settings import ScoringWeights, load_settings
from app.database.models import (
    EligibilityOutcome,
    Job,
    JobAnalysisResult,
    build_initial_candidate_profile,
)
from app.intelligence.base import IntelligenceQuotaError
from app.intelligence.gemini_client import (
    GeminiClient,
    IntelligenceAuthError,
    build_job_analysis_prompt,
)
from app.matching.filters import evaluate_deterministic_filters, filter_jobs
from app.matching.scorer import rank_matches, score_job_match


def _make_job(
    *,
    job_id: str = "j1",
    title: str = "Java Backend Intern",
    company: str = "Deccan Cloud Systems",
    location: str = "Hyderabad",
    description: str = "Java Spring Boot REST APIs MySQL internship for 2028 batch, CGPA >= 7.0.",
    is_internship: bool | None = True,
    is_paid: bool | None = True,
) -> Job:
    return Job(
        job_id=job_id,
        fingerprint=f"fp_{job_id}",
        company=company,
        title=title,
        location=location,
        description=description,
        source_url="https://jobs.example.com/1",
        employer_url="https://careers.example.com/1",
        apply_url="https://careers.example.com/1/apply",
        is_internship=is_internship,
        is_paid=is_paid,
    )


def test_deterministic_filters_reject_hard_mismatches() -> None:
    settings = load_settings(env_file=None, environ={"MOCK_MODE": "true"})
    profile = build_initial_candidate_profile()

    good_job = _make_job(job_id="good")
    wrong_batch = _make_job(
        job_id="wrong_batch",
        description="Java Intern for 2025 batch only. Paid internship.",
    )
    high_cgpa = _make_job(
        job_id="high_cgpa",
        description="Java Intern 2028 batch, minimum CGPA 8.5 required.",
    )
    non_intern = _make_job(
        job_id="non_intern",
        title="Software Engineer",
        description="Full-time role requiring 2 years experience in Java.",
        is_internship=False,
    )
    unrelated = _make_job(
        job_id="unrelated",
        title="Digital Marketing Intern",
        description="Social media campaigns and SEO.",
    )

    shortlisted, decisions = filter_jobs(
        [good_job, wrong_batch, high_cgpa, non_intern, unrelated],
        settings,
        profile,
    )
    assert [j.job_id for j in shortlisted] == ["good"]
    by_id = {d.job_id: d for d in decisions}
    assert any("2028" in r for r in by_id["wrong_batch"].reasons)
    assert any("CGPA" in r for r in by_id["high_cgpa"].reasons)
    assert any("not an internship" in r.lower() for r in by_id["non_intern"].reasons)
    assert by_id["unrelated"].passed is False


def test_deterministic_filters_respect_unpaid_preference() -> None:
    profile = build_initial_candidate_profile()
    unpaid_job = _make_job(job_id="unpaid", is_paid=False)

    allow_unpaid = load_settings(
        env_file=None,
        environ={"MOCK_MODE": "true", "INCLUDE_UNPAID_IF_LABELLED": "true"},
    )
    dec_allow = evaluate_deterministic_filters(unpaid_job, allow_unpaid, profile)
    assert dec_allow.passed is True
    assert any("Unpaid" in w for w in dec_allow.warnings)

    exclude_unpaid = load_settings(
        env_file=None,
        environ={"MOCK_MODE": "true", "INCLUDE_UNPAID_IF_LABELLED": "false"},
    )
    dec_exclude = evaluate_deterministic_filters(unpaid_job, exclude_unpaid, profile)
    assert dec_exclude.passed is False


def test_fit_scorer_explains_partial_match_and_never_infers_unknowns() -> None:
    settings = load_settings(env_file=None, environ={"MOCK_MODE": "true"})
    profile = build_initial_candidate_profile()
    job = _make_job(location="Bengaluru")

    analysis = JobAnalysisResult(
        job_id=job.job_id,
        required_skills=["Java", "Spring Boot", "Docker"],
        preferred_skills=["MySQL", "Kubernetes"],
        graduation_year_requirement="Not specified",
        min_cgpa=None,
        eligibility_decision=EligibilityOutcome.PARTIAL_UNCERTAIN,
        uncertainties=["Graduation year not stated"],
    )

    match = score_job_match(job, analysis, profile, settings)
    assert match.is_recommended is True
    assert match.eligibility == EligibilityOutcome.PARTIAL_UNCERTAIN
    assert "Docker" in match.gaps
    assert "Java" in match.matched_skills
    assert "Mind OS (In Progress" in match.explanation
    assert "never implies selection probability" in match.explanation.lower()
    assert match.breakdown is not None
    assert match.score == match.breakdown.total
    assert match.breakdown.academic_eligibility < 20


def test_hard_eligibility_failure_overrides_high_skill_score() -> None:
    settings = load_settings(env_file=None, environ={"MOCK_MODE": "true"})
    profile = build_initial_candidate_profile()

    # Job aligns 100% on skills and location, but restricts to 2025 graduates only
    job = _make_job(
        job_id="mismatch",
        location="Hyderabad",
        description="Java, Spring Boot, REST APIs, MySQL. 2025 graduates only.",
    )
    analysis = JobAnalysisResult(
        job_id=job.job_id,
        required_skills=["Java", "Spring Boot", "REST APIs", "MySQL"],
        eligibility_decision=EligibilityOutcome.INELIGIBLE,
        evidence=["Requires 2025 graduation batch"],
    )

    match = score_job_match(job, analysis, profile, settings)
    assert match.eligibility == EligibilityOutcome.INELIGIBLE
    assert match.is_recommended is False
    assert match.breakdown is not None
    assert match.breakdown.academic_eligibility == 0
    assert "HARD ELIGIBILITY FAILURE" in match.explanation
    assert rank_matches([match], limit=4) == []


def test_scoring_weights_must_sum_to_100() -> None:
    with pytest.raises(ValueError, match="sum to 100"):
        ScoringWeights(technical_skill_match=50)


def test_live_gemini_client_mocked_rest_and_minimum_pii_prompt() -> None:
    profile = build_initial_candidate_profile()
    job = _make_job(job_id="gem_1")

    prompt = build_job_analysis_prompt(job, profile)
    assert "Shiva Komal" not in prompt  # Minimum non-PII profile omits personal name/contact
    assert "Spring Boot" in prompt

    def fake_post(url, payload, headers, timeout):
        assert headers["x-goog-api-key"] == "AIzaFakeLiveKey"
        assert "gemini-2.5-flash" in url
        return 200, {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "job_id": "gem_1",
                                        "required_skills": ["Java", "Spring Boot"],
                                        "preferred_skills": ["MySQL"],
                                        "education_requirements": "B.Tech CSE",
                                        "graduation_year_requirement": "2028",
                                        "min_cgpa": 7.0,
                                        "location_restrictions": "Hyderabad",
                                        "duration": "6 months",
                                        "stipend": "INR 20,000/month",
                                        "responsibilities": ["Build Spring Boot REST APIs"],
                                        "eligibility_decision": "ELIGIBLE",
                                        "evidence": ["Matches 2028 graduation and CGPA 7.87"],
                                        "uncertainties": [],
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }

    client = GeminiClient("AIzaFakeLiveKey", max_calls=3, http_post=fake_post)
    result = client.analyze_job(job, profile)
    assert result.job_id == "gem_1"
    assert result.eligibility_decision == EligibilityOutcome.ELIGIBLE
    assert client.calls_used == 1


def test_live_gemini_client_handles_auth_and_quota_errors() -> None:
    profile = build_initial_candidate_profile()
    job = _make_job(job_id="gem_err")

    auth_client = GeminiClient(
        "AIzaBadKey",
        http_post=lambda u, p, h, t: (401, {"error": "Unauthorized"}),
    )
    with pytest.raises(IntelligenceAuthError):
        auth_client.analyze_job(job, profile)

    quota_client = GeminiClient(
        "AIzaRateLimited",
        http_post=lambda u, p, h, t: (429, {"error": "Quota exceeded"}),
    )
    with pytest.raises(IntelligenceQuotaError):
        quota_client.analyze_job(job, profile)
