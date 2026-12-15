"""Resume Evolution report assembly, snapshot, and Markdown persistence (PRD Section 8)."""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

from app.config.settings import Settings
from app.database.models import (
    CandidateProfile,
    EvolutionArtifacts,
    JobSkillDemand,
    LearningProgress,
    ResumeEvolutionReport,
)
from app.evolution.demand import (
    aggregate_role_trends,
    aggregate_skill_trends,
    build_location_summaries,
    build_role_demand_snapshots,
    filter_demand_records,
    sample_sizes,
)
from app.evolution.gaps import (
    build_learning_roadmap,
    build_skill_gaps,
    classify_candidate_status,
)
from app.evolution.skill_normalizer import canonicalize_skill, display_skill
from app.evolution.time_window import as_utc, resolve_window

_CONFIRMED_STATUSES = {"confirmed", "user_confirmed"}


def _md(value: object) -> str:
    """Escape a value for a Markdown table cell."""
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _format_window(report: ResumeEvolutionReport) -> str:
    return f"{report.window_start:%Y-%m-%d} to {report.window_end:%Y-%m-%d}"


def load_latest_evolution_report(
    output_dir: str | Path,
) -> ResumeEvolutionReport | None:
    """Load the most recently written Resume Evolution JSON report, if valid."""
    target = Path(output_dir) / "Resume-Evolution"
    if not target.is_dir():
        return None
    files = sorted(
        target.glob("*.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for path in files:
        try:
            return ResumeEvolutionReport.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            continue
    return None


def build_progress_since_previous(
    report: ResumeEvolutionReport,
    previous: ResumeEvolutionReport | None,
) -> list[str]:
    """Compare the current report with a prior report for the Friday summary."""
    if previous is None:
        return []

    lines = [
        f"Previous report {previous.report_id} covered "
        f"{previous.sample_size_unique_jobs} unique job(s) "
        f"({_format_window(previous)}); this run changed the sample by "
        f"{report.sample_size_unique_jobs - previous.sample_size_unique_jobs:+d} job(s)."
    ]

    previous_gaps = {canonicalize_skill(gap.skill) for gap in previous.gaps}
    current_gaps = {canonicalize_skill(gap.skill) for gap in report.gaps}
    new_gaps = sorted(display_skill(key) for key in current_gaps - previous_gaps)
    resolved_gaps = sorted(display_skill(key) for key in previous_gaps - current_gaps)
    if new_gaps:
        lines.append(f"New recurring gaps: {', '.join(new_gaps)}.")
    if resolved_gaps:
        lines.append(f"Gaps no longer recurring: {', '.join(resolved_gaps)}.")

    previous_progress = {
        canonicalize_skill(record.skill): record for record in previous.progress
    }
    changes: list[str] = []
    for record in report.progress:
        key = canonicalize_skill(record.skill)
        old = previous_progress.get(key)
        if old is None:
            changes.append(f"{record.skill}: newly recorded as {record.status.value}")
        elif old.status != record.status:
            changes.append(f"{record.skill}: {old.status.value} -> {record.status.value}")
    if changes:
        lines.append("Progress changes: " + "; ".join(changes) + ".")

    if len(lines) == 1:
        lines.append("No new recurring gaps or progress changes since the previous report.")
    return lines


def build_resume_evolution_report(
    records: list[JobSkillDemand],
    profile: CandidateProfile,
    settings: Settings,
    *,
    window_days: int | None = None,
    window_end: datetime | None = None,
    progress: list[LearningProgress] | None = None,
    report_id: str | None = None,
    weekly_summary: bool = False,
    previous_report: ResumeEvolutionReport | None = None,
) -> ResumeEvolutionReport:
    """Build a sample-sized, deduplicated Resume Evolution report."""
    window_start, resolved_end = resolve_window(
        window_end=window_end,
        window_days=window_days or settings.evolution_window_days,
    )
    window_records = filter_demand_records(records, window_start, resolved_end)
    unique_jobs, unique_employers, skill_mentions = sample_sizes(
        window_records, window_start, resolved_end
    )

    trends = aggregate_skill_trends(window_records, window_start, resolved_end)
    role_trends = aggregate_role_trends(window_records, window_start, resolved_end)
    role_demand = build_role_demand_snapshots(
        window_records, role_trends, window_start, resolved_end
    )
    location_job_counts, location_top_skills = build_location_summaries(
        window_records, window_start, resolved_end
    )

    gaps, excluded = build_skill_gaps(
        trends,
        window_records,
        profile,
        total_unique_jobs=unique_jobs,
        min_unique_jobs=settings.evolution_min_unique_jobs_for_gap,
        window_start=window_start,
        window_end=resolved_end,
    )

    candidate_skill_status = {}
    candidate_skill_confirmed = {}
    for trend in trends:
        status, is_confirmed = classify_candidate_status(profile, trend.skill)
        candidate_skill_status[trend.skill] = status
        candidate_skill_confirmed[trend.skill] = is_confirmed

    progress_records = list(progress or [])
    roadmap = build_learning_roadmap(
        gaps,
        progress_records,
        max_steps=settings.evolution_max_roadmap_steps,
        window_start=window_start,
        window_end=resolved_end,
    )

    notes: list[str] = []
    if unique_jobs == 0:
        notes.append(
            "No verified job descriptions were available in this window, so no market-trend "
            "claims are made."
        )
    else:
        notes.append(
            f"Sample: {unique_jobs} unique verified job(s) from {unique_employers} unique "
            f"employer(s); window {window_start:%Y-%m-%d} to {resolved_end:%Y-%m-%d}."
        )
        notes.append(
            "Demand counts deduplicate by job_id, so duplicate discovery sources do not inflate "
            "trends. Required and preferred skills are counted separately."
        )
    if excluded:
        notes.append(
            "Not recommended as learning priorities because they appeared in only one verified "
            f"job: {', '.join(sorted(excluded))}."
        )
    preferred_only = [gap.skill for gap in gaps if gap.mandatory_count == 0]
    if preferred_only:
        notes.append(
            "Preferred-only demand is not a mandatory eligibility blocker: "
            f"{', '.join(preferred_only)}."
        )
    unconfirmed = [
        skill.skill
        for skill in profile.skills
        if (skill.status or "").strip().lower() not in _CONFIRMED_STATUSES
    ]
    if unconfirmed:
        notes.append(
            f"{len(unconfirmed)} profile skill(s) are extracted but not user-confirmed and are "
            "treated as not yet resume-eligible: "
            f"{', '.join(sorted(unconfirmed))}."
        )
    if progress_records:
        notes.append(
            f"{len(progress_records)} user-confirmed learning progress record(s) loaded; progress "
            "is never updated automatically."
        )
    else:
        notes.append(
            "No user-confirmed learning progress records; all roadmap steps start at Not Started."
        )
    notes.append(
        "Resume changes: none. Resume Evolution never edits resumes or profiles, and a skill "
        "becomes resume-eligible only after the user confirms actual learning or implementation evidence."
    )

    report = ResumeEvolutionReport(
        report_id=report_id or f"evolution_{resolved_end:%Y%m%d}_{uuid.uuid4().hex[:8]}",
        generated_at=as_utc(window_end or resolved_end),
        window_start=window_start,
        window_end=resolved_end,
        sample_size_unique_jobs=unique_jobs,
        sample_size_unique_employers=unique_employers,
        sample_size_skill_mentions=skill_mentions,
        trends=trends,
        role_demand=role_demand,
        role_trends=role_trends,
        location_job_counts=location_job_counts,
        location_top_skills=location_top_skills,
        candidate_skill_status=candidate_skill_status,
        candidate_skill_confirmed=candidate_skill_confirmed,
        gaps=gaps,
        roadmap=roadmap,
        progress=progress_records,
        notes=notes,
        snapshot="",
    )
    if previous_report is not None:
        comparison = build_progress_since_previous(report, previous_report)
        report = report.model_copy(
            update={
                "previous_report_id": previous_report.report_id,
                "progress_since_previous": comparison,
                "notes": [*report.notes, *comparison],
            }
        )
    snapshot = build_evolution_snapshot(report, weekly=weekly_summary)
    return report.model_copy(update={"snapshot": snapshot})


def build_evolution_snapshot(
    report: ResumeEvolutionReport,
    *,
    weekly: bool = False,
) -> str:
    """Return a short, evidence-sized snapshot suitable for the main internship report."""
    if report.sample_size_unique_jobs == 0:
        return (
            "Resume Evolution: no verified job descriptions were available in this window, "
            "so no market-trend claims are made. No resume changes were made."
        )

    top_trends = [
        trend for trend in report.trends if trend.requirement_job_count > 0
    ][:3]
    top_text = ", ".join(
        f"{trend.skill} ({trend.requirement_job_count}/{report.sample_size_unique_jobs})"
        for trend in top_trends
    )
    parts = [
        f"Resume Evolution snapshot (sample: {report.sample_size_unique_jobs} unique jobs / "
        f"{report.sample_size_unique_employers} employers; {_format_window(report)}): "
        f"Top recurring requirements: {top_text or 'none explicitly listed'}."
    ]

    if report.gaps:
        shown = report.gaps[:3] if weekly else report.gaps[:1]
        for gap in shown:
            parts.append(
                f"Gap: {gap.skill} (priority {gap.priority_rank}; required in "
                f"{gap.mandatory_count}/{report.sample_size_unique_jobs} jobs; preferred in "
                f"{gap.preferred_count}; status {gap.candidate_status.value}). "
                f"Next task: {gap.learning_task}"
            )
        parts.append(
            "Do not add a gap skill to your resume until you complete and confirm the work."
        )
    else:
        parts.append(
            "No recurring unconfirmed skill gaps met the >=2-job threshold, so no learning "
            "priority is recommended from this sample."
        )

    if weekly and report.progress:
        progress_text = "; ".join(
            f"{record.skill}: {record.status.value}" for record in report.progress[:5]
        )
        parts.append(f"User-confirmed progress: {progress_text}.")

    if weekly and report.progress_since_previous:
        parts.append("Since previous report: " + " ".join(report.progress_since_previous))

    parts.append("No resume changes were made.")
    return " ".join(parts)


def render_evolution_markdown(report: ResumeEvolutionReport) -> str:
    """Render the complete Resume Evolution report as Markdown."""
    lines: list[str] = [
        f"# Resume Evolution Report — {report.generated_at:%Y-%m-%d}",
        "",
        f"> **Report ID**: `{report.report_id}`  ",
        f"> **Window**: {_format_window(report)}  ",
        f"> **Sample**: {report.sample_size_unique_jobs} unique verified job(s) from "
        f"{report.sample_size_unique_employers} unique employer(s)  ",
        "> **Safety**: This report never edits resumes or profiles. A skill becomes resume-eligible "
        "only after you confirm actual learning or implementation evidence.",
        "",
        "## 1. Sample & Method",
        "",
    ]
    for note in report.notes:
        lines.append(f"- {note}")

    lines.extend(
        [
            "",
            "## 2. Market Skill Trends",
            "",
        ]
    )
    if report.trends:
        lines.extend(
            [
                "| Skill | Candidate status | Unique jobs | Required | Preferred | Mentioned | Employers |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for trend in report.trends[:20]:
            status = report.candidate_skill_status.get(
                trend.skill, "NOT_YET_DEMONSTRATED"
            )
            status_text = status.value if hasattr(status, "value") else str(status)
            if not report.candidate_skill_confirmed.get(trend.skill, False):
                status_text += " (unconfirmed)"
            lines.append(
                f"| {_md(trend.skill)} | {_md(status_text)} | {trend.count_unique_jobs} | "
                f"{trend.mandatory_count} | {trend.preferred_count} | "
                f"{trend.mentioned_count} | {trend.count_unique_employers} |"
            )
        if len(report.trends) > 20:
            lines.append(
                f"| ... | | | | | | |"
            )
            lines.append(f"_Showing top 20 of {len(report.trends)} skills._")
    else:
        lines.append("No skill demand was extracted from the available sample.")

    lines.extend(["", "## 3. Role-Specific Demand", ""])
    if report.role_demand:
        for snapshot in report.role_demand:
            lines.extend(
                [
                    f"### {_md(snapshot.role_segment)} "
                    f"({snapshot.unique_jobs} job(s), {snapshot.unique_employers} employer(s))",
                    "",
                    f"- **Top required skills**: "
                    f"{', '.join(snapshot.top_required_skills) or 'None explicitly listed'}",
                    f"- **Top preferred skills**: "
                    f"{', '.join(snapshot.top_preferred_skills) or 'None explicitly listed'}",
                    "",
                ]
            )
    else:
        lines.extend(["No role-segmented demand is available.", ""])

    lines.extend(["## 4. Demand by Location", ""])
    if report.location_job_counts:
        lines.extend(
            [
                "| Location | Unique jobs | Top required skills |",
                "| --- | ---: | --- |",
            ]
        )
        for location, count in sorted(report.location_job_counts.items()):
            top = ", ".join(report.location_top_skills.get(location, [])) or "None explicitly listed"
            lines.append(f"| {_md(location)} | {count} | {_md(top)} |")
    else:
        lines.append("No location demand is available.")
    lines.append("")

    lines.extend(
        [
            "## 5. Candidate Gap Map",
            "",
            "Gaps are skills requested by recurring verified jobs but not yet evidenced in the "
            "confirmed candidate profile. Skills appearing in only one job are excluded.",
            "",
        ]
    )
    if report.gaps:
        lines.extend(
            [
                "| Rank | Skill | Candidate status | Required | Preferred | Employers | Priority | Effort |",
                "| ---: | --- | --- | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for gap in report.gaps:
            lines.append(
                f"| {gap.priority_rank} | {_md(gap.skill)} | {gap.candidate_status.value} | "
                f"{gap.mandatory_count} | {gap.preferred_count} | {gap.count_unique_employers} | "
                f"{gap.priority_score}/100 | {_md(gap.estimated_effort)} |"
            )
    else:
        lines.append(
            "No recurring unconfirmed skill gaps met the evidence threshold in this sample."
        )
    lines.append("")

    lines.extend(
        [
            "## 6. Priority Learning Roadmap",
            "",
            report.roadmap.direction_note,
            "",
        ]
    )
    if report.roadmap.steps:
        for step in report.roadmap.steps:
            lines.extend(
                [
                    f"### {step.rank}. {_md(step.skill)} — priority {step.priority_score}/100",
                    "",
                    f"- **Candidate status**: {step.candidate_status.value}",
                    f"- **Estimated effort**: {step.estimated_effort}",
                    f"- **Progress**: {step.progress_status.value} (user-confirmed only)",
                    f"- **Learning task**: {step.learning_task}",
                    f"- **Evidence-building action**: {step.evidence_building_action}",
                    f"- **Resume update suggestion**: {step.resume_update_suggestion}",
                    "",
                ]
            )
    else:
        lines.extend(
            [
                "No roadmap steps were generated. Continue strengthening existing Java/Spring Boot "
                "project evidence.",
                "",
            ]
        )

    lines.extend(["## 7. Progress Tracking", ""])
    if report.previous_report_id:
        lines.append(
            f"**Comparison with previous report** (`{report.previous_report_id}`):"
        )
        if report.progress_since_previous:
            lines.extend(f"- {line}" for line in report.progress_since_previous)
        else:
            lines.append("- No comparison data was available.")
        lines.append("")
    if report.progress:
        lines.extend(
            [
                "| Skill | Status | Evidence | User confirmed at |",
                "| --- | --- | --- | --- |",
            ]
        )
        for record in report.progress:
            confirmed_at = (
                f"{record.user_confirmed_at:%Y-%m-%d}" if record.user_confirmed_at else "Not recorded"
            )
            lines.append(
                f"| {_md(record.skill)} | {record.status.value} | "
                f"{_md(record.evidence or 'None recorded')} | {confirmed_at} |"
            )
    else:
        lines.append(
            "No user-confirmed progress updates are recorded. Every roadmap step starts at "
            "`Not Started`; the agent never advances progress automatically."
        )
    lines.append("")

    lines.extend(
        [
            "## 8. Safety & Integrity Notes",
            "",
            "- Resume Evolution never adds a newly demanded skill to a resume or profile automatically.",
            "- A skill becomes resume-eligible only after the user confirms actual learning or implementation evidence.",
            "- Preferred-only demand is not presented as mandatory eligibility.",
            "- Single-listing skills are not recommended as learning priorities.",
            "- Trend claims always show the unique-job/employer sample size and date window.",
            "- This report prioritises a coherent Java/backend direction instead of chasing every technology.",
            "",
        ]
    )
    return "\n".join(lines)


def write_evolution_report(
    report: ResumeEvolutionReport,
    output_dir: str | Path,
    *,
    run_id: str | None = None,
) -> EvolutionArtifacts:
    """Persist Markdown and JSON Resume Evolution artifacts under Resume-Evolution/."""
    target_dir = Path(output_dir) / "Resume-Evolution"
    target_dir.mkdir(parents=True, exist_ok=True)
    suffix = run_id or report.report_id
    date_part = report.generated_at.strftime("%Y-%m-%d")

    markdown_path = target_dir / f"Resume_Evolution_{date_part}_{suffix}.md"
    json_path = target_dir / f"Resume_Evolution_{date_part}_{suffix}.json"
    markdown_path.write_text(render_evolution_markdown(report), encoding="utf-8")
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    return EvolutionArtifacts(
        report_id=report.report_id,
        markdown_path=str(markdown_path),
        json_path=str(json_path),
        snapshot=report.snapshot,
    )
