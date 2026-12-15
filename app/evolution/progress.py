"""User-confirmed learning progress storage for Resume Evolution (PRD Sections 8.3-8.4)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.database.models import LearningProgress, LearningStatus
from app.evolution.skill_normalizer import canonicalize_skill, display_skill

DEFAULT_LEARNING_PROGRESS_PATH = Path("data/private/learning_progress.json")

_EVIDENCE_REQUIRED_STATUSES = {LearningStatus.IMPLEMENTED, LearningStatus.DEMONSTRATED}


def _validate_user_confirmed_record(record: LearningProgress) -> None:
    if record.user_confirmed_at is None:
        raise ValueError(
            "Learning progress updates require explicit user_confirmed_at; "
            "the agent never marks progress automatically."
        )
    if record.status in _EVIDENCE_REQUIRED_STATUSES and not record.evidence.strip():
        raise ValueError(
            f"Status '{record.status.value}' requires a non-empty evidence note."
        )


def load_learning_progress(
    path: str | Path = DEFAULT_LEARNING_PROGRESS_PATH,
) -> list[LearningProgress]:
    """Load user-confirmed progress records; return an empty list when absent."""
    target = Path(path)
    if not target.is_file():
        return []
    # utf-8-sig tolerates a BOM if the private file was edited by hand on Windows.
    raw = json.loads(target.read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict):
        raw = raw.get("progress", [])
    if not isinstance(raw, list):
        raise ValueError("Learning progress file must contain a JSON list or a 'progress' list.")
    records = [LearningProgress.model_validate(item) for item in raw]
    for record in records:
        _validate_user_confirmed_record(record)
    return records


def save_learning_progress(
    records: list[LearningProgress],
    path: str | Path = DEFAULT_LEARNING_PROGRESS_PATH,
) -> Path:
    """Persist user-confirmed progress records to a private gitignored JSON file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = [record.model_dump(mode="json") for record in records]
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target


def apply_progress_updates(
    existing: list[LearningProgress],
    updates: list[LearningProgress],
    *,
    now: datetime | None = None,
) -> list[LearningProgress]:
    """Merge explicit user-confirmed progress updates without automatic status changes.

    Every update must carry ``user_confirmed_at``. Implemented/Demonstrated statuses
    also require a non-empty evidence note so the agent never invents progress.
    """
    merged: dict[str, LearningProgress] = {
        canonicalize_skill(record.skill): record.model_copy(deep=True)
        for record in existing
        if canonicalize_skill(record.skill)
    }

    for update in updates:
        key = canonicalize_skill(update.skill)
        if not key:
            raise ValueError("Learning progress update is missing a skill name.")
        if update.user_confirmed_at is None:
            raise ValueError(
                "Learning progress updates require explicit user_confirmed_at; "
                "the agent never marks progress automatically."
            )
        if update.status in _EVIDENCE_REQUIRED_STATUSES and not update.evidence.strip():
            raise ValueError(
                f"Status '{update.status.value}' requires a non-empty evidence note."
            )

        merged[key] = LearningProgress(
            skill=display_skill(update.skill),
            status=update.status,
            evidence=update.evidence.strip(),
            user_confirmed_at=update.user_confirmed_at or now or datetime.now(timezone.utc),
        )

    return sorted(merged.values(), key=lambda record: record.skill.lower())


def progress_for_skill(
    records: list[LearningProgress],
    skill: str,
) -> LearningProgress | None:
    """Return the user-confirmed progress record for a skill, if present."""
    key = canonicalize_skill(skill)
    for record in records:
        if canonicalize_skill(record.skill) == key:
            return record
    return None
