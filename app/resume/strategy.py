"""Job-specific resume content planning and claim-ledger enforcement (PRD Sections 5.9, 7.2, 7.5)."""

from __future__ import annotations

import hashlib

from app.database.models import (
    ClaimVerificationStatus,
    Job,
    JobAnalysisResult,
    JobMatch,
    ProjectFact,
    ProjectStatus,
    ResumeClaim,
    ResumePlan,
)
from app.resume.profile_store import CanonicalProfileBundle

FORBIDDEN_FILLER_PHRASES: tuple[str, ...] = (
    "hardworking",
    "passionate",
    "quick learner",
    "team player",
    "good knowledge",
)

_UNCLAIMED_TECH_GUARD: tuple[str, ...] = (
    "kubernetes",
    "docker",
    "kafka",
    "aws",
    "azure",
    "gcp",
    "microservices",
    "graphql",
    "redis",
    "mongodb",
    "python",
    "typescript",
    "node.js",
)

_CATEGORY_ORDER: tuple[str, ...] = (
    "Programming",
    "Backend",
    "Frontend",
    "Database",
    "CS Fundamentals",
    "Tools",
    "AI / Cloud",
)


def _claim_id(section: str, text: str) -> str:
    digest = hashlib.sha256(f"{section}|{text.strip().lower()}".encode("utf-8")).hexdigest()[:10]
    return f"claim_{section}_{digest}"


def _canonical_category(raw_category: str) -> str:
    lower = raw_category.lower()
    if "backend" in lower:
        return "Backend"
    if "frontend" in lower:
        return "Frontend"
    if "database" in lower and "programming" not in lower:
        return "Database"
    if "programming" in lower:
        return "Programming"
    if "fundamental" in lower:
        return "CS Fundamentals"
    if "tool" in lower:
        return "Tools"
    return "AI / Cloud"


def _normalize_skill_token(skill: str) -> str:
    return skill.strip().lower()


def _order_projects_by_relevance(
    projects: list[ProjectFact],
    target_skills: set[str],
) -> list[ProjectFact]:
    def score_proj(proj: ProjectFact) -> tuple[int, int]:
        overlap = len({_normalize_skill_token(t) for t in proj.technologies} & target_skills)
        completed_bonus = 1 if proj.status == ProjectStatus.COMPLETED else 0
        return (overlap, completed_bonus)

    return sorted(projects, key=score_proj, reverse=True)


def build_resume_plan(
    job: Job,
    match: JobMatch,
    analysis: JobAnalysisResult,
    bundle: CanonicalProfileBundle,
) -> ResumePlan:
    """Create a tailored, evidence-backed ResumePlan for a specific internship."""
    profile = bundle.profile
    target_tokens = {
        _normalize_skill_token(s)
        for s in (*analysis.required_skills, *analysis.preferred_skills, *match.matched_skills)
    }

    # Build skill groups prioritizing job-aligned verified profile skills first
    grouped: dict[str, list[str]] = {cat: [] for cat in _CATEGORY_ORDER}
    for sk in profile.skills:
        cat = _canonical_category(sk.category)
        grouped.setdefault(cat, []).append(sk.skill)

    prioritized_groups: dict[str, list[str]] = {}
    for cat in _CATEGORY_ORDER:
        items = grouped.get(cat, [])
        if not items:
            continue
        ordered = sorted(
            items,
            key=lambda s: (0 if _normalize_skill_token(s) in target_tokens else 1, items.index(s)),
        )
        prioritized_groups[cat] = ordered

    # Highlight up to 5 verified matching skills in summary
    verified_matched = [
        sk.skill
        for sk in profile.skills
        if _normalize_skill_token(sk.skill) in target_tokens
    ][:5]
    if not verified_matched:
        verified_matched = [sk.skill for sk in profile.skills[:4]]

    ordered_projects = _order_projects_by_relevance(profile.projects, target_tokens)
    if ordered_projects:
        lead_proj = ordered_projects[0]
        if lead_proj.status == ProjectStatus.IN_PROGRESS:
            project_phrase = f"Developing {lead_proj.name} (In Progress)"
        else:
            project_phrase = f"Built {lead_proj.name}"
    else:
        project_phrase = "Built Java and full-stack software engineering projects"

    btech_ed = next(
        (ed for ed in profile.education if "b.tech" in ed.degree.lower()),
        profile.education[0] if profile.education else None,
    )
    grad_phrase = (
        f"B.Tech CSE student (expected graduation {btech_ed.expected_graduation_year})"
        if btech_ed and btech_ed.expected_graduation_year
        else profile.headline
    )

    summary = (
        f"{grad_phrase} focused on {', '.join(verified_matched)} development, "
        f"targeting {job.title} responsibilities. "
        f"{project_phrase} and practiced Data Structures & Algorithms in Java across 120+ LeetCode problems."
    )

    education_lines: list[str] = []
    for ed in profile.education:
        cgpa_part = f" | CGPA: {ed.cgpa}/10" if ed.cgpa is not None else ""
        grad_part = (
            f" | Expected Graduation: {ed.expected_graduation_year}"
            if ed.expected_graduation_year and ed.status.lower() == "in progress"
            else ""
        )
        education_lines.append(
            f"{ed.degree} — {ed.institution} ({ed.period}){cgpa_part}{grad_part}"
        )

    cert_lines = [
        fact
        for fact in profile.verified_facts
        if "mind os is currently in progress" not in fact.lower()
    ]

    # Build claim ledger mapping every statement to its profile fact/source
    claims: list[ResumeClaim] = [
        ResumeClaim(
            claim_id=_claim_id("summary", summary),
            section="summary",
            text=summary,
            support_source=profile.source,
            support_fact_id="profile_summary_verified",
            status=ClaimVerificationStatus.SUPPORTED,
        )
    ]

    for cat, skills_list in prioritized_groups.items():
        skill_text = f"{cat}: {', '.join(skills_list)}"
        claims.append(
            ResumeClaim(
                claim_id=_claim_id("skills", skill_text),
                section="skills",
                text=skill_text,
                support_source=profile.source,
                support_fact_id=f"skills:{cat}",
                status=ClaimVerificationStatus.SUPPORTED,
            )
        )

    for proj in ordered_projects:
        status_label = "In Progress" if proj.status == ProjectStatus.IN_PROGRESS else "Completed"
        proj_claim_text = (
            f"{proj.name} ({status_label}) — {proj.summary} "
            f"Technologies: {', '.join(proj.technologies)}."
        )
        claims.append(
            ResumeClaim(
                claim_id=_claim_id("projects", proj.name),
                section="projects",
                text=proj_claim_text,
                support_source=proj.source,
                support_fact_id=f"project:{proj.name}",
                status=ClaimVerificationStatus.SUPPORTED,
            )
        )

    for ed_line in education_lines:
        claims.append(
            ResumeClaim(
                claim_id=_claim_id("education", ed_line),
                section="education",
                text=ed_line,
                support_source=profile.source,
                support_fact_id="education_verified",
                status=ClaimVerificationStatus.SUPPORTED,
            )
        )

    for cert in cert_lines:
        claims.append(
            ResumeClaim(
                claim_id=_claim_id("achievements", cert),
                section="achievements",
                text=cert,
                support_source=profile.source,
                support_fact_id="achievement_verified",
                status=ClaimVerificationStatus.SUPPORTED,
            )
        )

    plan = ResumePlan(
        job_id=job.job_id,
        company=job.company,
        role_title=job.title,
        candidate_name=profile.name,
        headline=profile.headline,
        summary=summary,
        skill_groups=prioritized_groups,
        selected_projects=ordered_projects,
        education_lines=education_lines,
        certification_achievement_lines=cert_lines,
        claims=claims,
    )
    return verify_claim_ledger(plan, bundle)


def verify_claim_ledger(
    plan: ResumePlan,
    bundle: CanonicalProfileBundle,
) -> ResumePlan:
    """Audit all claims against verified profile evidence and strip unsupported claims."""
    verified_plan = plan.model_copy(deep=True)
    profile = bundle.profile

    confirmed_skill_names = {sk.skill.lower() for sk in profile.skills}
    confirmed_project_map = {p.name.lower(): p for p in profile.projects}
    confirmed_fact_ids = {f.fact_id for f in bundle.facts}
    confirmed_ed_tokens = {ed.degree.lower() for ed in profile.education}
    confirmed_ver_facts = {vf.lower() for vf in profile.verified_facts}

    kept_claims: list[ResumeClaim] = []
    removed_claims: list[ResumeClaim] = list(verified_plan.removed_unsupported_claims)

    for claim in verified_plan.claims:
        lower = claim.text.lower()
        unsupported_reason = ""

        # 1. Forbid generic filler phrases
        for filler in FORBIDDEN_FILLER_PHRASES:
            if filler in lower:
                unsupported_reason = f"Contains forbidden generic filler phrase: {filler}"
                break

        # 2. Forbid technologies not present in candidate's verified profile skills
        if not unsupported_reason:
            for tech in _UNCLAIMED_TECH_GUARD:
                if tech in lower and tech not in confirmed_skill_names:
                    unsupported_reason = f"References unconfirmed technology not in profile: {tech}"
                    break

        # 3. Verify Mind OS is never mislabelled as completed when IN_PROGRESS
        if not unsupported_reason and "mind os" in lower:
            mind_os = confirmed_project_map.get("mind os")
            if mind_os and mind_os.status == ProjectStatus.IN_PROGRESS:
                if "in progress" not in lower or "completed mind os" in lower:
                    unsupported_reason = "Mind OS must be explicitly labelled In Progress."

        # 4. Verify claim support source exists
        if not unsupported_reason and not claim.support_source:
            unsupported_reason = "Missing source provenance for claim."

        # 5. For achievement/education claims without synthetic bypass IDs, verify against profile
        if not unsupported_reason and claim.section == "achievements":
            if (
                claim.support_fact_id not in confirmed_fact_ids
                and lower not in confirmed_ver_facts
            ):
                unsupported_reason = "Achievement claim not backed by verified profile facts."

        if not unsupported_reason and claim.section == "education":
            if (
                claim.support_fact_id not in confirmed_fact_ids
                and not any(deg in lower for deg in confirmed_ed_tokens)
            ):
                unsupported_reason = "Education claim not backed by verified profile education."

        if unsupported_reason:
            removed_claims.append(
                claim.model_copy(
                    update={
                        "status": ClaimVerificationStatus.UNSUPPORTED_REMOVED,
                        "support_source": f"REMOVED: {unsupported_reason}",
                    }
                )
            )
            # Also strip removed statement from rendered sections
            if claim.section == "achievements":
                verified_plan.certification_achievement_lines = [
                    line
                    for line in verified_plan.certification_achievement_lines
                    if line != claim.text
                ]
            elif claim.section == "education":
                verified_plan.education_lines = [
                    line for line in verified_plan.education_lines if line != claim.text
                ]
            elif claim.section == "projects":
                verified_plan.selected_projects = [
                    proj
                    for proj in verified_plan.selected_projects
                    if proj.name.lower() not in lower
                ]
            elif claim.section == "summary":
                verified_plan.summary = ""
        else:
            kept_claims.append(claim)

    verified_plan.claims = kept_claims
    verified_plan.removed_unsupported_claims = removed_claims
    return verified_plan
