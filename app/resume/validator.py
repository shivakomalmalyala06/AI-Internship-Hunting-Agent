"""ATS layout, DOCX/PDF consistency, and unsupported-claim validator (PRD Sections 5.11 & 16)."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from app.database.models import (
    Job,
    ProjectStatus,
    ResumeArtifact,
    ResumePlan,
    ResumeValidationResult,
)
from app.resume.parser import ResumeParseError, extract_resume_text
from app.resume.profile_store import CanonicalProfileBundle
from app.resume.strategy import FORBIDDEN_FILLER_PHRASES, _UNCLAIMED_TECH_GUARD

_REQUIRED_HEADINGS: tuple[str, ...] = (
    "SUMMARY",
    "TECHNICAL SKILLS",
    "PROJECTS",
    "EDUCATION",
    "CERTIFICATIONS",
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


def _count_pdf_pages(pdf_path: Path) -> int:
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]

        return len(PdfReader(str(pdf_path)).pages)
    except ImportError:
        raw = pdf_path.read_bytes()
        matches = re.findall(rb"/Type\s*/Page\b", raw)
        return max(1, len(matches))


def _check_docx_ats_layout(docx_path: Path) -> list[str]:
    """Ensure DOCX uses a single-column layout without tables or text boxes."""
    warnings: list[str] = []
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            xml_text = zf.read("word/document.xml").decode("utf-8", errors="ignore")
    except (zipfile.BadZipFile, KeyError):
        return ["Unable to inspect DOCX XML layout."]

    if "<w:tbl" in xml_text:
        warnings.append("DOCX contains tables (<w:tbl>); single-column paragraphs recommended for ATS.")
    if "txbxContent" in xml_text:
        warnings.append("DOCX contains text boxes; avoid text boxes for ATS readability.")
    return warnings


def _has_verbatim_job_copy(resume_text: str, job_description: str, window_words: int = 10) -> bool:
    desc_words = _TOKEN_RE.findall(job_description.lower())
    if len(desc_words) < window_words:
        return False
    resume_norm = " ".join(_TOKEN_RE.findall(resume_text.lower()))
    for idx in range(0, len(desc_words) - window_words + 1):
        phrase = " ".join(desc_words[idx : idx + window_words])
        if phrase in resume_norm:
            return True
    return False


def validate_generated_resume_pair(
    plan: ResumePlan,
    artifact: ResumeArtifact,
    job: Job,
    bundle: CanonicalProfileBundle,
) -> ResumeValidationResult:
    """Extract DOCX & PDF text and verify sections, claims, layout, and consistency."""
    missing_sections: list[str] = []
    unsupported_claims: list[str] = []
    filler_violations: list[str] = []
    consistency_issues: list[str] = []
    layout_warnings: list[str] = []

    docx_text = ""
    pdf_text = ""
    pdf_pages = 0

    if artifact.docx_path_or_url:
        docx_path = Path(artifact.docx_path_or_url)
        try:
            docx_text, _ = extract_resume_text(docx_path)
            layout_warnings.extend(_check_docx_ats_layout(docx_path))
        except ResumeParseError as exc:
            consistency_issues.append(f"DOCX extraction failed: {exc}")

    if artifact.pdf_path_or_url:
        pdf_path = Path(artifact.pdf_path_or_url)
        try:
            pdf_text, _ = extract_resume_text(pdf_path)
            pdf_pages = _count_pdf_pages(pdf_path)
            if pdf_pages > 2:
                layout_warnings.append(f"PDF page count is {pdf_pages}; expected 1-2 pages.")
        except ResumeParseError as exc:
            consistency_issues.append(f"PDF extraction failed: {exc}")

    combined_texts = [t for t in (docx_text, pdf_text) if t]
    if not combined_texts:
        consistency_issues.append("Neither DOCX nor PDF yielded readable text.")

    for idx, text in enumerate(combined_texts):
        fmt_label = "DOCX" if (idx == 0 and docx_text) else "PDF"
        upper = text.upper()
        lower = text.lower()

        for heading in _REQUIRED_HEADINGS:
            if heading not in upper:
                missing_sections.append(f"{fmt_label}: missing section {heading}")

        if plan.candidate_name.lower() not in lower:
            consistency_issues.append(f"{fmt_label}: missing candidate name")

        if "2028" not in text:
            consistency_issues.append(f"{fmt_label}: missing expected graduation year 2028")

        for filler in FORBIDDEN_FILLER_PHRASES:
            if filler in lower:
                filler_violations.append(f"{fmt_label}: forbidden filler phrase '{filler}'")

        confirmed_skills = {sk.skill.lower() for sk in bundle.profile.skills}
        for tech in _UNCLAIMED_TECH_GUARD:
            if tech in lower and tech not in confirmed_skills:
                unsupported_claims.append(f"{fmt_label}: unconfirmed skill '{tech}'")

        mind_os = next(
            (p for p in bundle.profile.projects if p.name.lower() == "mind os"),
            None,
        )
        if mind_os and mind_os.status == ProjectStatus.IN_PROGRESS and "mind os" in lower:
            if "in progress" not in lower:
                unsupported_claims.append(
                    f"{fmt_label}: Mind OS must be explicitly labelled In Progress"
                )

        if _has_verbatim_job_copy(text, job.description):
            consistency_issues.append(
                f"{fmt_label}: detected verbatim copying of a 10+ word job description sequence"
            )

    overlap_ratio = 1.0
    if docx_text and pdf_text:
        docx_tokens = _tokenize(docx_text)
        pdf_tokens = _tokenize(pdf_text)
        union = docx_tokens | pdf_tokens
        overlap_ratio = round(len(docx_tokens & pdf_tokens) / len(union), 3) if union else 0.0
        if overlap_ratio < 0.85:
            consistency_issues.append(
                f"DOCX/PDF text consistency ratio {overlap_ratio} is below 0.85 threshold."
            )

    if plan.removed_unsupported_claims:
        layout_warnings.append(
            f"Claim ledger stripped {len(plan.removed_unsupported_claims)} unsupported claim(s) before rendering."
        )

    passed = (
        not missing_sections
        and not unsupported_claims
        and not filler_violations
        and not consistency_issues
        and not any("tables" in w.lower() or "text boxes" in w.lower() or "page count" in w.lower() for w in layout_warnings)
    )

    return ResumeValidationResult(
        job_id=plan.job_id,
        passed=passed,
        docx_extracted_chars=len(docx_text),
        pdf_extracted_chars=len(pdf_text),
        pdf_page_count=pdf_pages,
        token_overlap_ratio=overlap_ratio,
        missing_sections=missing_sections,
        unsupported_claims=unsupported_claims,
        filler_violations=filler_violations,
        consistency_issues=consistency_issues,
        layout_warnings=layout_warnings,
    )
