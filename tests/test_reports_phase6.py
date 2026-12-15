"""Unit and integration tests for Phase 6 application guides and HTML/PDF reports."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from app.agent.runner import run_agent
from app.application.guide import (
    build_application_guide,
    extract_deadline,
    write_application_guide_markdown,
)
from app.config.settings import load_settings
from app.database.models import (
    EligibilityOutcome,
    Job,
    JobAnalysisResult,
    JobMatch,
    JobVerification,
    ReportEntry,
    ResumeArtifact,
    RunRecord,
    VerificationStatus,
)
from app.reports.report_builder import generate_report_artifacts
from app.resume.parser import extract_resume_text


def _make_entry(
    *,
    job_id: str = "j1",
    company: str = "Deccan Cloud Systems",
    title: str = "Java Backend Intern",
    apply_url: str = "https://careers.example.com/deccan/apply",
    description: str = "Java Spring Boot intern in Hyderabad. Apply by 31 Dec 2026.",
) -> ReportEntry:
    now = datetime(2026, 12, 14, 7, 30, tzinfo=timezone.utc)
    job = Job(
        job_id=job_id,
        fingerprint=f"fp_{job_id}",
        company=company,
        title=title,
        location="Hyderabad",
        work_mode="Hybrid",
        description=description,
        source_url="https://jobs.example.com/1",
        employer_url="https://careers.example.com/deccan",
        apply_url=apply_url,
        stipend_text="INR 20,000/month",
        is_paid=True,
        duration_text="6 months",
        discovered_at=now,
    )
    ver = JobVerification(
        job_id=job_id,
        status=VerificationStatus.VERIFIED_OPEN,
        checked_at=now,
        evidence="Open on careers page",
        reason="Verified open",
    )
    ana = JobAnalysisResult(
        job_id=job_id,
        required_skills=["Java", "Spring Boot"],
        preferred_skills=["MySQL"],
        education_requirements="B.Tech CSE",
        graduation_year_requirement="2028",
        min_cgpa=7.0,
        eligibility_decision=EligibilityOutcome.ELIGIBLE,
    )
    match = JobMatch(
        job_id=job_id,
        score=90,
        eligibility=EligibilityOutcome.ELIGIBLE,
        matched_skills=["Java", "Spring Boot", "MySQL"],
        gaps=[],
        uncertainties=[],
        explanation="Strong Java/Spring Boot alignment. Score never implies selection probability.",
    )
    artifact = ResumeArtifact(
        job_id=job_id,
        pdf_path_or_url="generated/Tailored-Resumes/Deccan/Deccan_Resume.pdf",
        docx_path_or_url="generated/Tailored-Resumes/Deccan/Deccan_Resume.docx",
        version="1.0.0",
        validation_status="PASSED",
        created_at=now,
    )
    guide = build_application_guide(job, ver, ana, artifact)
    return ReportEntry(
        job=job,
        verification=ver,
        analysis=ana,
        match=match,
        artifact=artifact,
        guide=guide,
        evolution_note="Spring Boot appears in 3/3 verified backend internships.",
    )


def test_application_guide_extracts_deadline_and_flags_indirect_route(tmp_path: Path) -> None:
    assert extract_deadline("Apply by 31 Dec 2026.") == "31 Dec 2026"
    assert extract_deadline("No closing date listed.") == "Not stated"

    entry = _make_entry(
        apply_url="https://jobs.example.com/1",
        description="Java Spring Boot intern. No deadline mentioned.",
    )
    guide = entry.guide
    assert guide.deadline == "Not stated"
    assert "Manual user approval only" in guide.submission_policy
    assert any("deadline" in u.lower() for u in guide.uncertainties)
    assert any("direct application url" in u.lower() for u in guide.uncertainties)
    assert len(guide.ordered_steps) >= 4

    md_path = write_application_guide_markdown(guide, tmp_path)
    assert md_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    assert "Manual user approval only" in md_text
    assert guide.official_employer_url in md_text


def test_partial_report_includes_all_fields_escapes_html_and_generates_pdf(tmp_path: Path) -> None:
    entry = _make_entry(company="Deccan <script>alert(1)</script> Cloud")
    run_record = RunRecord(
        run_id="run_test_partial",
        started_at=datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc),
        completed_at=datetime(2026, 12, 14, 2, 1, tzinfo=timezone.utc),
        counts={"discovered": 4, "deduplicated": 4, "verified": 1, "rejected": 3, "recommended": 1},
        errors=[],
        quota_status="ok",
    )

    report = generate_report_artifacts(
        run_record,
        [entry],
        tmp_path,
        weekday="Monday",
        evolution_summary="Java and Spring Boot remain top recurring skills.",
    )
    assert report.is_partial_run is True
    assert report.is_no_match_run is False
    assert Path(report.html_path).is_file()
    assert Path(report.pdf_path).is_file()

    assert "<script>alert(1)</script>" not in report.html_content
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in report.html_content
    assert "Partial Run Notice" in report.html_content
    assert "31 Dec 2026" in report.html_content
    assert "INR 20,000/month" in report.html_content
    assert "Deccan_Resume.pdf" in report.html_content
    assert "Resume Evolution Snapshot" in report.html_content

    pdf_text, _ = extract_resume_text(report.pdf_path)
    assert "Partial Run Notice" in pdf_text
    assert "90/100" in pdf_text


def test_no_match_report_explains_counts_and_reasons_without_fabrication(tmp_path: Path) -> None:
    run_record = RunRecord(
        run_id="run_test_empty",
        started_at=datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc),
        completed_at=datetime(2026, 12, 16, 2, 1, tzinfo=timezone.utc),
        counts={"discovered": 5, "deduplicated": 4, "verified": 1, "rejected": 4, "recommended": 0},
        errors=[],
        quota_status="ok",
    )

    report = generate_report_artifacts(
        run_record,
        [],
        tmp_path,
        weekday="Wednesday",
        rejection_reasons=["CLOSED: Applications closed", "2025 batch only"],
    )
    assert report.is_no_match_run is True
    assert report.recommended_count == 0
    assert "No-Match Report" in report.html_content
    assert "2025 batch only" in report.html_content

    pdf_text, _ = extract_resume_text(report.pdf_path)
    assert "No-Match Report" in pdf_text


def test_end_to_end_runner_generates_guides_and_reports(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    sample_file = project_root / "data" / "sample_jobs" / "sample_jobs.json"
    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "MOCK_MODE": "true",
            "GENERATED_OUTPUT_DIR": str(tmp_path / "generated"),
        },
    )
    record = run_agent(settings, sample_jobs_path=sample_file)
    assert record.counts["recommended"] == 3

    guides = list((tmp_path / "generated" / "Application-Guides").rglob("Application_Guide.md"))
    reports_html = list((tmp_path / "generated" / "Reports").rglob("*.html"))
    reports_pdf = list((tmp_path / "generated" / "Reports").rglob("*.pdf"))
    assert len(guides) == 3
    assert len(reports_html) == 1
    assert len(reports_pdf) == 1
