"""Execution run context and operational metrics tracking."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.utils.logging import redact_pii_text


def generate_run_id(now: datetime | None = None) -> str:
    """Generate a unique, sortable run identifier for observability."""
    ts = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    suffix = uuid.uuid4().hex[:8]
    return f"run_{ts}_{suffix}"


@dataclass
class RunContext:
    """Mutable run-scoped counters and error records for a single agent execution."""

    run_id: str = field(default_factory=generate_run_id)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: datetime | None = None
    mode: str = "mock"
    discovered_count: int = 0
    deduplicated_count: int = 0
    verified_count: int = 0
    rejected_count: int = 0
    recommended_count: int = 0
    generated_pdf_count: int = 0
    generated_docx_count: int = 0
    validation_failure_count: int = 0
    evolution_trend_count: int = 0
    evolution_gap_count: int = 0
    history_skipped_count: int = 0
    drive_upload_count: int = 0
    delivery_failure_count: int = 0
    gemini_calls_used: int = 0
    firecrawl_calls_used: int = 0
    quota_status: str = "ok"
    errors: list[dict[str, str]] = field(default_factory=list)
    redaction_terms: tuple[str, ...] = ()

    def record_error(self, stage: str, category: str, message: str) -> None:
        """Record a structured, secret/PII-redacted error message."""
        safe_message = redact_pii_text(str(message), self.redaction_terms)[:500]
        self.errors.append(
            {
                "stage": stage,
                "category": category,
                "message": safe_message,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )

    def finish(self) -> None:
        """Mark the run as completed."""
        self.completed_at = datetime.now(timezone.utc)

    def to_counts_dict(self) -> dict[str, int]:
        """Return stage count summary."""
        return {
            "discovered": self.discovered_count,
            "deduplicated": self.deduplicated_count,
            "verified": self.verified_count,
            "rejected": self.rejected_count,
            "recommended": self.recommended_count,
            "generated_pdf": self.generated_pdf_count,
            "generated_docx": self.generated_docx_count,
            "validation_failures": self.validation_failure_count,
            "evolution_trends": self.evolution_trend_count,
            "evolution_gaps": self.evolution_gap_count,
            "history_skipped": self.history_skipped_count,
            "drive_uploads": self.drive_upload_count,
            "delivery_failures": self.delivery_failure_count,
            "gemini_calls_used": self.gemini_calls_used,
            "firecrawl_calls_used": self.firecrawl_calls_used,
        }

    def to_summary_dict(self) -> dict[str, Any]:
        """Return a serializable run summary without sensitive fields."""
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "started_at": self.started_at.isoformat(),
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "counts": self.to_counts_dict(),
            "quota_status": self.quota_status,
            "error_count": len(self.errors),
            "errors": list(self.errors),
        }
