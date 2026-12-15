"""Unit and integration tests for Phase 7 Resume Evolution."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.agent.runner import run_agent
from app.config.settings import load_settings
from app.database.models import (
    CandidateProfile,
    Job,
    JobAnalysisResult,
    JobSkillDemand,
    LearningProgress,
    LearningStatus,
    SkillProficiency,
    build_initial_candidate_profile,
)
from app.evolution.demand import (
    aggregate_skill_trends,
    build_job_skill_demand,
    classify_role_segment,
    dedupe_demand_records,
)
from app.evolution.gaps import (
    build_job_evolution_note,
    classify_candidate_status,
)
from app.evolution.progress import (
    apply_progress_updates,
    load_learning_progress,
    save_learning_progress,
)
from app.evolution.report import (
    build_resume_evolution_report,
    load_latest_evolution_report,
    render_evolution_markdown,
    write_evolution_report,
)
from app.evolution.skill_normalizer import (
    canonicalize_skill,
    display_skill,
    extract_skills_from_text,
    normalize_skill_list,
)
from app.main import main

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_JOBS = PROJECT_ROOT / "data" / "sample_jobs" / "sample_jobs.json"
NOW = datetime(2026, 12, 14, 7, 30, tzinfo=timezone.utc)


def _settings(tmp_path: Path, **overrides: str):
    environ = {
        "MOCK_MODE": "true",
        "GENERATED_OUTPUT_DIR": str(tmp_path / "generated"),
    }
    environ.update(overrides)
    return load_settings(env_file=tmp_path / "missing.env", environ=environ)


def _demand(
    job_id: str,
    company: str,
    title: str,
    required: list[str] | None = None,
    preferred: list[str] | None = None,
    *,
    mentioned: list[str] | None = None,
    location: str = "Hyderabad",
    analyzed_at: datetime | None = None,
) -> JobSkillDemand:
    return JobSkillDemand(
        job_id=job_id,
        company=company,
        role_title=title,
        role_segment=classify_role_segment(title),
        location=location,
        required_skills=list(required or []),
        preferred_skills=list(preferred or []),
        mentioned_skills=list(mentioned or []),
        analyzed_at=analyzed_at or NOW,
    )


def _make_job(
    job_id: str = "j1",
    *,
    title: str = "Java Backend Intern",
    description: str = "Required: Java, Spring Boot. Preferred: MySQL.",
) -> Job:
    return Job(
        job_id=job_id,
        fingerprint=f"fp_{job_id}",
        company="Synthetic Systems",
        title=title,
        location="Hyderabad",
        work_mode="Hybrid",
        description=description,
        source_url="https://jobs.example.com/1",
        employer_url="https://careers.example.com/synthetic",
        apply_url="https://careers.example.com/synthetic/apply",
        discovered_at=NOW,
    )


def _report_with_docker_gap(tmp_path: Path, progress: list[LearningProgress] | None = None):
    records = [
        _demand("j1", "Alpha Labs", "Java Backend Intern", ["Docker"], ["GraphQL"]),
        _demand("j2", "Beta Systems", "Java Backend Intern", ["Docker"], ["GraphQL"]),
        _demand("j3", "Gamma Cloud", "Full Stack Intern", ["Java"], []),
    ]
    return build_resume_evolution_report(
        records,
        build_initial_candidate_profile(),
        _settings(tmp_path),
        window_days=30,
        window_end=NOW,
        progress=progress,
    )


def test_skill_normalization_dedupes_aliases_without_javascript_false_positive() -> None:
    assert canonicalize_skill("ReactJS") == "react.js"
    assert canonicalize_skill("SpringBoot") == "spring boot"
    assert canonicalize_skill("JPA") == "spring data jpa"
    assert display_skill("react") == "React.js"
    assert normalize_skill_list(["Java", "java", "Spring Boot", "SpringBoot"]) == [
        "Java",
        "Spring Boot",
    ]

    found = extract_skills_from_text(
        "Required: Java, Spring Boot, MySQL, Docker and React. Preferred: Kafka."
    )
    assert found == ["Java", "Spring Boot", "MySQL", "Docker", "React.js", "Kafka"]
    assert "JavaScript" not in found


def test_duplicate_job_sources_do_not_inflate_demand() -> None:
    records = [
        _demand("j1", "Alpha Labs", "Java Backend Intern", ["Docker"]),
        _demand("j1", "Alpha Labs", "Java Backend Intern", ["Docker"]),
        _demand("j2", "Beta Systems", "Java Backend Intern", ["Docker"]),
    ]

    assert len(dedupe_demand_records(records)) == 2

    trends = aggregate_skill_trends(records, NOW - timedelta(days=30), NOW)
    docker = next(trend for trend in trends if trend.skill == "Docker")
    assert docker.count_unique_jobs == 2
    assert docker.mandatory_count == 2
    assert docker.count_unique_employers == 2


def test_rolling_window_excludes_old_demand(tmp_path: Path) -> None:
    records = [
        _demand(
            "old",
            "Old Corp",
            "Java Backend Intern",
            ["Kafka"],
            analyzed_at=NOW - timedelta(days=45),
        ),
        _demand(
            "new",
            "New Corp",
            "Java Backend Intern",
            ["Docker"],
            analyzed_at=NOW - timedelta(days=2),
        ),
    ]

    report = build_resume_evolution_report(
        records,
        build_initial_candidate_profile(),
        _settings(tmp_path),
        window_days=30,
        window_end=NOW,
    )

    assert report.sample_size_unique_jobs == 1
    assert report.window_start == NOW - timedelta(days=30)
    assert [trend.skill for trend in report.trends] == ["Docker"]


def test_mandatory_and_preferred_counts_are_separate() -> None:
    records = [
        _demand("j1", "Alpha Labs", "Java Backend Intern", ["Docker"], ["Kafka"]),
        _demand("j2", "Beta Systems", "Java Backend Intern", ["Spring Boot"], ["Docker"]),
    ]

    trends = aggregate_skill_trends(records, NOW - timedelta(days=30), NOW)
    docker = next(trend for trend in trends if trend.skill == "Docker")
    kafka = next(trend for trend in trends if trend.skill == "Kafka")

    assert docker.mandatory_count == 1
    assert docker.preferred_count == 1
    assert docker.requirement_job_count == 2
    assert kafka.mandatory_count == 0
    assert kafka.preferred_count == 1
    assert kafka.requirement_job_count == 1


def test_gap_map_uses_confirmed_profile_and_excludes_single_listing_skills(
    tmp_path: Path,
) -> None:
    profile = build_initial_candidate_profile()
    before = profile.model_dump_json()
    records = [
        _demand("j1", "Alpha Labs", "Java Backend Intern", ["Docker", "Kafka"], ["GraphQL"]),
        _demand("j2", "Beta Systems", "Java Backend Intern", ["Docker"], ["GraphQL"]),
        _demand("j3", "Gamma Cloud", "Java Backend Intern", ["Java"], []),
    ]

    report = build_resume_evolution_report(
        records,
        profile,
        _settings(tmp_path),
        window_days=30,
        window_end=NOW,
    )

    gap_skills = [gap.skill for gap in report.gaps]
    assert "Docker" in gap_skills
    assert "GraphQL" in gap_skills
    assert "Kafka" not in gap_skills  # appears in one job only
    assert "Java" not in gap_skills  # confirmed strong evidence
    assert "Spring Boot" not in gap_skills  # confirmed some exposure

    docker = next(gap for gap in report.gaps if gap.skill == "Docker")
    graphql = next(gap for gap in report.gaps if gap.skill == "GraphQL")
    assert docker.mandatory_count == 2
    assert graphql.mandatory_count == 0
    assert docker.priority_rank < graphql.priority_rank
    assert docker.priority_score >= graphql.priority_score
    assert "after you complete and confirm" in docker.resume_update_suggestion.lower()
    assert any("Kafka" in note for note in report.notes)

    # Resume Evolution must never mutate the candidate profile.
    assert profile.model_dump_json() == before


def test_candidate_status_classification_treats_learning_and_unconfirmed_as_gaps() -> None:
    profile = build_initial_candidate_profile()
    status, confirmed = classify_candidate_status(profile, "Spring Boot")
    assert status == SkillProficiency.SOME_EXPOSURE
    assert confirmed is True

    status, confirmed = classify_candidate_status(profile, "Docker")
    assert status == SkillProficiency.NOT_YET_DEMONSTRATED
    assert confirmed is False


def test_progress_updates_require_confirmation_and_flow_into_roadmap(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="user_confirmed_at"):
        apply_progress_updates(
            [],
            [LearningProgress(skill="Docker", status=LearningStatus.LEARNING)],
        )

    with pytest.raises(ValueError, match="evidence"):
        apply_progress_updates(
            [],
            [
                LearningProgress(
                    skill="Docker",
                    status=LearningStatus.IMPLEMENTED,
                    user_confirmed_at=NOW,
                )
            ],
        )

    update = LearningProgress(
        skill="Docker",
        status=LearningStatus.IMPLEMENTED,
        evidence="Added a Dockerfile and verified the Spring Boot service starts in a container.",
        user_confirmed_at=NOW,
    )
    merged = apply_progress_updates([], [update])
    saved_path = save_learning_progress(merged, tmp_path / "learning_progress.json")
    loaded = load_learning_progress(saved_path)

    assert len(loaded) == 1
    assert loaded[0].skill == "Docker"
    assert loaded[0].status == LearningStatus.IMPLEMENTED
    assert "Dockerfile" in loaded[0].evidence

    report = _report_with_docker_gap(tmp_path, progress=loaded)
    assert report.roadmap.steps[0].skill == "Docker"
    assert report.roadmap.steps[0].progress_status == LearningStatus.IMPLEMENTED
    assert any("user-confirmed" in note for note in report.notes)


def test_learning_progress_load_accepts_utf8_bom(tmp_path: Path) -> None:
    progress_file = tmp_path / "learning_progress.json"
    payload = json.dumps(
        [
            {
                "skill": "Docker",
                "status": "Learning",
                "user_confirmed_at": "2026-12-14T00:00:00Z",
            }
        ]
    )
    progress_file.write_bytes(b"\xef\xbb\xbf" + payload.encode("utf-8"))

    loaded = load_learning_progress(progress_file)
    assert len(loaded) == 1
    assert loaded[0].skill == "Docker"


def test_report_markdown_snapshot_and_artifacts_include_sample_and_safety(
    tmp_path: Path,
) -> None:
    report = _report_with_docker_gap(tmp_path)

    assert report.sample_size_unique_jobs == 3
    assert report.sample_size_unique_employers == 3
    assert "3 unique jobs / 3 employers" in report.snapshot
    assert "Do not add a gap skill" in report.snapshot
    assert "No resume changes were made" in report.snapshot

    markdown = render_evolution_markdown(report)
    for heading in (
        "## 1. Sample & Method",
        "## 2. Market Skill Trends",
        "## 3. Role-Specific Demand",
        "## 4. Demand by Location",
        "## 5. Candidate Gap Map",
        "## 6. Priority Learning Roadmap",
        "## 7. Progress Tracking",
        "## 8. Safety & Integrity Notes",
    ):
        assert heading in markdown
    assert "Docker" in markdown
    assert "estimate only" in markdown
    assert "never adds a newly demanded skill" in markdown
    assert report.candidate_skill_status["Java"] == SkillProficiency.STRONG_EVIDENCE
    assert report.candidate_skill_status["Docker"] == SkillProficiency.NOT_YET_DEMONSTRATED
    assert "STRONG_EVIDENCE" in markdown
    assert "NOT_YET_DEMONSTRATED (unconfirmed)" in markdown

    artifacts = write_evolution_report(report, tmp_path / "generated", run_id="run_test")
    assert Path(artifacts.markdown_path).is_file()
    assert Path(artifacts.json_path).is_file()
    payload = json.loads(Path(artifacts.json_path).read_text(encoding="utf-8"))
    assert payload["sample_size_unique_jobs"] == 3
    assert payload["gaps"][0]["skill"] == "Docker"


def test_previous_report_comparison_tracks_new_gaps_and_progress(tmp_path: Path) -> None:
    profile = build_initial_candidate_profile()
    settings = _settings(tmp_path)
    base_records = [
        _demand("j1", "Alpha Labs", "Java Backend Intern", ["Docker"]),
        _demand("j2", "Beta Systems", "Java Backend Intern", ["Docker"]),
    ]
    first = build_resume_evolution_report(
        base_records,
        profile,
        settings,
        window_days=30,
        window_end=NOW,
    )
    write_evolution_report(first, settings.generated_output_dir, run_id="first")
    loaded = load_latest_evolution_report(settings.generated_output_dir)
    assert loaded is not None
    assert loaded.report_id == first.report_id

    progress = [
        LearningProgress(
            skill="Docker",
            status=LearningStatus.IMPLEMENTED,
            evidence="Dockerfile added and verified.",
            user_confirmed_at=NOW,
        )
    ]
    second_records = [
        *base_records,
        _demand("j3", "Gamma Cloud", "Java Backend Intern", ["Kafka"]),
        _demand("j4", "Delta Works", "Java Backend Intern", ["Kafka"]),
    ]
    second = build_resume_evolution_report(
        second_records,
        profile,
        settings,
        window_days=30,
        window_end=NOW + timedelta(days=1),
        progress=progress,
        previous_report=loaded,
    )

    assert second.previous_report_id == first.report_id
    comparison = " ".join(second.progress_since_previous)
    assert "New recurring gaps: Kafka" in comparison
    assert "Docker: newly recorded as Implemented" in comparison
    assert "Comparison with previous report" in render_evolution_markdown(second)


def test_no_evidence_report_makes_no_trend_claims(tmp_path: Path) -> None:
    report = build_resume_evolution_report(
        [],
        build_initial_candidate_profile(),
        _settings(tmp_path),
        window_end=NOW,
    )

    assert report.sample_size_unique_jobs == 0
    assert report.trends == []
    assert report.gaps == []
    assert "no market-trend claims" in report.snapshot.lower()
    assert "No recurring gaps" in report.roadmap.direction_note


def test_role_segmentation_uses_title_before_description() -> None:
    assert classify_role_segment("Java Backend Intern", "Spring Boot and React") == "Java Backend"
    assert classify_role_segment("Full Stack Intern (Java + React)") == "Full Stack"
    assert classify_role_segment("Spring Boot Intern") == "Spring Boot"
    assert (
        classify_role_segment("Software Engineer Intern", "Spring Boot preferred")
        == "SDE / Software Engineer"
    )
    assert classify_role_segment("Backend Engineering Intern", "Java required") == "Java Backend"
    assert (
        classify_role_segment("Backend Engineering Intern", "Spring Boot, Java preferred")
        == "Java Backend"
    )
    assert classify_role_segment("Marketing Intern") == "Other Software"


def test_build_job_skill_demand_keeps_analysis_lists_separate_from_mentions() -> None:
    job = _make_job(
        description=(
            "Java backend role. Docker and Kafka appear in the platform description. "
            "Preferred: MySQL."
        )
    )
    analysis = JobAnalysisResult(
        job_id="j1",
        required_skills=["Java", "Spring Boot"],
        preferred_skills=["MySQL"],
    )

    demand = build_job_skill_demand(job, analysis)

    assert demand.required_skills == ["Java", "Spring Boot"]
    assert demand.preferred_skills == ["MySQL"]
    assert "Docker" in demand.mentioned_skills
    assert "Kafka" in demand.mentioned_skills
    assert demand.role_segment == "Java Backend"


def test_job_evolution_note_only_mentions_relevant_gap(tmp_path: Path) -> None:
    report = _report_with_docker_gap(tmp_path)

    with_docker = JobAnalysisResult(job_id="j1", required_skills=["Docker"])
    note = build_job_evolution_note(report, with_docker)
    assert "Docker" in note
    assert "Do not add it to this resume" in note

    without_gap = JobAnalysisResult(job_id="j2", required_skills=["Java"])
    assert build_job_evolution_note(report, without_gap) == ""


def test_end_to_end_runner_generates_resume_evolution_report(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    record = run_agent(settings, sample_jobs_path=SAMPLE_JOBS)

    assert record.counts["recommended"] == 3
    assert record.counts["evolution_trends"] > 0
    # Docker appears in only one verified mock job, so it must not become a gap.
    assert record.counts["evolution_gaps"] == 0

    evolution_dir = tmp_path / "generated" / "Resume-Evolution"
    markdown_files = list(evolution_dir.glob("*.md"))
    json_files = list(evolution_dir.glob("*.json"))
    assert len(markdown_files) == 1
    assert len(json_files) == 1

    html_files = list((tmp_path / "generated" / "Reports").rglob("*.html"))
    html = html_files[0].read_text(encoding="utf-8")
    assert "Resume Evolution Snapshot" in html
    assert "No recurring unconfirmed skill gaps" in html


def test_cli_learning_progress_file_requires_explicit_confirmation(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    progress_file = tmp_path / "updates.json"
    progress_file.write_text(
        json.dumps(
            [
                {
                    "skill": "Docker",
                    "status": "Learning",
                    "user_confirmed_at": "2026-12-14T00:00:00Z",
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LEARNING_PROGRESS_PATH", str(tmp_path / "stored_progress.json"))

    exit_code = main(
        ["--learning-progress-file", str(progress_file), "--env-file", "nonexistent.env"]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["progress_count"] == 1

    stored = json.loads((tmp_path / "stored_progress.json").read_text(encoding="utf-8"))
    assert stored[0]["skill"] == "Docker"

    progress_file.write_text(
        json.dumps([{"skill": "Docker", "status": "Learning"}]),
        encoding="utf-8",
    )
    exit_code = main(
        ["--learning-progress-file", str(progress_file), "--env-file", "nonexistent.env"]
    )
    assert exit_code == 4
