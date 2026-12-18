"""Intelligence package: Gemini client interfaces, live client, and mock analyzer."""

from app.intelligence.base import (
    IntelligenceAPIError,
    IntelligenceAuthError,
    IntelligenceError,
    IntelligenceQuotaError,
    IntelligenceResponseError,
    IntelligenceSchemaError,
    LLMClient,
)
from app.intelligence.gemini_client import (
    GeminiClient,
    build_job_analysis_prompt,
    build_minimum_profile_context,
)
from app.intelligence.gemini_schema import (
    GEMINI_SCHEMA_KEYS,
    build_gemini_job_analysis_schema,
    build_gemini_response_schema,
)
from app.intelligence.mock_gemini import MockGeminiClient

__all__ = [
    "GEMINI_SCHEMA_KEYS",
    "GeminiClient",
    "IntelligenceAPIError",
    "IntelligenceAuthError",
    "IntelligenceError",
    "IntelligenceQuotaError",
    "IntelligenceResponseError",
    "IntelligenceSchemaError",
    "LLMClient",
    "MockGeminiClient",
    "build_gemini_job_analysis_schema",
    "build_gemini_response_schema",
    "build_job_analysis_prompt",
    "build_minimum_profile_context",
]
