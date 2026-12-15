"""Core Pydantic data models and candidate baseline (PRD Sections 2, 5, 9, 11)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class VerificationStatus(str, Enum):
    VERIFIED_OPEN = "VERIFIED_OPEN"
    CLOSED = "CLOSED"
    UNVERIFIED = "UNVERIFIED"
    DUPLICATE = "DUPLICATE"
    REJECTED = "REJECTED"


class EligibilityOutcome(str, Enum):
    ELIGIBLE = "ELIGIBLE"
    PARTIAL_UNCERTAIN = "PARTIAL_UNCERTAIN"
    INELIGIBLE = "INELIGIBLE"


class ApplicationStatus(str, Enum):
    NEW = "NEW"
    REVIEWED = "REVIEWED"
    APPLIED = "APPLIED"
    INTERVIEW = "INTERVIEW"
    REJECTED = "REJECTED"
    ARCHIVED = "ARCHIVED"


class SkillProficiency(str, Enum):
    STRONG_EVIDENCE = "STRONG_EVIDENCE"
    SOME_EXPOSURE = "SOME_EXPOSURE"
    LEARNING = "LEARNING"
    NOT_YET_DEMONSTRATED = "NOT_YET_DEMONSTRATED"


class ProjectStatus(str, Enum):
    COMPLETED = "COMPLETED"
    TESTED = "TESTED"
    IN_PROGRESS = "IN_PROGRESS"
    PLANNED = "PLANNED"


class LearningStatus(str, Enum):
    NOT_STARTED = "Not Started"
    LEARNING = "Learning"
    PRACTISED = "Practised"
    IMPLEMENTED = "Implemented"
    DEMONSTRATED = "Demonstrated"


class ConfirmationStatus(str, Enum):
    CONFIRMED = "CONFIRMED"
    EXTRACTED_UNCONFIRMED = "EXTRACTED_UNCONFIRMED"
    AMBIGUOUS_NEEDS_REVIEW = "AMBIGUOUS_NEEDS_REVIEW"
    USER_CORRECTED = "USER_CORRECTED"


class ProfileFactRecord(BaseModel):
    """Traces an extracted or baseline candidate fact to its source and review state."""

    model_config = ConfigDict(extra="forbid")

    fact_id: str
    category: str
    text: str
    source_file: str
    source_passage: str
    confirmation_status: ConfirmationStatus = ConfirmationStatus.EXTRACTED_UNCONFIRMED
    ambiguity_reason: str = ""
    corrected_by_user: bool = False
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class UserProfileCorrection(BaseModel):
    """Explicit user correction or confirmation applied to a profile fact or skill."""

    model_config = ConfigDict(extra="forbid")

    target_id: str
    action: str = "confirm"  # confirm | update_text | set_proficiency | set_project_status
    new_value: str = ""
    note: str = ""
    confirmed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ParsedResumeResult(BaseModel):
    """Structured output of parsing a local PDF/DOCX/text master resume."""

    model_config = ConfigDict(extra="forbid")

    source_file: str
    file_format: str
    candidate_name: str
    headline: str = ""
    sections: dict[str, list[str]] = Field(default_factory=dict)
    facts: list[ProfileFactRecord] = Field(default_factory=list)
    ambiguous_facts: list[ProfileFactRecord] = Field(default_factory=list)
    pii_lines_detected: int = 0
    extracted_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class EducationFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    degree: str
    institution: str
    period: str
    cgpa: float | None = Field(default=None, ge=0.0, le=10.0)
    expected_graduation_year: int | None = None
    status: str
    source: str


class ProjectFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    summary: str
    technologies: list[str]
    status: ProjectStatus
    verified_features: list[str] = Field(default_factory=list)
    source: str


class SkillEvidence(BaseModel):
    """PRD Section 11: SkillEvidence entity."""

    model_config = ConfigDict(extra="forbid")

    skill: str
    category: str
    proficiency: SkillProficiency = SkillProficiency.SOME_EXPOSURE
    status: str = "confirmed"
    evidence: str
    source: str
    confirmed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class CandidateProfile(BaseModel):
    """PRD Section 11: CandidateProfile entity (strictly non-PII in repo fixtures)."""

    model_config = ConfigDict(extra="forbid")

    profile_id: str
    version: str
    name: str
    headline: str
    education: list[EducationFact]
    projects: list[ProjectFact]
    skills: list[SkillEvidence]
    verified_facts: list[str]
    source: str
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DiscoveredJobRaw(BaseModel):
    """Raw discovery output returned by Firecrawl search/extract before normalization."""

    model_config = ConfigDict(extra="forbid")

    source_url: str
    title: str
    company: str
    location: str = "Unknown"
    work_mode: str = "Unknown"
    stipend_text: str = "Not stated"
    duration_text: str = "Not stated"
    employer_url: str = ""
    apply_url: str = ""
    raw_text: str
    discovered_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class VerifiedPageResult(BaseModel):
    """Result of checking an official employer page."""

    model_config = ConfigDict(extra="forbid")

    url: str
    status: VerificationStatus
    is_open: bool
    extracted_text: str = ""
    evidence: str
    reason: str
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ProvenanceRecord(BaseModel):
    """Tracks each raw discovery source and timestamp merged into a normalized Job."""

    model_config = ConfigDict(extra="forbid")

    source_url: str
    discovered_at: datetime
    raw_title: str
    raw_location: str = "Unknown"
    employer_url: str = ""
    apply_url: str = ""


class Job(BaseModel):
    """PRD Section 11: Job entity."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    fingerprint: str
    company: str
    title: str
    location: str
    work_mode: str = "Unknown"
    description: str
    source_url: str
    employer_url: str
    apply_url: str
    canonical_url: str = ""
    stipend_text: str = "Not stated"
    is_paid: bool | None = None
    is_internship: bool | None = None
    duration_text: str = "Not stated"
    discovered_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    provenance: list[ProvenanceRecord] = Field(default_factory=list)


class JobVerification(BaseModel):
    """PRD Section 11: JobVerification entity."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    status: VerificationStatus
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    evidence: str
    reason: str


class JobAnalysisResult(BaseModel):
    """Structured JSON returned by Gemini (or MockGeminiClient) for a shortlisted job."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    required_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    education_requirements: str = "Not specified"
    graduation_year_requirement: str = "Not specified"
    min_cgpa: float | None = Field(default=None, ge=0.0, le=10.0)
    location_restrictions: str = "Not specified"
    duration: str = "Not stated"
    stipend: str = "Not stated"
    responsibilities: list[str] = Field(default_factory=list)
    eligibility_decision: EligibilityOutcome = EligibilityOutcome.PARTIAL_UNCERTAIN
    evidence: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)


class ScoreBreakdown(BaseModel):
    """PRD Section 9: 100-point fit scoring dimensions."""

    model_config = ConfigDict(extra="forbid")

    technical_skill_match: int = Field(ge=0, le=35)
    academic_eligibility: int = Field(ge=0, le=20)
    project_relevance: int = Field(ge=0, le=20)
    experience_practical_exposure: int = Field(ge=0, le=10)
    location_availability: int = Field(ge=0, le=10)
    preferred_qualifications: int = Field(ge=0, le=5)

    @property
    def total(self) -> int:
        return (
            self.technical_skill_match
            + self.academic_eligibility
            + self.project_relevance
            + self.experience_practical_exposure
            + self.location_availability
            + self.preferred_qualifications
        )


class JobMatch(BaseModel):
    """PRD Section 11: JobMatch entity."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    score: int = Field(ge=0, le=100)
    eligibility: EligibilityOutcome
    is_recommended: bool = True
    hard_eligibility_failures: list[str] = Field(default_factory=list)
    breakdown: ScoreBreakdown | None = None
    matched_skills: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    explanation: str

    @model_validator(mode="after")
    def _enforce_hard_eligibility_override(self) -> "JobMatch":
        if self.breakdown is not None and self.score != self.breakdown.total:
            raise ValueError("score must equal sum of ScoreBreakdown dimensions")
        if self.hard_eligibility_failures or self.eligibility == EligibilityOutcome.INELIGIBLE:
            self.is_recommended = False
        return self


class ResumeArtifact(BaseModel):
    """PRD Section 11: ResumeArtifact entity."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    pdf_path_or_url: str
    docx_path_or_url: str
    version: str
    validation_status: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ClaimVerificationStatus(str, Enum):
    SUPPORTED = "SUPPORTED"
    UNSUPPORTED_REMOVED = "UNSUPPORTED_REMOVED"
    FLAGGED_FOR_REVIEW = "FLAGGED_FOR_REVIEW"


class ResumeClaim(BaseModel):
    """Maps a tailored resume statement back to an approved candidate fact."""

    model_config = ConfigDict(extra="forbid")

    claim_id: str
    section: str
    text: str
    support_source: str = ""
    support_fact_id: str = ""
    status: ClaimVerificationStatus = ClaimVerificationStatus.SUPPORTED


class ResumePlan(BaseModel):
    """Job-specific truthful content plan built before generating DOCX/PDF."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    company: str
    role_title: str
    candidate_name: str
    headline: str
    summary: str
    skill_groups: dict[str, list[str]] = Field(default_factory=dict)
    selected_projects: list[ProjectFact] = Field(default_factory=list)
    education_lines: list[str] = Field(default_factory=list)
    certification_achievement_lines: list[str] = Field(default_factory=list)
    claims: list[ResumeClaim] = Field(default_factory=list)
    removed_unsupported_claims: list[ResumeClaim] = Field(default_factory=list)


class ResumeValidationResult(BaseModel):
    """Result of FR-08 DOCX/PDF extraction, consistency, layout, and claim checks."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    passed: bool
    docx_extracted_chars: int = 0
    pdf_extracted_chars: int = 0
    pdf_page_count: int = 0
    token_overlap_ratio: float = 0.0
    missing_sections: list[str] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    filler_violations: list[str] = Field(default_factory=list)
    consistency_issues: list[str] = Field(default_factory=list)
    layout_warnings: list[str] = Field(default_factory=list)


class ApplicationGuide(BaseModel):
    """Company-specific manual application instructions (PRD Section 5.12 & FR-09)."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    company: str
    role_title: str
    official_employer_url: str
    direct_apply_url: str
    verification_status: VerificationStatus
    checked_at: datetime
    deadline: str = "Not stated"
    documents_required: list[str] = Field(default_factory=list)
    ordered_steps: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    submission_policy: str = "Manual user approval only — never submitted automatically."
    guide_path: str = ""


class ReportEntry(BaseModel):
    """Complete per-job payload for HTML and PDF internship reports (PRD Section 10.2)."""

    model_config = ConfigDict(extra="forbid")

    job: Job
    verification: JobVerification
    analysis: JobAnalysisResult
    match: JobMatch
    artifact: ResumeArtifact
    guide: ApplicationGuide
    evolution_note: str = ""


class GeneratedReportArtifacts(BaseModel):
    """Output paths and metadata for HTML and PDF reports generated in a run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    report_date: str
    weekday: str
    recommended_count: int
    is_partial_run: bool
    is_no_match_run: bool
    html_path: str
    pdf_path: str
    html_content: str
    summary_notes: list[str] = Field(default_factory=list)


class ApplicationRecord(BaseModel):
    """PRD Section 11: Application entity."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    user_status: ApplicationStatus = ApplicationStatus.NEW
    applied_at: datetime | None = None
    notes: str = ""


class RunRecord(BaseModel):
    """PRD Section 11: Run entity."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    started_at: datetime
    completed_at: datetime | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    quota_status: str = "ok"
    delivery_status: str = "not_attempted"


class JobProcessingStatus(str, Enum):
    """Durable lifecycle state for a job fingerprint across workflow runs."""

    DISCOVERED = "DISCOVERED"
    VERIFIED_OPEN = "VERIFIED_OPEN"
    CLOSED = "CLOSED"
    UNVERIFIED = "UNVERIFIED"
    REJECTED = "REJECTED"
    DUPLICATE = "DUPLICATE"
    RECOMMENDED = "RECOMMENDED"
    GENERATED = "GENERATED"
    REPORTED = "REPORTED"
    FAILED = "FAILED"


class JobHistoryRecord(BaseModel):
    """Persistent history entry keyed by stable job fingerprint (PRD FR-12)."""

    model_config = ConfigDict(extra="forbid")

    fingerprint: str
    job_id: str = ""
    company: str
    title: str
    location: str = "Unknown"
    work_mode: str = "Unknown"
    canonical_url: str = ""
    source_url: str = ""
    employer_url: str = ""
    apply_url: str = ""
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    processing_status: JobProcessingStatus = JobProcessingStatus.DISCOVERED
    application_status: ApplicationStatus = ApplicationStatus.NEW
    first_seen_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_seen_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_verified_at: datetime | None = None
    last_reported_at: datetime | None = None
    drive_delivered_at: datetime | None = None
    gmail_delivered_at: datetime | None = None
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_report_id: str = ""
    report_count: int = Field(default=0, ge=0)
    seen_count: int = Field(default=1, ge=1)
    discovered_run_ids: list[str] = Field(default_factory=list)
    report_run_ids: list[str] = Field(default_factory=list)
    resume_pdf_url: str = ""
    resume_docx_url: str = ""
    drive_folder_url: str = ""
    report_links: list[str] = Field(default_factory=list)
    delivery_failures: list[str] = Field(default_factory=list)
    notes: str = ""


class HistoryRunRecord(BaseModel):
    """Compact run audit entry stored inside the durable job history."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    started_at: datetime
    completed_at: datetime | None = None
    discovered_count: int = Field(default=0, ge=0)
    verified_count: int = Field(default=0, ge=0)
    recommended_count: int = Field(default=0, ge=0)
    reported_count: int = Field(default=0, ge=0)
    history_skipped_count: int = Field(default=0, ge=0)
    quota_status: str = "ok"
    delivery_status: str = "not_attempted"
    errors: list[str] = Field(default_factory=list)
    error_categories: list[str] = Field(default_factory=list)


class JobHistory(BaseModel):
    """Durable, versioned job history document persisted outside the runner filesystem."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    revision: int = Field(default=0, ge=0)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    records: list[JobHistoryRecord] = Field(default_factory=list)
    runs: list[HistoryRunRecord] = Field(default_factory=list)


class DeliveryStatus(str, Enum):
    """Outcome of a Drive or Gmail delivery attempt."""

    NOT_ATTEMPTED = "not_attempted"
    SKIPPED = "skipped"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"


class DeliveryFileResult(BaseModel):
    """Per-artifact upload/send outcome retained for audit and safe retries."""

    model_config = ConfigDict(extra="forbid")

    local_path: str = ""
    remote_name: str = ""
    remote_id: str = ""
    web_view_link: str = ""
    status: DeliveryStatus = DeliveryStatus.NOT_ATTEMPTED
    error: str = ""


class DeliveryChannelResult(BaseModel):
    """Aggregated Drive or Gmail result for a single run."""

    model_config = ConfigDict(extra="forbid")

    channel: str
    status: DeliveryStatus = DeliveryStatus.NOT_ATTEMPTED
    attempted: int = Field(default=0, ge=0)
    succeeded: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    files: list[DeliveryFileResult] = Field(default_factory=list)
    message: str = ""
    error_category: str = ""
    attempted_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DeliveryResult(BaseModel):
    """Safe delivery summary returned to the runner and stored in run history."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    drive: DeliveryChannelResult
    gmail: DeliveryChannelResult
    report_links: dict[str, str] = Field(default_factory=dict)
    resume_links: dict[str, dict[str, str]] = Field(default_factory=dict)
    drive_folder_url: str = ""
    notes: list[str] = Field(default_factory=list)


class SkillTrend(BaseModel):
    """PRD Section 11: SkillTrend entity for Resume Evolution."""

    model_config = ConfigDict(extra="forbid")

    skill: str
    role_segment: str
    count_unique_jobs: int = Field(ge=0)
    mandatory_count: int = Field(ge=0)
    window_start: datetime
    window_end: datetime
    preferred_count: int = Field(default=0, ge=0)
    mentioned_count: int = Field(default=0, ge=0)
    requirement_job_count: int = Field(default=0, ge=0)
    count_unique_employers: int = Field(default=0, ge=0)


class LearningProgress(BaseModel):
    """PRD Section 11: LearningProgress entity for Resume Evolution."""

    model_config = ConfigDict(extra="forbid")

    skill: str
    status: LearningStatus = LearningStatus.NOT_STARTED
    evidence: str = ""
    user_confirmed_at: datetime | None = None


class JobSkillDemand(BaseModel):
    """Normalised per-job skill demand used for Resume Evolution aggregation (PRD Section 8.2)."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    company: str
    role_title: str
    role_segment: str
    location: str = "Unknown"
    required_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    mentioned_skills: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    is_recommended: bool = True
    analyzed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class RoleDemandSnapshot(BaseModel):
    """Role-segmented demand summary for the Resume Evolution report (PRD Section 8.3)."""

    model_config = ConfigDict(extra="forbid")

    role_segment: str
    unique_jobs: int = Field(ge=0)
    unique_employers: int = Field(ge=0)
    top_required_skills: list[str] = Field(default_factory=list)
    top_preferred_skills: list[str] = Field(default_factory=list)
    window_start: datetime
    window_end: datetime


class SkillGap(BaseModel):
    """Evidence-based skill gap with priority, effort estimate, and learning actions (PRD Section 8.3)."""

    model_config = ConfigDict(extra="forbid")

    skill: str
    candidate_status: SkillProficiency = SkillProficiency.NOT_YET_DEMONSTRATED
    candidate_evidence_confirmed: bool = False
    role_segments: list[str] = Field(default_factory=list)
    count_unique_jobs: int = Field(ge=0)
    count_unique_employers: int = Field(ge=0)
    mandatory_count: int = Field(ge=0)
    preferred_count: int = Field(ge=0)
    frequency_ratio: float = Field(ge=0.0, le=1.0)
    mandatory_ratio: float = Field(ge=0.0, le=1.0)
    priority_score: int = Field(ge=0, le=100)
    priority_rank: int = Field(ge=1)
    estimated_effort: str
    learning_task: str
    evidence_building_action: str
    resume_update_suggestion: str
    rationale: str
    window_start: datetime
    window_end: datetime


class LearningRoadmapStep(BaseModel):
    """One ordered, evidence-building step in the Resume Evolution roadmap."""

    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    skill: str
    priority_score: int = Field(ge=0, le=100)
    candidate_status: SkillProficiency
    learning_task: str
    evidence_building_action: str
    estimated_effort: str
    resume_update_suggestion: str
    progress_status: LearningStatus = LearningStatus.NOT_STARTED


class LearningRoadmap(BaseModel):
    """Prioritised learning roadmap generated from recurring, evidence-backed gaps."""

    model_config = ConfigDict(extra="forbid")

    generated_at: datetime
    window_start: datetime
    window_end: datetime
    direction_note: str
    steps: list[LearningRoadmapStep] = Field(default_factory=list)


class ResumeEvolutionReport(BaseModel):
    """Complete Resume Evolution report payload (PRD Section 8.3)."""

    model_config = ConfigDict(extra="forbid")

    report_id: str
    generated_at: datetime
    window_start: datetime
    window_end: datetime
    sample_size_unique_jobs: int = Field(ge=0)
    sample_size_unique_employers: int = Field(ge=0)
    sample_size_skill_mentions: int = Field(default=0, ge=0)
    trends: list[SkillTrend] = Field(default_factory=list)
    role_demand: list[RoleDemandSnapshot] = Field(default_factory=list)
    role_trends: dict[str, list[SkillTrend]] = Field(default_factory=dict)
    location_job_counts: dict[str, int] = Field(default_factory=dict)
    location_top_skills: dict[str, list[str]] = Field(default_factory=dict)
    candidate_skill_status: dict[str, SkillProficiency] = Field(default_factory=dict)
    candidate_skill_confirmed: dict[str, bool] = Field(default_factory=dict)
    gaps: list[SkillGap] = Field(default_factory=list)
    roadmap: LearningRoadmap
    progress: list[LearningProgress] = Field(default_factory=list)
    previous_report_id: str = ""
    progress_since_previous: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    snapshot: str = ""


class EvolutionArtifacts(BaseModel):
    """Persisted Resume Evolution report paths and report snapshot."""

    model_config = ConfigDict(extra="forbid")

    report_id: str
    markdown_path: str
    json_path: str
    snapshot: str


def build_initial_candidate_profile() -> CandidateProfile:
    """Return Shiva Komal's PRD-confirmed non-PII baseline profile."""
    confirmed_ts = datetime(2026, 12, 14, tzinfo=timezone.utc)
    source_doc = "PRD_v1.1_Section_2_from_Shiva_Komal_Resume(6).pdf"

    return CandidateProfile(
        profile_id="shiva-komal-baseline",
        version="1.0.0",
        name="Shiva Komal",
        headline="B.Tech CSE Student | Java Backend & Full-Stack Developer",
        education=[
            EducationFact(
                degree="B.Tech Computer Science & Engineering",
                institution="Narsimhareddy Engineering College",
                period="2025-present",
                cgpa=7.87,
                expected_graduation_year=2028,
                status="In Progress",
                source=source_doc,
            ),
            EducationFact(
                degree="Diploma in Electrical & Electronics Engineering",
                institution="Singareni Collieries Polytechnic",
                period="Completed 2025",
                cgpa=9.67,
                expected_graduation_year=2025,
                status="Completed",
                source=source_doc,
            ),
        ],
        projects=[
            ProjectFact(
                name="SlotEasy",
                summary=(
                    "ENT Hospital Appointment System with patient/appointment records, "
                    "scheduling workflow UI, and core create/update/lookup operations."
                ),
                technologies=["Java", "HTML", "CSS", "JavaScript", "MySQL"],
                status=ProjectStatus.COMPLETED,
                verified_features=[
                    "Patient and appointment records",
                    "Scheduling workflow UI",
                    "Core create/update/lookup operations",
                ],
                source=source_doc,
            ),
            ProjectFact(
                name="Mind OS",
                summary=(
                    "Personal Productivity Management System (currently in progress): "
                    "focus-management platform with REST API design, Spring Data JPA persistence, "
                    "and Gemini insights integration."
                ),
                technologies=["Java", "Spring Boot", "React.js", "MySQL", "Gemini API"],
                status=ProjectStatus.IN_PROGRESS,
                verified_features=[
                    "REST API design (in progress)",
                    "Spring Data JPA persistence (in progress)",
                    "Gemini insights integration (in progress)",
                ],
                source=source_doc,
            ),
        ],
        skills=[
            SkillEvidence(
                skill="Java",
                category="Programming",
                proficiency=SkillProficiency.STRONG_EVIDENCE,
                evidence="NPTEL Programming in Java Gold Certification (12-week, 4 credits), SlotEasy, Mind OS, 120+ LeetCode problems in Java",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="Spring Boot",
                category="Backend",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Used in Mind OS (in progress) backend REST APIs and Spring Data JPA",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="REST APIs",
                category="Backend",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="REST API design in Mind OS (in progress)",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="JDBC",
                category="Backend",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Listed in resume backend skills",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="Spring Data JPA",
                category="Backend",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Persistence layer in Mind OS (in progress)",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="JavaScript",
                category="Programming/Frontend",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Used in SlotEasy frontend and React.js in Mind OS",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="React.js",
                category="Frontend",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Frontend dashboard in Mind OS (in progress)",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="HTML",
                category="Frontend",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Used in SlotEasy UI",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="CSS",
                category="Frontend",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Used in SlotEasy UI",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="SQL",
                category="Programming/Database",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Listed in resume and used with MySQL in projects",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="MySQL",
                category="Database",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Used in SlotEasy and Mind OS",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="Data Structures & Algorithms",
                category="CS Fundamentals",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Solved 120+ LeetCode problems using Java (user-confirmed)",
                source="User-confirmed in PRD Section 2",
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="OOP",
                category="CS Fundamentals",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Listed in resume CS fundamentals",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="DBMS",
                category="CS Fundamentals",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Listed in resume CS fundamentals",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="Git",
                category="Tools",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Listed in resume tools",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="GitHub",
                category="Tools",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Listed in resume tools",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="Gemini API",
                category="AI / Cloud",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Gemini insights integration in Mind OS (in progress)",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="Firebase",
                category="AI / Cloud",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Listed in resume AI/cloud skills",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
            SkillEvidence(
                skill="Firestore",
                category="AI / Cloud",
                proficiency=SkillProficiency.SOME_EXPOSURE,
                evidence="Listed in resume AI/cloud skills",
                source=source_doc,
                confirmed_at=confirmed_ts,
            ),
        ],
        verified_facts=[
            "NPTEL Programming in Java - Gold Certification (12-week course; 4 credits)",
            "Hackathon Participant",
            "Solved 120+ problems on LeetCode using Java (user-confirmed)",
            "Mind OS is currently in progress",
        ],
        source=source_doc,
        updated_at=confirmed_ts,
    )
