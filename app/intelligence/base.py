"""LLM intelligence protocol and exceptions for structured job analysis."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.database.models import CandidateProfile, Job, JobAnalysisResult


class IntelligenceQuotaError(RuntimeError):
    """Raised when Gemini API call budget or quota is exceeded."""


@runtime_checkable
class LLMClient(Protocol):
    """Interface implemented by MockGeminiClient and live GeminiClient."""

    @property
    def calls_used(self) -> int:
        """Number of LLM calls executed during the current run."""
        ...

    def analyze_job(self, job: Job, profile: CandidateProfile) -> JobAnalysisResult:
        """Analyze a job description against the minimum candidate profile."""
        ...
