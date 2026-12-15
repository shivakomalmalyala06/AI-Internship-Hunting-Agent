"""Unit and integration tests for Phase 5 resume strategy, claim ledger, generation, and ATS validation."""

from __future__ import annotations

import zipfile
from pathlib import Path

from app.config.settings import load_settings
from app.database.models import (
    ClaimVerificationStatus,
    EligibilityOutcome,
    Job,
    JobAnalysisResult,
    JobMatch,
    ResumeClaim,
)
from app.resume.generator import build_resume_filenames, generate_resume_pair
from app.resume.parser import extract_resume_text
from app.resume.profile_store import build_profile_bundle_from_baseline
from app.resume.strategy import build_resume_plan, verify_claim_ledger
from app.resume.validator import validate_generated_resume_pair


def _sample_job() -> Job:
    return Job(
        job_id="job_deccan_1",
        fingerprint="fp_deccan",
        company="Deccan Cloud Systems",
        title="Java Backend Intern",
        location="Hyderabad",
        work_mode="Hybrid",
        description=(
            "Deccan Cloud Systems seeks a Java Backend Intern in Hyderabad. "
            "Required: Java, Spring Boot, REST APIs, MySQL, Kubernetes. "
            "Preferred: Spring Data JPA, Git."
        ),
        source_url="https://jobs.example.com/1",
        employer_url="https://careers.example.com/1",
        apply_url="https://careers.example.com/1/apply",
    )


def _sample_analysis() -> JobAnalysisResult:
    return JobAnalysisResult(
        job_id="job_deccan_1",
        required_skills=["Java", "Spring Boot", "REST APIs", "MySQL", "Kubernetes"],
        preferred_skills=["Spring Data JPA", "Git"],
        eligibility_decision=EligibilityOutcome.ELIGIBLE,
    )


def _sample_match() -> JobMatch:
    return JobMatch(
        job_id="job_deccan_1",
        score=85,
        eligibility=EligibilityOutcome.ELIGIBLE,
        matched_skills=["Java", "Spring Boot", "REST APIs", "MySQL", "Spring Data JPA", "Git"],
        gaps=["Kubernetes"],
        explanation="Strong Java/Spring Boot match; missing Kubernetes.",
    )


def test_resume_plan_prioritizes_skills_and_excludes_unconfirmed_job_skills() -> None:
    bundle = build_profile_bundle_from_baseline()
    plan = build_resume_plan(_sample_job(), _sample_match(), _sample_analysis(), bundle)

    all_skill_tokens = [s.lower() for items in plan.skill_groups.values() for s in items]
    assert "java" in all_skill_tokens
    assert "spring boot" in all_skill_tokens
    # Kubernetes was required by the job, NOT in candidate profile -> must NOT be added
    assert "kubernetes" not in all_skill_tokens
    assert not plan.removed_unsupported_claims


def test_claim_ledger_blocks_unsupported_claims_filler_and_completed_mind_os() -> None:
    bundle = build_profile_bundle_from_baseline()
    plan = build_resume_plan(_sample_job(), _sample_match(), _sample_analysis(), bundle)

    # Inject forbidden filler, unconfirmed skill, and fabricated achievement
    plan.claims.extend(
        [
            ResumeClaim(
                claim_id="bad_filler",
                section="summary",
                text="Passionate quick learner and team player.",
                support_source="self",
                support_fact_id="none",
            ),
            ResumeClaim(
                claim_id="bad_skill",
                section="achievements",
                text="Built production Kubernetes clusters at scale.",
                support_source="self",
                support_fact_id="none",
            ),
            ResumeClaim(
                claim_id="bad_mindos",
                section="projects",
                text="Completed Mind OS ahead of schedule.",
                support_source="self",
                support_fact_id="none",
            ),
        ]
    )

    audited = verify_claim_ledger(plan, bundle)
    removed_ids = {c.claim_id for c in audited.removed_unsupported_claims}
    assert {"bad_filler", "bad_skill", "bad_mindos"}.issubset(removed_ids)
    assert all(
        c.status == ClaimVerificationStatus.UNSUPPORTED_REMOVED
        for c in audited.removed_unsupported_claims
    )


def test_generate_and_validate_consistent_docx_and_pdf_pair(tmp_path: Path) -> None:
    bundle = build_profile_bundle_from_baseline()
    job = _sample_job()
    plan = build_resume_plan(job, _sample_match(), _sample_analysis(), bundle)

    docx_name, pdf_name = build_resume_filenames(job.company, job.title)
    assert docx_name == "Deccan_Cloud_Systems_Java_Backend_Intern_Shiva_Resume.docx"
    assert pdf_name == "Deccan_Cloud_Systems_Java_Backend_Intern_Shiva_Resume.pdf"

    artifact = generate_resume_pair(plan, tmp_path, formats=["pdf", "docx"])
    assert Path(artifact.docx_path_or_url).is_file()
    assert Path(artifact.pdf_path_or_url).is_file()

    # Check single-column ATS layout (no tables or text boxes) and metadata stored outside body
    with zipfile.ZipFile(artifact.docx_path_or_url, "r") as zf:
        core_xml = zf.read("docProps/core.xml").decode("utf-8")
        assert job.job_id in core_xml

    docx_text, _ = extract_resume_text(artifact.docx_path_or_url)
    pdf_text, _ = extract_resume_text(artifact.pdf_path_or_url)
    assert job.job_id not in docx_text
    assert job.job_id not in pdf_text
    assert "Mind OS (In Progress)" in docx_text
    assert "Mind OS (In Progress)" in pdf_text

    validation = validate_generated_resume_pair(plan, artifact, job, bundle)
    assert validation.passed is True
    assert validation.pdf_page_count in (1, 2)
    assert validation.token_overlap_ratio >= 0.85
    assert validation.missing_sections == []
    assert validation.unsupported_claims == []
    assert validation.filler_violations == []


def test_validator_flags_missing_sections_or_filler_if_tampered(tmp_path: Path) -> None:
    bundle = build_profile_bundle_from_baseline()
    job = _sample_job()
    plan = build_resume_plan(job, _sample_match(), _sample_analysis(), bundle)
    plan.summary = "Passionate hardworking developer targeting Kubernetes."
    plan.certification_achievement_lines = []  # Missing Certifications section

    artifact = generate_resume_pair(plan, tmp_path, formats=["pdf", "docx"])
    validation = validate_generated_resume_pair(plan, artifact, job, bundle)
    assert validation.passed is False
    assert any("CERTIFICATIONS" in s for s in validation.missing_sections)
    assert any("passionate" in f.lower() for f in validation.filler_violations)
    assert any("kubernetes" in u.lower() for u in validation.unsupported_claims)
