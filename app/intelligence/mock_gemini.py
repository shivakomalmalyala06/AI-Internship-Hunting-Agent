"""Mock Gemini client for offline development and automated tests."""

from __future__ import annotations

import re

from app.database.models import (
    CandidateProfile,
    EligibilityOutcome,
    Job,
    JobAnalysisResult,
)
from app.intelligence.base import IntelligenceQuotaError

_KNOWN_SKILLS: tuple[str, ...] = (
    "Java",
    "Spring Boot",
    "Spring Data JPA",
    "REST APIs",
    "React.js",
    "JavaScript",
    "TypeScript",
    "MySQL",
    "SQL",
    "Data Structures & Algorithms",
    "OOP",
    "DBMS",
    "Git",
    "GitHub",
    "Docker",
    "Kubernetes",
    "Kafka",
    "Python",
)


class MockGeminiClient:
    """Deterministic local mock of Gemini structured JSON job analysis."""

    def __init__(
        self,
        max_calls: int = 15,
        simulate_quota_error: bool = False,
    ) -> None:
        self._max_calls = max_calls
        self._simulate_quota_error = simulate_quota_error
        self._calls_used = 0

    @property
    def calls_used(self) -> int:
        return self._calls_used

    def _consume_call(self) -> None:
        if self._simulate_quota_error:
            raise IntelligenceQuotaError("Simulated Gemini API quota exhaustion")
        if self._calls_used >= self._max_calls:
            raise IntelligenceQuotaError(
                f"Gemini per-run call budget reached ({self._max_calls} calls)"
            )
        self._calls_used += 1

    def analyze_job(self, job: Job, profile: CandidateProfile) -> JobAnalysisResult:
        """Produce deterministic structured JSON matching PRD Section 5.7."""
        self._consume_call()
        text = job.description
        lower = text.lower()

        required_section = lower.split("preferred:")[0] if "preferred:" in lower else lower
        preferred_section = lower.split("preferred:", 1)[1] if "preferred:" in lower else ""

        required_skills: list[str] = []
        preferred_skills: list[str] = []
        for skill in _KNOWN_SKILLS:
            skill_lower = skill.lower()
            if skill_lower in required_section:
                required_skills.append(skill)
            elif skill_lower in preferred_section:
                preferred_skills.append(skill)

        # Extract optional CGPA floor from description
        min_cgpa: float | None = None
        cgpa_match = re.search(r"cgpa\s*(?:>=|at least|minimum)?\s*(\d+(?:\.\d+)?)", lower)
        if cgpa_match:
            min_cgpa = float(cgpa_match.group(1))

        # Check graduation year alignment against candidate baseline (2028)
        candidate_grad = next(
            (ed.expected_graduation_year for ed in profile.education if ed.status == "In Progress"),
            None,
        )
        candidate_cgpa = next(
            (ed.cgpa for ed in profile.education if ed.status == "In Progress"),
            None,
        )

        uncertainties: list[str] = []
        evidence: list[str] = []
        eligibility = EligibilityOutcome.ELIGIBLE
        grad_req = "Not specified"

        if "2025 graduates only" in lower or "2025 batch only" in lower:
            grad_req = "2025 graduates only"
            eligibility = EligibilityOutcome.INELIGIBLE
            evidence.append("Listing restricts eligibility to 2025 graduates only.")
        elif "2028" in lower:
            grad_req = "2028 batch eligible"
            evidence.append("Listing explicitly accepts 2028 graduation batch.")
        else:
            uncertainties.append("Graduation year requirement not explicitly stated.")
            eligibility = EligibilityOutcome.PARTIAL_UNCERTAIN

        if min_cgpa is not None and candidate_cgpa is not None:
            if candidate_cgpa < min_cgpa:
                eligibility = EligibilityOutcome.INELIGIBLE
                evidence.append(f"Minimum CGPA {min_cgpa} exceeds candidate CGPA {candidate_cgpa}.")
            else:
                evidence.append(f"Candidate CGPA {candidate_cgpa} meets >= {min_cgpa} threshold.")

        if "closed" in lower:
            eligibility = EligibilityOutcome.INELIGIBLE
            evidence.append("Listing indicates applications are closed.")

        if candidate_grad is not None and grad_req == "2028 batch eligible":
            evidence.append(f"Matches candidate expected graduation year {candidate_grad}.")

        return JobAnalysisResult(
            job_id=job.job_id,
            required_skills=required_skills,
            preferred_skills=preferred_skills,
            education_requirements="B.Tech CSE/IT" if "b.tech" in lower else "Undergraduate CS",
            graduation_year_requirement=grad_req,
            min_cgpa=min_cgpa,
            location_restrictions=job.location,
            duration=job.duration_text,
            stipend=job.stipend_text,
            responsibilities=[f"Contribute to {job.title} engineering tasks at {job.company}"],
            eligibility_decision=eligibility,
            evidence=evidence,
            uncertainties=uncertainties,
        )
