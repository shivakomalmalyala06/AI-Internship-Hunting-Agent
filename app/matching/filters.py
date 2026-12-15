"""Deterministic Python pre-filtering rules executed before calling Gemini (PRD Section 5.5)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.config.settings import Settings
from app.database.models import CandidateProfile, Job

_SOFTWARE_ROLE_KEYWORDS: tuple[str, ...] = (
    "java",
    "spring",
    "backend",
    "back-end",
    "full stack",
    "full-stack",
    "fullstack",
    "software",
    "sde",
    "developer",
    "engineer",
    "api",
    "react",
    "web development",
)

_UNRELATED_DOMAIN_KEYWORDS: tuple[str, ...] = (
    "human resources",
    "hr intern",
    "sales intern",
    "business development",
    "digital marketing",
    "content writer",
    "graphic design",
    "telecalling",
    "bpo",
    "accounting",
    "mechanical engineer",
    "civil engineer",
)

_CLOSED_KEYWORDS: tuple[str, ...] = (
    "applications closed",
    "no longer accepting",
    "position has been filled",
    "job closed",
)

_NON_INDIA_MARKERS: tuple[str, ...] = (
    "united states only",
    "us citizens only",
    "authorized to work in the us",
    "uk only",
    "london, uk",
    "san francisco",
    "new york",
    "canada only",
)

_GRAD_CONTEXT_RE = re.compile(
    r"(?:batch|graduat(?:e|es|ing|ion)|class\s+of|pass\s*out|passing\s+out)[^.\n]{0,45}",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\b(202[3-9]|2030)\b")
_CGPA_RE = re.compile(
    r"(?:cgpa|gpa)\s*(?:>=|>|of|at\s+least|minimum|min)?\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_EXP_YEARS_RE = re.compile(
    r"\b([1-9]\+?)\s*(?:years?|yrs)\s+(?:of\s+)?(?:experience|production|work)\b",
    re.IGNORECASE,
)


@dataclass
class FilterDecision:
    """Result of deterministic hard eligibility checks on a Job."""

    job_id: str
    passed: bool
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _get_candidate_grad_year(profile: CandidateProfile, settings: Settings) -> int:
    for ed in profile.education:
        if ed.status.lower() == "in progress" and ed.expected_graduation_year:
            return ed.expected_graduation_year
    return settings.candidate_graduation_year


def _get_candidate_cgpa(profile: CandidateProfile, settings: Settings) -> float:
    for ed in profile.education:
        if ed.status.lower() == "in progress" and ed.cgpa is not None:
            return ed.cgpa
    return settings.candidate_cgpa


def evaluate_deterministic_filters(
    job: Job,
    settings: Settings,
    profile: CandidateProfile,
) -> FilterDecision:
    """Apply deterministic eligibility and preference rules before Gemini analysis."""
    reasons: list[str] = []
    warnings: list[str] = []

    title_lower = job.title.lower()
    desc_lower = job.description.lower()
    combined = f"{title_lower}\n{desc_lower}"
    loc_lower = job.location.lower()

    # 1. Closed listing check
    if any(tok in combined for tok in _CLOSED_KEYWORDS):
        reasons.append("Listing explicitly states applications are closed.")

    # 2. Internship check
    if job.is_internship is False or (
        "intern" not in combined and ("full-time" in combined or "full time" in combined)
    ):
        reasons.append("Listing is not an internship role.")

    # 3. Role relevance check (must show software/backend/Java alignment, reject unrelated domains)
    has_software_signal = any(kw in combined for kw in _SOFTWARE_ROLE_KEYWORDS)
    has_unrelated_signal = any(kw in title_lower for kw in _UNRELATED_DOMAIN_KEYWORDS)
    if has_unrelated_signal and not has_software_signal:
        reasons.append("Role belongs to an unrelated non-software domain.")
    elif not has_software_signal:
        reasons.append("Role lacks Java, backend, full-stack, or software engineering keywords.")

    # 4. Graduation year check (only reject explicit incompatible restrictions)
    candidate_grad = _get_candidate_grad_year(profile, settings)
    explicit_years: set[int] = set()
    for ctx_match in _GRAD_CONTEXT_RE.finditer(combined):
        for y_str in _YEAR_RE.findall(ctx_match.group(0)):
            explicit_years.add(int(y_str))
    # Also catch patterns like "2025 batch" or "2025 graduates" where year precedes keyword
    for y_str in re.findall(
        r"\b(202[3-9]|2030)\s*(?:batch|graduates?|passouts?)\b", combined, re.IGNORECASE
    ):
        explicit_years.add(int(y_str))

    if explicit_years and candidate_grad not in explicit_years:
        sorted_years = ", ".join(str(y) for y in sorted(explicit_years))
        reasons.append(
            f"Graduation year restriction ({sorted_years}) excludes candidate's {candidate_grad} graduation."
        )

    # 5. Minimum CGPA check
    candidate_cgpa = _get_candidate_cgpa(profile, settings)
    for cgpa_str in _CGPA_RE.findall(combined):
        req_cgpa = float(cgpa_str)
        if req_cgpa <= 10.0 and candidate_cgpa < req_cgpa:
            reasons.append(
                f"Minimum CGPA requirement ({req_cgpa}) exceeds candidate CGPA ({candidate_cgpa})."
            )

    # 6. Prior full-time years of experience check
    exp_match = _EXP_YEARS_RE.search(combined)
    if exp_match:
        reasons.append(
            f"Requires prior full-time experience ({exp_match.group(0)}), incompatible with student internship."
        )

    # 7. Location & non-India check
    if any(marker in combined for marker in _NON_INDIA_MARKERS) and "india" not in loc_lower:
        reasons.append("Location/work-authorization restricted outside India.")
    elif not settings.allow_other_india_locations:
        preferred_lower = {loc.lower() for loc in settings.preferred_locations}
        if loc_lower not in preferred_lower and "remote" not in loc_lower:
            reasons.append(
                f"Location '{job.location}' is outside configured preferred locations."
            )

    # 8. Paid vs unpaid preference
    if job.is_paid is False:
        if settings.prefer_paid_internships and not settings.include_unpaid_if_labelled:
            reasons.append("Unpaid internship excluded by user preference.")
        else:
            warnings.append("Unpaid internship (clearly labelled).")

    return FilterDecision(
        job_id=job.job_id,
        passed=len(reasons) == 0,
        reasons=reasons,
        warnings=warnings,
    )


def filter_jobs(
    jobs: list[Job],
    settings: Settings,
    profile: CandidateProfile,
) -> tuple[list[Job], list[FilterDecision]]:
    """Run deterministic filters across a batch of verified jobs."""
    shortlisted: list[Job] = []
    decisions: list[FilterDecision] = []
    for job in jobs:
        decision = evaluate_deterministic_filters(job, settings, profile)
        decisions.append(decision)
        if decision.passed:
            shortlisted.append(job)
    return shortlisted, decisions
