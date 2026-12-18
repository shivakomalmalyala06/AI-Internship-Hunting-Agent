"""LLM intelligence protocol and exceptions for structured job analysis."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.database.models import CandidateProfile, Job, JobAnalysisResult


class IntelligenceError(RuntimeError):
    """Base class for Gemini intelligence failures that must be surfaced."""

    category = "intelligence_error"


class IntelligenceQuotaError(IntelligenceError):
    """Raised when Gemini API call budget or quota is exceeded."""


class IntelligenceAuthError(IntelligenceError):
    """Raised when Gemini API authentication fails (HTTP 401/403)."""


class IntelligenceAPIError(IntelligenceError):
    """Raised for Gemini API/transport failures with safe diagnostics."""

    category = "intelligence_api_error"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class IntelligenceSchemaError(IntelligenceAPIError):
    """Raised when Gemini rejects the structured-output schema (HTTP 400)."""

    category = "intelligence_schema_error"

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message, status_code=status_code, retryable=False)


class IntelligenceResponseError(IntelligenceAPIError):
    """Raised when Gemini returns malformed, empty, or schema-invalid JSON."""

    category = "intelligence_response_error"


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
