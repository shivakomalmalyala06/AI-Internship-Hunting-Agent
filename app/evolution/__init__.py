"""Resume Evolution: skill demand aggregation, gap mapping, and roadmap (Phase 7)."""

from app.evolution.demand import (
    aggregate_role_trends,
    aggregate_skill_trends,
    build_job_skill_demand,
    classify_role_segment,
    dedupe_demand_records,
    filter_demand_records,
)
from app.evolution.gaps import (
    build_job_evolution_note,
    build_learning_roadmap,
    build_skill_gaps,
    classify_candidate_status,
)
from app.evolution.progress import (
    apply_progress_updates,
    load_learning_progress,
    progress_for_skill,
    save_learning_progress,
)
from app.evolution.report import (
    build_evolution_snapshot,
    build_progress_since_previous,
    build_resume_evolution_report,
    load_latest_evolution_report,
    render_evolution_markdown,
    write_evolution_report,
)
from app.evolution.skill_normalizer import (
    canonicalize_skill,
    display_skill,
    extract_skills_from_text,
    normalize_skill_list,
)

__all__ = [
    "aggregate_role_trends",
    "aggregate_skill_trends",
    "apply_progress_updates",
    "build_evolution_snapshot",
    "build_job_evolution_note",
    "build_job_skill_demand",
    "build_learning_roadmap",
    "build_progress_since_previous",
    "build_resume_evolution_report",
    "build_skill_gaps",
    "canonicalize_skill",
    "classify_candidate_status",
    "classify_role_segment",
    "dedupe_demand_records",
    "display_skill",
    "extract_skills_from_text",
    "filter_demand_records",
    "load_learning_progress",
    "load_latest_evolution_report",
    "normalize_skill_list",
    "progress_for_skill",
    "render_evolution_markdown",
    "save_learning_progress",
    "write_evolution_report",
]
