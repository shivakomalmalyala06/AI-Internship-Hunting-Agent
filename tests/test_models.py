"""Unit tests for data models, candidate baseline, fixtures, and JSON schemas."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.database.models import (
    DiscoveredJobRaw,
    EligibilityOutcome,
    JobMatch,
    ProjectStatus,
    ScoreBreakdown,
    build_initial_candidate_profile,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_initial_candidate_profile_matches_prd_without_pii() -> None:
    profile = build_initial_candidate_profile()
    assert profile.name == "Shiva Komal"
    assert any(ed.expected_graduation_year == 2028 for ed in profile.education)

    mind_os = next(p for p in profile.projects if p.name == "Mind OS")
    assert mind_os.status == ProjectStatus.IN_PROGRESS

    slot_easy = next(p for p in profile.projects if p.name == "SlotEasy")
    assert slot_easy.status == ProjectStatus.COMPLETED

    serialized = profile.model_dump_json()
    assert "@" not in serialized  # No email PII
    assert not re.search(r"\b\d{10}\b", serialized)  # No 10-digit phone PII


def test_job_match_enforces_score_breakdown_sum() -> None:
    breakdown = ScoreBreakdown(
        technical_skill_match=30,
        academic_eligibility=20,
        project_relevance=16,
        experience_practical_exposure=8,
        location_availability=10,
        preferred_qualifications=4,
    )
    match = JobMatch(
        job_id="job_1",
        score=88,
        eligibility=EligibilityOutcome.ELIGIBLE,
        breakdown=breakdown,
        matched_skills=["Java", "Spring Boot"],
        gaps=[],
        uncertainties=[],
        explanation="Strong Java/Spring Boot alignment.",
    )
    assert match.score == 88

    with pytest.raises(ValueError, match="score must equal sum"):
        JobMatch(
            job_id="job_1",
            score=50,
            eligibility=EligibilityOutcome.ELIGIBLE,
            breakdown=breakdown,
            explanation="Mismatched total.",
        )


def test_sample_jobs_fixture_is_valid_and_synthetic() -> None:
    sample_path = PROJECT_ROOT / "data" / "sample_jobs" / "sample_jobs.json"
    raw_list = json.loads(sample_path.read_text(encoding="utf-8"))
    assert len(raw_list) >= 3
    parsed = [DiscoveredJobRaw.model_validate(item) for item in raw_list]
    assert all(
        ("example.com" in item.source_url or "example.org" in item.source_url)
        for item in parsed
    )


def test_json_schemas_are_valid_json() -> None:
    schemas_dir = PROJECT_ROOT / "data" / "schemas"
    schema_files = list(schemas_dir.glob("*.schema.json"))
    assert len(schema_files) == 4
    for schema_file in schema_files:
        parsed = json.loads(schema_file.read_text(encoding="utf-8"))
        assert "$schema" in parsed
        assert "properties" in parsed
