"""Controlled SHIVA_PROFESSIONAL_IDENTITY.md generator (PRD Section 7.1 & 7.2)."""

from __future__ import annotations

from pathlib import Path

from app.config.settings import Settings
from app.database.models import ConfirmationStatus, ProjectStatus
from app.resume.profile_store import CanonicalProfileBundle

DEFAULT_IDENTITY_PATH = Path("SHIVA_PROFESSIONAL_IDENTITY.md")


def render_professional_identity_markdown(
    bundle: CanonicalProfileBundle,
    settings: Settings | None = None,
) -> str:
    """Render SHIVA_PROFESSIONAL_IDENTITY.md with source and confirmation tags."""
    profile = bundle.profile
    roles = (
        ", ".join(settings.target_roles)
        if settings
        else "Java Developer Intern, Java Backend Intern, Spring Boot Intern, Full Stack Intern, SDE Intern"
    )
    locations = (
        " > ".join(settings.preferred_locations)
        if settings
        else "Hyderabad > Remote India > Bengaluru"
    )

    lines: list[str] = [
        f"# Professional Identity — {profile.name}",
        "",
        "> **Controlled Source Document (Private / Gitignored)**  ",
        f"> **Profile Version**: `{profile.version}` | **Source**: `{profile.source}`  ",
        f"> **Headline**: {profile.headline}",
        "",
        "---",
        "",
        "## 1. Preferred Role Direction & Search Preferences",
        f"- **Target Roles**: {roles} `[Status: CONFIRMED | Source: PRD Section 4]`",
        f"- **Location Priority**: {locations} `[Status: CONFIRMED | Source: PRD Section 4]`",
        "- **Application Mode**: Manual user approval only; never auto-apply `[Status: CONFIRMED | Source: PRD Section 3.2]`",
        "",
        "## 2. Education",
    ]

    for ed in profile.education:
        grad_note = f"; expected graduation {ed.expected_graduation_year}" if ed.expected_graduation_year else ""
        cgpa_note = f"; CGPA {ed.cgpa}/10" if ed.cgpa is not None else ""
        lines.append(
            f"- **{ed.degree}** — {ed.institution} ({ed.period}{cgpa_note}{grad_note}; status: {ed.status}) "
            f"`[Status: CONFIRMED | Source: {ed.source}]`"
        )

    lines.extend(["", "## 3. Verified Technical Strengths & Exposure"])
    for sk in profile.skills:
        lines.append(
            f"- **{sk.skill}** ({sk.category}) — Proficiency: `{sk.proficiency.value}` | "
            f"Evidence: {sk.evidence} `[Status: {sk.status} | Source: {sk.source}]`"
        )

    lines.extend(["", "## 4. Project Contributions"])
    for proj in profile.projects:
        status_note = (
            "IN_PROGRESS (preserve in-progress status unless user confirms completion)"
            if proj.status == ProjectStatus.IN_PROGRESS
            else proj.status.value
        )
        tech_list = ", ".join(proj.technologies)
        lines.append(
            f"- **{proj.name}** (`{status_note}`) — {proj.summary} "
            f"Tech: {tech_list}. `[Source: {proj.source}]`"
        )
        for feat in proj.verified_features:
            lines.append(f"  - Verified feature: {feat}")

    lines.extend(["", "## 5. Certifications & Evidence-Backed Accomplishments"])
    for vf in profile.verified_facts:
        lines.append(f"- {vf} `[Status: CONFIRMED | Source: {profile.source}]`")

    lines.extend(
        [
            "",
            "## 6. Writing Quality Principles (PRD Section 7.2)",
            "- Avoid generic filler such as `hardworking`, `passionate`, `quick learner`, `team player`, or `good knowledge` without concrete evidence.",
            "- Use precise technical descriptions: `action + implementation + technical context + verified outcome`.",
            "- Use quantitative metrics only when supplied and verified by the candidate.",
            "- Never copy job description sentences verbatim; never claim expertise when evidence only shows exposure or ongoing learning.",
            "",
            "## 7. Current Learning Areas & Items Flagged for User Review",
        ]
    )

    flagged = [
        fact
        for fact in bundle.facts
        if fact.confirmation_status == ConfirmationStatus.AMBIGUOUS_NEEDS_REVIEW
    ]
    if flagged:
        for fact in flagged:
            lines.append(
                f"- `{fact.fact_id}` ({fact.category}): {fact.text} — "
                f"**Review note**: {fact.ambiguity_reason} `[Source: {fact.source_file}]`"
            )
    else:
        lines.append("- No unconfirmed or ambiguous facts currently pending review.")

    lines.append("")
    return "\n".join(lines)


def write_professional_identity_file(
    bundle: CanonicalProfileBundle,
    *,
    output_path: str | Path = DEFAULT_IDENTITY_PATH,
    settings: Settings | None = None,
) -> Path:
    """Write SHIVA_PROFESSIONAL_IDENTITY.md to disk (gitignored private file)."""
    target = Path(output_path)
    content = render_professional_identity_markdown(bundle, settings=settings)
    target.write_text(content, encoding="utf-8")
    return target
