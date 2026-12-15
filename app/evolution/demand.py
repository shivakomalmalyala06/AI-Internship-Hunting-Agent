"""Job skill-demand normalisation and deduplicated aggregation (PRD Section 8.2)."""

from __future__ import annotations

from datetime import datetime

from app.database.models import (
    Job,
    JobAnalysisResult,
    JobMatch,
    JobSkillDemand,
    RoleDemandSnapshot,
    SkillTrend,
)
from app.evolution.skill_normalizer import (
    canonicalize_skill,
    display_skill,
    extract_skills_from_text,
    normalize_skill_list,
)
from app.evolution.time_window import as_utc

RELEVANT_ROLE_SEGMENTS: tuple[str, ...] = (
    "Java Backend",
    "Spring Boot",
    "Full Stack",
    "SDE / Software Engineer",
)


def _segment_for_text(text: str) -> str | None:
    lowered = text.lower()
    if any(token in lowered for token in ("full stack", "full-stack", "fullstack")):
        return "Full Stack"
    if any(token in lowered for token in ("spring boot", "springboot", "spring-boot")):
        return "Spring Boot"
    if "java" in lowered:
        return "Java Backend"
    if any(
        token in lowered
        for token in ("sde", "software engineer", "software developer", "software intern")
    ):
        return "SDE / Software Engineer"
    return None


def classify_role_segment(title: str, description: str = "") -> str:
    """Map a job title/description to a stable target-role segment.

    The title is authoritative; the description is used only when the title itself
    does not identify a segment, so a Spring Boot mention in a description cannot
    relabel a generic Software Engineer Intern role.
    """
    title_segment = _segment_for_text(title)
    if title_segment is not None:
        return title_segment

    title_lower = title.lower()
    if any(token in title_lower for token in ("backend", "back-end", "back end")):
        if "java" in f"{title} {description}".lower():
            return "Java Backend"

    description_segment = _segment_for_text(description)
    if description_segment is not None:
        return description_segment
    return "Other Software"


def _skill_keys(skills: list[str]) -> set[str]:
    return {key for key in (canonicalize_skill(s) for s in skills) if key}


def _strip_known(skills: list[str], known_keys: set[str]) -> list[str]:
    return [s for s in skills if canonicalize_skill(s) not in known_keys]


def build_job_skill_demand(
    job: Job,
    analysis: JobAnalysisResult,
    match: JobMatch | None = None,
) -> JobSkillDemand:
    """Create a normalised demand record from one verified, analysed job."""
    required = normalize_skill_list(analysis.required_skills)
    required_keys = _skill_keys(required)

    preferred = _strip_known(normalize_skill_list(analysis.preferred_skills), required_keys)
    preferred_keys = _skill_keys(preferred)

    extracted_text = f"{job.description}\n{' '.join(analysis.responsibilities)}"
    mentioned = _strip_known(
        extract_skills_from_text(extracted_text),
        required_keys | preferred_keys,
    )

    return JobSkillDemand(
        job_id=job.job_id,
        company=job.company,
        role_title=job.title,
        role_segment=classify_role_segment(job.title, job.description),
        location=job.location or "Unknown",
        required_skills=required,
        preferred_skills=preferred,
        mentioned_skills=mentioned,
        responsibilities=list(analysis.responsibilities),
        is_recommended=match.is_recommended if match is not None else True,
        analyzed_at=as_utc(job.discovered_at),
    )


def dedupe_demand_records(records: list[JobSkillDemand]) -> list[JobSkillDemand]:
    """Merge duplicate discovery sources by job_id so demand is never double-counted."""
    merged: dict[str, JobSkillDemand] = {}
    for record in records:
        existing = merged.get(record.job_id)
        if existing is None:
            merged[record.job_id] = record.model_copy(deep=True)
            continue

        required = normalize_skill_list([*existing.required_skills, *record.required_skills])
        required_keys = _skill_keys(required)
        preferred = _strip_known(
            normalize_skill_list([*existing.preferred_skills, *record.preferred_skills]),
            required_keys,
        )
        preferred_keys = _skill_keys(preferred)
        mentioned = _strip_known(
            normalize_skill_list([*existing.mentioned_skills, *record.mentioned_skills]),
            required_keys | preferred_keys,
        )

        merged[record.job_id] = existing.model_copy(
            update={
                "required_skills": required,
                "preferred_skills": preferred,
                "mentioned_skills": mentioned,
                "responsibilities": list(
                    dict.fromkeys([*existing.responsibilities, *record.responsibilities])
                ),
                "is_recommended": existing.is_recommended or record.is_recommended,
                "analyzed_at": max(as_utc(existing.analyzed_at), as_utc(record.analyzed_at)),
            }
        )

    return sorted(merged.values(), key=lambda rec: (as_utc(rec.analyzed_at), rec.job_id))


def filter_demand_records(
    records: list[JobSkillDemand],
    window_start: datetime,
    window_end: datetime,
) -> list[JobSkillDemand]:
    """Filter to an inclusive date window and deduplicate by job_id."""
    start = as_utc(window_start)
    end = as_utc(window_end)
    in_window = [
        record for record in records if start <= as_utc(record.analyzed_at) <= end
    ]
    return dedupe_demand_records(in_window)


def _aggregate(
    window_records: list[JobSkillDemand],
    *,
    role_segment: str,
    window_start: datetime,
    window_end: datetime,
) -> list[SkillTrend]:
    employer_by_job = {record.job_id: record.company for record in window_records}
    skill_jobs: dict[str, dict[str, set[str]]] = {}

    for record in window_records:
        required = _skill_keys(record.required_skills)
        preferred = _skill_keys(record.preferred_skills) - required
        mentioned = _skill_keys(record.mentioned_skills) - required - preferred

        for key in required | preferred | mentioned:
            entry = skill_jobs.setdefault(
                key,
                {"required": set(), "preferred": set(), "mentioned": set()},
            )
            if key in required:
                entry["required"].add(record.job_id)
            elif key in preferred:
                entry["preferred"].add(record.job_id)
            else:
                entry["mentioned"].add(record.job_id)

    trends: list[SkillTrend] = []
    for key, entry in skill_jobs.items():
        all_jobs = entry["required"] | entry["preferred"] | entry["mentioned"]
        requirement_jobs = entry["required"] | entry["preferred"]
        trends.append(
            SkillTrend(
                skill=display_skill(key),
                role_segment=role_segment,
                count_unique_jobs=len(all_jobs),
                mandatory_count=len(entry["required"]),
                preferred_count=len(entry["preferred"]),
                mentioned_count=len(entry["mentioned"]),
                requirement_job_count=len(requirement_jobs),
                count_unique_employers=len({employer_by_job[job_id] for job_id in all_jobs}),
                window_start=as_utc(window_start),
                window_end=as_utc(window_end),
            )
        )

    trends.sort(
        key=lambda trend: (
            -trend.requirement_job_count,
            -trend.mandatory_count,
            -trend.count_unique_jobs,
            trend.skill.lower(),
        )
    )
    return trends


def aggregate_skill_trends(
    records: list[JobSkillDemand],
    window_start: datetime,
    window_end: datetime,
    *,
    role_segment: str = "ALL",
) -> list[SkillTrend]:
    """Aggregate demand across unique job IDs, separating mandatory and preferred skills."""
    window_records = filter_demand_records(records, window_start, window_end)
    return _aggregate(
        window_records,
        role_segment=role_segment,
        window_start=window_start,
        window_end=window_end,
    )


def aggregate_role_trends(
    records: list[JobSkillDemand],
    window_start: datetime,
    window_end: datetime,
) -> dict[str, list[SkillTrend]]:
    """Build separate skill trends for every role segment present in the window."""
    window_records = filter_demand_records(records, window_start, window_end)
    segments = sorted({record.role_segment for record in window_records})
    return {
        segment: _aggregate(
            [record for record in window_records if record.role_segment == segment],
            role_segment=segment,
            window_start=window_start,
            window_end=window_end,
        )
        for segment in segments
    }


def build_role_demand_snapshots(
    records: list[JobSkillDemand],
    role_trends: dict[str, list[SkillTrend]],
    window_start: datetime,
    window_end: datetime,
) -> list[RoleDemandSnapshot]:
    """Summarise job counts and top skills for each role segment."""
    window_records = filter_demand_records(records, window_start, window_end)
    snapshots: list[RoleDemandSnapshot] = []
    for segment in sorted(role_trends):
        segment_records = [
            record for record in window_records if record.role_segment == segment
        ]
        trends = role_trends[segment]
        snapshots.append(
            RoleDemandSnapshot(
                role_segment=segment,
                unique_jobs=len(segment_records),
                unique_employers=len({record.company for record in segment_records}),
                top_required_skills=[
                    trend.skill for trend in trends if trend.mandatory_count > 0
                ][:5],
                top_preferred_skills=[
                    trend.skill for trend in trends if trend.preferred_count > 0
                ][:5],
                window_start=as_utc(window_start),
                window_end=as_utc(window_end),
            )
        )
    return snapshots


def build_location_summaries(
    records: list[JobSkillDemand],
    window_start: datetime,
    window_end: datetime,
) -> tuple[dict[str, int], dict[str, list[str]]]:
    """Return per-location job counts and top required skills."""
    window_records = filter_demand_records(records, window_start, window_end)
    job_counts: dict[str, int] = {}
    top_skills: dict[str, list[str]] = {}

    for location in sorted({record.location or "Unknown" for record in window_records}):
        location_records = [
            record for record in window_records if (record.location or "Unknown") == location
        ]
        job_counts[location] = len(location_records)
        counts: dict[str, int] = {}
        for record in location_records:
            for key in _skill_keys(record.required_skills):
                counts[key] = counts.get(key, 0) + 1
        ordered = sorted(counts.items(), key=lambda item: (-item[1], display_skill(item[0]).lower()))
        top_skills[location] = [display_skill(key) for key, _ in ordered[:3]]

    return job_counts, top_skills


def sample_sizes(
    records: list[JobSkillDemand],
    window_start: datetime,
    window_end: datetime,
) -> tuple[int, int, int]:
    """Return unique jobs, unique employers, and total skill-demand entries."""
    window_records = filter_demand_records(records, window_start, window_end)
    skill_mentions = sum(
        len(record.required_skills)
        + len(record.preferred_skills)
        + len(record.mentioned_skills)
        for record in window_records
    )
    return (
        len(window_records),
        len({record.company for record in window_records}),
        skill_mentions,
    )
