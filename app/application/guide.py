"""Company-specific manual application guide generator (PRD Section 5.12 & FR-09)."""

from __future__ import annotations

import re
from pathlib import Path

from app.database.models import (
    ApplicationGuide,
    Job,
    JobAnalysisResult,
    JobVerification,
    ResumeArtifact,
)
from app.resume.generator import sanitize_filename_part

_DEADLINE_RE = re.compile(
    r"(?<!no\s)(?:deadline|apply\s+by|last\s+date(?:\s+to\s+apply)?|closes\s+on)\s*[:\-]?\s*([A-Za-z0-9,/\-\s]{4,35})",
    re.IGNORECASE,
)


def extract_deadline(description: str) -> str:
    """Conservatively extract an explicit application deadline or return 'Not stated'."""
    match = _DEADLINE_RE.search(description or "")
    if not match:
        return "Not stated"
    candidate = match.group(1).strip(" .;\n\t")
    if not candidate or not any(ch.isdigit() for ch in candidate):
        return "Not stated"
    return candidate


def build_application_guide(
    job: Job,
    verification: JobVerification,
    analysis: JobAnalysisResult,
    artifact: ResumeArtifact,
) -> ApplicationGuide:
    """Build manual application steps and uncertainties without inventing UI controls."""
    deadline = extract_deadline(job.description)
    official_url = job.employer_url or job.source_url
    direct_url = job.apply_url or official_url

    documents_required: list[str] = []
    if artifact.pdf_path_or_url:
        documents_required.append(f"Tailored PDF resume: {Path(artifact.pdf_path_or_url).name}")
    if artifact.docx_path_or_url:
        documents_required.append(f"Tailored DOCX resume: {Path(artifact.docx_path_or_url).name}")
    if "transcript" in job.description.lower() or "marksheet" in job.description.lower():
        documents_required.append("Academic transcripts / marksheets (requested in listing)")
    if not documents_required:
        documents_required.append("Tailored resume file (PDF or DOCX)")

    uncertainties: list[str] = list(analysis.uncertainties)
    if deadline == "Not stated":
        uncertainties.append("Application deadline not stated in listing.")
    if job.stipend_text.lower() in {"not stated", "unknown", ""}:
        uncertainties.append("Stipend amount not stated in listing.")
    if not job.apply_url or job.apply_url == job.source_url:
        uncertainties.append(
            "Direct application URL matches discovery source; verify final application route on official employer page."
        )

    ordered_steps = [
        f"Open the official employer page ({official_url}) or direct application link ({direct_url}).",
        f"Confirm the listing '{job.title}' at {job.company} is still open (last checked {verification.checked_at.isoformat()}).",
        "Verify location, work mode, graduation year, and CGPA requirements directly on the employer page.",
        f"Attach your tailored resume ({Path(artifact.pdf_path_or_url).name if artifact.pdf_path_or_url else 'DOCX/PDF'}) and enter your verified academic/project details manually.",
        "Review all fields carefully and submit manually. This agent never submits applications on your behalf.",
    ]

    return ApplicationGuide(
        job_id=job.job_id,
        company=job.company,
        role_title=job.title,
        official_employer_url=official_url,
        direct_apply_url=direct_url,
        verification_status=verification.status,
        checked_at=verification.checked_at,
        deadline=deadline,
        documents_required=documents_required,
        ordered_steps=ordered_steps,
        uncertainties=list(dict.fromkeys(uncertainties)),
        submission_policy="Manual user approval only — never submitted automatically.",
    )


def render_application_guide_markdown(guide: ApplicationGuide) -> str:
    """Render an ApplicationGuide to clean, readable Markdown."""
    lines: list[str] = [
        f"# Application Guide — {guide.company} | {guide.role_title}",
        "",
        f"- **Job ID**: `{guide.job_id}`",
        f"- **Verification Status**: `{guide.verification_status.value}` (checked `{guide.checked_at.isoformat()}`)",
        f"- **Official Employer Page**: {guide.official_employer_url}",
        f"- **Direct Application Link**: {guide.direct_apply_url}",
        f"- **Application Deadline**: {guide.deadline}",
        f"- **Submission Policy**: {guide.submission_policy}",
        "",
        "## Documents Required",
    ]
    for doc in guide.documents_required:
        lines.append(f"- {doc}")

    lines.extend(["", "## Ordered Manual Application Steps"])
    for idx, step in enumerate(guide.ordered_steps, start=1):
        lines.append(f"{idx}. {step}")

    lines.extend(["", "## Uncertainties & Checks Before Submitting"])
    if guide.uncertainties:
        for unc in guide.uncertainties:
            lines.append(f"- {unc}")
    else:
        lines.append("- None flagged; confirm live terms on employer page before submitting.")

    lines.append("")
    return "\n".join(lines)


def write_application_guide_markdown(
    guide: ApplicationGuide,
    output_dir: str | Path,
) -> Path:
    """Persist Application_Guide.md under generated/Application-Guides/<Company>-<Role>/."""
    role_folder = f"{sanitize_filename_part(guide.company)}-{sanitize_filename_part(guide.role_title)}"
    target_path = Path(output_dir) / "Application-Guides" / role_folder / "Application_Guide.md"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(render_application_guide_markdown(guide), encoding="utf-8")
    guide.guide_path = str(target_path)
    return target_path
