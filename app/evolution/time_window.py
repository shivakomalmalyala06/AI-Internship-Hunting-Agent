"""Timezone-safe helpers for Resume Evolution rolling windows (PRD Section 8.2)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def as_utc(value: datetime) -> datetime:
    """Return a timezone-aware UTC datetime, treating naive values as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def resolve_window(
    *,
    window_end: datetime | None = None,
    window_days: int = 30,
) -> tuple[datetime, datetime]:
    """Resolve an inclusive rolling window ending at ``window_end``."""
    end = as_utc(window_end or datetime.now(timezone.utc))
    start = end - timedelta(days=max(1, window_days))
    return start, end
