"""Explainable 100-point candidate fit scoring engine (PRD Sections 5.8 and 9)."""

from __future__ import annotations

from app.config.settings import Settings
from app.database.models import (
    CandidateProfile,
    EligibilityOutcome,
    Job,
    JobAnalysisResult,
    JobMatch,
    ProjectStatus,
    ScoreBreakdown,
    SkillEvidence,
    SkillProficiency,
)
from app.matching.filters import FilterDecision, evaluate_deterministic_filters

_SKILL_ALIASES: dict[str, str] = {
    "react": "react.js",
    "reactjs": "react.js",
    "react.js": "react.js",
    "springboot": "spring boot",
    "spring boot": "spring boot",
    "spring data jpa": "spring data jpa",
    "jpa": "spring data jpa",
    "rest": "rest apis",
    "rest api": "rest apis",
    "rest apis": "rest apis",
    "restful apis": "rest apis",
    "dsa": "data structures & algorithms",
    "data structures": "data structures & algorithms",
    "data structures and algorithms": "data structures & algorithms",
    "data structures & algorithms": "data structures & algorithms",
    "object oriented programming": "oop",
    "oop": "oop",
    "sql": "sql",
    "mysql": "mysql",
    "java": "java",
    "javascript": "javascript",
    "js": "javascript",
    "html": "html",
    "css": "css",
    "jdbc": "jdbc",
    "dbms": "dbms",
    "git": "git",
    "github": "github",
    "gemini api": "gemini api",
    "firebase": "firebase",
    "firestore": "firestore",
}

_PROFICIENCY_MULTIPLIER: dict[SkillProficiency, float] = {
    SkillProficiency.STRONG_EVIDENCE: 1.0,
    SkillProficiency.SOME_EXPOSURE: 0.8,
    SkillProficiency.LEARNING: 0.45,
    SkillProficiency.NOT_YET_DEMONSTRATED: 0.0,
}


def _canonical_skill(name: str) -> str:
    cleaned = name.strip().lower()
    return _SKILL_ALIASES.get(cleaned, cleaned)


def _index_candidate_skills(profile: CandidateProfile) -> dict[str, SkillEvidence]:
    return {_canonical_skill(sk.skill): sk for sk in profile.skills}


def _score_technical_skills(
    required_skills: list[str],
    skill_index: dict[str, SkillEvidence],
    max_points: int,
) -> tuple[int, list[str], list[str], list[str]]:
    if not required_skills:
        return round(max_points * 0.5), [], [], ["Required skills not explicitly listed."]

    total_credit = 0.0
    matched: list[str] = []
    gaps: list[str] = []
    notes: list[str] = []

    for req in required_skills:
        canon = _canonical_skill(req)
        evidence = skill_index.get(canon)
        if evidence and evidence.proficiency != SkillProficiency.NOT_YET_DEMONSTRATED:
            mult = _PROFICIENCY_MULTIPLIER[evidence.proficiency]
            total_credit += mult
            matched.append(req)
            if evidence.proficiency == SkillProficiency.STRONG_EVIDENCE:
                notes.append(f"{req} (strong evidence)")
            else:
                notes.append(f"{req} ({evidence.proficiency.value.lower().replace('_', ' ')})")
        else:
            gaps.append(req)

    ratio = total_credit / len(required_skills)
    points = min(max_points, max(0, round(ratio * max_points)))
    return points, matched, gaps, notes


def _score_academic_eligibility(
    analysis: JobAnalysisResult,
    profile: CandidateProfile,
    settings: Settings,
    max_points: int,
    hard_failures: list[str],
    uncertainties: list[str],
) -> int:
    if hard_failures or analysis.eligibility_decision == EligibilityOutcome.INELIGIBLE:
        return 0

    candidate_cgpa = next(
        (ed.cgpa for ed in profile.education if ed.status.lower() == "in progress" and ed.cgpa is not None),
        settings.candidate_cgpa,
    )

    if analysis.min_cgpa is not None and candidate_cgpa < analysis.min_cgpa:
        hard_failures.append(
            f"Minimum CGPA {analysis.min_cgpa} exceeds candidate CGPA {candidate_cgpa}."
        )
        return 0

    if analysis.eligibility_decision == EligibilityOutcome.ELIGIBLE and not uncertainties:
        return max_points

    # Never infer unknown academic requirements as fully satisfied
    if analysis.graduation_year_requirement == "Not specified":
        uncertainties.append("Graduation year eligibility not explicitly stated in listing.")
    if analysis.min_cgpa is None:
        uncertainties.append("Minimum CGPA threshold not specified.")
    return max(0, round(max_points * 0.7))


def _score_project_relevance(
    analysis: JobAnalysisResult,
    profile: CandidateProfile,
    max_points: int,
) -> tuple[int, list[str]]:
    target_skills = {_canonical_skill(s) for s in (*analysis.required_skills, *analysis.preferred_skills)}
    if not profile.projects:
        return 0, ["No projects listed in candidate profile."]

    best_ratio = 0.0
    notes: list[str] = []
    for proj in profile.projects:
        proj_skills = {_canonical_skill(t) for t in proj.technologies}
        overlap = proj_skills.intersection(target_skills) if target_skills else proj_skills
        if overlap:
            ratio = min(1.0, len(overlap) / max(1, min(len(target_skills), 4)))
            if proj.status == ProjectStatus.IN_PROGRESS:
                # Discount slightly vs completed work and label status explicitly
                ratio *= 0.85
                notes.append(
                    f"{proj.name} (In Progress; overlaps: {', '.join(sorted(overlap))})"
                )
            else:
                notes.append(
                    f"{proj.name} ({proj.status.value.title()}; overlaps: {', '.join(sorted(overlap))})"
                )
            best_ratio = max(best_ratio, ratio)

    if not notes:
        return round(max_points * 0.25), ["Projects use adjacent Java/web stack."]

    return min(max_points, round(best_ratio * max_points)), notes


def _score_practical_exposure(
    analysis: JobAnalysisResult,
    profile: CandidateProfile,
    max_points: int,
) -> tuple[int, list[str]]:
    req_lower = " ".join((*analysis.required_skills, *analysis.preferred_skills)).lower()
    points = 0
    notes: list[str] = []

    for fact in profile.verified_facts:
        lower = fact.lower()
        if "nptel" in lower and "java" in lower:
            points += round(max_points * 0.4) if "java" in req_lower or not req_lower else round(max_points * 0.2)
            notes.append("NPTEL Programming in Java Gold Certification")
        elif "leetcode" in lower:
            points += round(max_points * 0.4) if (
                "data structures" in req_lower or "dsa" in req_lower or "java" in req_lower or not req_lower
            ) else round(max_points * 0.2)
            notes.append("120+ LeetCode problems in Java (user-confirmed)")
        elif "hackathon" in lower:
            points += round(max_points * 0.2)
            notes.append("Hackathon Participant")

    return min(max_points, points), notes


def _score_location(
    job: Job,
    settings: Settings,
    max_points: int,
    uncertainties: list[str],
) -> tuple[int, str]:
    loc = job.location.strip().lower()
    priorities = [p.strip().lower() for p in settings.preferred_locations]

    if loc in priorities:
        rank = priorities.index(loc)
        factor = max(0.7, 1.0 - (rank * 0.1))
        return round(max_points * factor), f"Matches preferred location priority #{rank + 1} ({job.location})"
    if "remote" in loc and any("remote" in p for p in priorities):
        return round(max_points * 0.9), f"Remote-compatible ({job.location})"
    if loc in {"unknown", ""}:
        uncertainties.append("Job location not clearly stated.")
        return round(max_points * 0.3), "Location unknown"
    if settings.allow_other_india_locations:
        return round(max_points * 0.5), f"Selective Indian location ({job.location})"
    return 0, f"Outside preferred locations ({job.location})"


def _score_preferred_skills(
    preferred_skills: list[str],
    skill_index: dict[str, SkillEvidence],
    max_points: int,
) -> tuple[int, list[str]]:
    if not preferred_skills:
        return 0, []

    matched: list[str] = []
    for pref in preferred_skills:
        evidence = skill_index.get(_canonical_skill(pref))
        if evidence and evidence.proficiency != SkillProficiency.NOT_YET_DEMONSTRATED:
            matched.append(pref)

    ratio = len(matched) / len(preferred_skills)
    return min(max_points, round(ratio * max_points)), matched


def score_job_match(
    job: Job,
    analysis: JobAnalysisResult,
    profile: CandidateProfile,
    settings: Settings,
    filter_decision: FilterDecision | None = None,
) -> JobMatch:
    """Compute an explainable 100-point JobMatch enforcing hard eligibility overrides."""
    weights = settings.scoring_weights
    decision = filter_decision or evaluate_deterministic_filters(job, settings, profile)
    skill_index = _index_candidate_skills(profile)

    hard_failures: list[str] = list(decision.reasons)
    if analysis.eligibility_decision == EligibilityOutcome.INELIGIBLE:
        for ev in analysis.evidence:
            if ev not in hard_failures:
                hard_failures.append(ev)
        if not hard_failures:
            hard_failures.append("Structured job analysis marked candidate ineligible.")

    uncertainties: list[str] = list(analysis.uncertainties)
    for warn in decision.warnings:
        if warn not in uncertainties:
            uncertainties.append(warn)

    tech_pts, matched_req, gaps, tech_notes = _score_technical_skills(
        analysis.required_skills, skill_index, weights.technical_skill_match
    )
    acad_pts = _score_academic_eligibility(
        analysis,
        profile,
        settings,
        weights.academic_eligibility,
        hard_failures,
        uncertainties,
    )
    proj_pts, proj_notes = _score_project_relevance(
        analysis, profile, weights.project_relevance
    )
    exp_pts, exp_notes = _score_practical_exposure(
        analysis, profile, weights.experience_practical_exposure
    )
    loc_pts, loc_note = _score_location(
        job, settings, weights.location_availability, uncertainties
    )
    pref_pts, matched_pref = _score_preferred_skills(
        analysis.preferred_skills, skill_index, weights.preferred_qualifications
    )

    breakdown = ScoreBreakdown(
        technical_skill_match=tech_pts,
        academic_eligibility=acad_pts,
        project_relevance=proj_pts,
        experience_practical_exposure=exp_pts,
        location_availability=loc_pts,
        preferred_qualifications=pref_pts,
    )
    matched_all = list(dict.fromkeys([*matched_req, *matched_pref]))

    if hard_failures:
        eligibility = EligibilityOutcome.INELIGIBLE
        is_recommended = False
        explanation = (
            f"HARD ELIGIBILITY FAILURE: {'; '.join(hard_failures)}. "
            f"Raw component sum ({breakdown.total}/100) is overridden and this role is NOT recommended. "
            "Scores explain profile alignment only and never imply selection probability."
        )
    else:
        eligibility = (
            EligibilityOutcome.PARTIAL_UNCERTAIN
            if uncertainties or analysis.eligibility_decision == EligibilityOutcome.PARTIAL_UNCERTAIN
            else EligibilityOutcome.ELIGIBLE
        )
        is_recommended = True
        parts = [
            f"Fit score {breakdown.total}/100 ({eligibility.value}).",
            f"Skills: {', '.join(tech_notes) if tech_notes else 'none matched'}.",
            f"Projects: {', '.join(proj_notes)}.",
            f"Practice/Certs: {', '.join(exp_notes) if exp_notes else 'baseline profile'}.",
            f"Location: {loc_note}.",
        ]
        if gaps:
            parts.append(f"Missing required skills: {', '.join(gaps)}.")
        if uncertainties:
            parts.append(f"Uncertainties: {', '.join(uncertainties)}.")
        parts.append("Score explains profile alignment only and never implies selection probability.")
        explanation = " ".join(parts)

    return JobMatch(
        job_id=job.job_id,
        score=breakdown.total,
        eligibility=eligibility,
        is_recommended=is_recommended,
        hard_eligibility_failures=hard_failures,
        breakdown=breakdown,
        matched_skills=matched_all,
        gaps=gaps,
        uncertainties=uncertainties,
        explanation=explanation,
    )


def rank_matches(matches: list[JobMatch], limit: int) -> list[JobMatch]:
    """Return top eligible/recommended matches sorted by eligibility then fit score."""
    eligible = [m for m in matches if m.is_recommended and m.eligibility != EligibilityOutcome.INELIGIBLE]
    eligible.sort(
        key=lambda m: (
            1 if m.eligibility == EligibilityOutcome.ELIGIBLE else 0,
            m.score,
        ),
        reverse=True,
    )
    return eligible[:limit]
