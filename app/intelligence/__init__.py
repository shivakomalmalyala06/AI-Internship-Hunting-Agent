"""Intelligence package: Gemini client interfaces, live client, and mock analyzer."""

from app.intelligence.base import IntelligenceQuotaError, LLMClient
from app.intelligence.gemini_client import (
    GeminiClient,
    IntelligenceAuthError,
    build_job_analysis_prompt,
    build_minimum_profile_context,
)
from app.intelligence.mock_gemini import MockGeminiClient

__all__ = [
    "GeminiClient",
    "IntelligenceAuthError",
    "IntelligenceQuotaError",
    "LLMClient",
    "MockGeminiClient",
    "build_job_analysis_prompt",
    "build_minimum_profile_context",
]
