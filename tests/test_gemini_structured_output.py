"""Regression tests for Gemini structured-output schema compatibility and errors."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai.errors import ClientError, ServerError
from pydantic import BaseModel, ConfigDict, Field

from app.agent.runner import run_agent
from app.config.settings import load_settings
from app.database.models import (
    EligibilityOutcome,
    Job,
    build_initial_candidate_profile,
)
from app.discovery.mock_firecrawl import MockFirecrawlClient
from app.intelligence.base import (
    IntelligenceAPIError,
    IntelligenceAuthError,
    IntelligenceQuotaError,
    IntelligenceResponseError,
    IntelligenceSchemaError,
)
from app.intelligence.gemini_client import GeminiClient
from app.intelligence.gemini_schema import (
    GEMINI_SCHEMA_KEYS,
    build_gemini_job_analysis_schema,
    build_gemini_response_schema,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_JOBS = PROJECT_ROOT / "data" / "sample_jobs" / "sample_jobs.json"
SECRET = "fake-gemini-secret-key-1234567890abcdef"

VALID_PAYLOAD: dict[str, Any] = {
    "job_id": "job_gemini",
    "required_skills": ["Java", "Spring Boot"],
    "preferred_skills": ["MySQL"],
    "education_requirements": "B.Tech CSE",
    "graduation_year_requirement": "2028",
    "min_cgpa": 7.0,
    "location_restrictions": "Hyderabad",
    "duration": "6 months",
    "stipend": "INR 20,000/month",
    "responsibilities": ["Build Spring Boot REST APIs"],
    "eligibility_decision": "ELIGIBLE",
    "evidence": ["Matches 2028 graduation and CGPA 7.87"],
    "uncertainties": [],
}


def _job(job_id: str = "job_gemini") -> Job:
    return Job(
        job_id=job_id,
        fingerprint=f"fp_{job_id}",
        company="Deccan Cloud Systems",
        title="Java Backend Intern",
        location="Hyderabad",
        work_mode="Hybrid",
        description=(
            "Required: Java, Spring Boot, REST APIs, MySQL. Preferred: Git. "
            "B.Tech CSE 2028 batch eligible, CGPA >= 7.0."
        ),
        source_url="https://jobs.example.com/1",
        employer_url="https://careers.example.com/1",
        apply_url="https://careers.example.com/1/apply",
    )


def _schema_keywords(node: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            keys.append(key)
            if key == "properties" and isinstance(value, dict):
                for child in value.values():
                    keys.extend(_schema_keywords(child))
            elif key == "items":
                keys.extend(_schema_keywords(value))
            elif key in {"anyOf", "oneOf", "prefixItems"} and isinstance(value, list):
                for child in value:
                    keys.extend(_schema_keywords(child))
    return keys


def _assert_no_unsupported_schema_fields(schema: dict[str, Any]) -> None:
    serialized = json.dumps(schema)
    for forbidden in (
        "additional_properties",
        "additionalProperties",
        "$defs",
        "$ref",
        '"default"',
    ):
        assert forbidden not in serialized
    assert set(_schema_keywords(schema)) <= set(GEMINI_SCHEMA_KEYS)


def test_gemini_job_analysis_schema_is_supported_subset_and_preserves_fields() -> None:
    schema = build_gemini_job_analysis_schema()

    assert schema["type"] == "object"
    assert schema["title"] == "JobAnalysisResult"
    assert schema["required"] == ["job_id"]
    assert schema["description"] == (
        "Structured JSON returned by Gemini (or MockGeminiClient) "
        "for a shortlisted job."
    )
    props = schema["properties"]
    assert set(props) == {
        "job_id",
        "required_skills",
        "preferred_skills",
        "education_requirements",
        "graduation_year_requirement",
        "min_cgpa",
        "location_restrictions",
        "duration",
        "stipend",
        "responsibilities",
        "eligibility_decision",
        "evidence",
        "uncertainties",
    }
    assert props["job_id"] == {"title": "Job Id", "type": "string"}
    assert props["required_skills"]["type"] == "array"
    assert props["required_skills"]["items"] == {"type": "string"}
    assert props["responsibilities"]["items"] == {"type": "string"}
    assert props["min_cgpa"] == {
        "maximum": 10.0,
        "minimum": 0.0,
        "title": "Min Cgpa",
        "type": ["number", "null"],
    }
    assert props["eligibility_decision"]["type"] == "string"
    assert props["eligibility_decision"]["enum"] == [
        "ELIGIBLE",
        "PARTIAL_UNCERTAIN",
        "INELIGIBLE",
    ]
    _assert_no_unsupported_schema_fields(schema)


def test_gemini_schema_builder_preserves_descriptions_bounds_and_required() -> None:
    class NestedDetails(BaseModel):
        model_config = ConfigDict(extra="forbid")

        label: str = Field(title="Nested Label", description="Nested label text.")

    class ExampleAnalysis(BaseModel):
        """Example structured output."""

        model_config = ConfigDict(extra="forbid")

        title: str = Field(description="Role title.")
        score: int = Field(ge=0, le=100, description="Fit score.")
        notes: list[str] = Field(default_factory=list, description="Notes list.")
        optional_ratio: float | None = Field(
            default=None,
            ge=0.0,
            le=1.0,
            description="Optional ratio.",
        )
        nested: NestedDetails = Field(description="Nested details.")

    schema = build_gemini_response_schema(ExampleAnalysis)

    assert schema["description"] == "Example structured output."
    assert schema["required"] == ["title", "score", "nested"]
    props = schema["properties"]
    assert props["title"] == {
        "description": "Role title.",
        "title": "Title",
        "type": "string",
    }
    assert props["score"] == {
        "description": "Fit score.",
        "maximum": 100,
        "minimum": 0,
        "title": "Score",
        "type": "integer",
    }
    assert props["notes"] == {
        "description": "Notes list.",
        "items": {"type": "string"},
        "title": "Notes",
        "type": "array",
    }
    assert props["optional_ratio"] == {
        "description": "Optional ratio.",
        "maximum": 1.0,
        "minimum": 0.0,
        "title": "Optional Ratio",
        "type": ["number", "null"],
    }
    assert props["nested"]["description"] == "Nested details."
    assert props["nested"]["type"] == "object"
    assert props["nested"]["required"] == ["label"]
    assert props["nested"]["properties"]["label"] == {
        "description": "Nested label text.",
        "title": "Nested Label",
        "type": "string",
    }
    _assert_no_unsupported_schema_fields(schema)


def test_gemini_client_sdk_uses_sanitized_response_json_schema_and_parses_json() -> None:
    calls: list[tuple[str, str, Any]] = []

    class FakeModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            calls.append((model, contents, config))
            return SimpleNamespace(text=json.dumps(VALID_PAYLOAD))

    client = GeminiClient(
        SECRET,
        sdk_client=SimpleNamespace(models=FakeModels()),
        max_calls=3,
        max_retries=0,
        retry_backoff_seconds=0.0,
    )
    job = _job("job_gemini")
    profile = build_initial_candidate_profile()

    result = client.analyze_job(job, profile)

    assert result.job_id == "job_gemini"
    assert result.required_skills == ["Java", "Spring Boot"]
    assert result.eligibility_decision == EligibilityOutcome.ELIGIBLE
    assert result.min_cgpa == 7.0
    assert client.calls_used == 1
    assert len(calls) == 1
    model, contents, config = calls[0]
    assert model == "gemini-2.5-flash"
    assert "Java Backend Intern" in contents
    assert config.temperature == 0.1
    assert config.response_mime_type == "application/json"
    assert config.response_schema is None
    assert config.response_json_schema == build_gemini_job_analysis_schema()
    serialized_config = json.dumps(config.response_json_schema)
    assert "additional_properties" not in serialized_config
    assert "additionalProperties" not in serialized_config


def test_gemini_client_preserves_job_id_fallback_for_valid_response() -> None:
    payload = dict(VALID_PAYLOAD)
    payload.pop("job_id")

    class FakeModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            return SimpleNamespace(text=json.dumps(payload))

    client = GeminiClient(
        SECRET,
        sdk_client=SimpleNamespace(models=FakeModels()),
        max_calls=2,
        max_retries=0,
        retry_backoff_seconds=0.0,
    )
    result = client.analyze_job(_job("job_from_listing"), build_initial_candidate_profile())
    assert result.job_id == "job_from_listing"
    assert result.eligibility_decision == EligibilityOutcome.ELIGIBLE


def test_gemini_client_rest_sends_sanitized_schema_and_parses_json() -> None:
    captured: list[tuple[str, dict[str, Any], dict[str, str], int]] = []

    def fake_post(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        captured.append((url, payload, headers, timeout))
        return 200, {
            "candidates": [
                {"content": {"parts": [{"text": json.dumps(VALID_PAYLOAD)}]}}
            ]
        }

    client = GeminiClient(
        SECRET,
        http_post=fake_post,
        max_calls=2,
        max_retries=0,
        retry_backoff_seconds=0.0,
    )
    result = client.analyze_job(_job(), build_initial_candidate_profile())

    assert result.job_id == "job_gemini"
    assert result.eligibility_decision == EligibilityOutcome.ELIGIBLE
    assert client.calls_used == 1
    assert len(captured) == 1
    url, payload, headers, timeout = captured[0]
    assert "gemini-2.5-flash" in url
    assert headers["x-goog-api-key"] == SECRET
    assert timeout == 30
    config = payload["generationConfig"]
    assert config["temperature"] == 0.1
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == build_gemini_job_analysis_schema()
    assert "additional_properties" not in json.dumps(payload)
    assert "additionalProperties" not in json.dumps(payload)


def test_gemini_sdk_schema_400_is_permanent_not_retried_and_redacted() -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    class FakeModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            calls.append(1)
            raise ClientError(
                400,
                {
                    "error": {
                        "code": 400,
                        "message": (
                            'Unknown name "additional_properties" at '
                            "'generation_config.response_schema': Cannot find field. "
                            f"key={SECRET}"
                        ),
                        "status": "INVALID_ARGUMENT",
                    }
                },
            )

    client = GeminiClient(
        SECRET,
        sdk_client=SimpleNamespace(models=FakeModels()),
        max_calls=3,
        max_retries=3,
        retry_backoff_seconds=0.5,
        sleep_fn=sleeps.append,
    )
    with pytest.raises(IntelligenceSchemaError) as exc_info:
        client.analyze_job(_job(), build_initial_candidate_profile())

    assert len(calls) == 1
    assert sleeps == []
    assert client.calls_used == 1
    assert exc_info.value.status_code == 400
    message = str(exc_info.value)
    assert "HTTP 400" in message
    assert "not retried" in message
    assert "additional_properties" in message
    assert SECRET not in message
    assert "[REDACTED]" in message


def test_gemini_rest_schema_400_is_permanent_not_retried_and_redacted() -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    def fake_post(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        calls.append(1)
        return 400, {
            "error": {
                "code": 400,
                "message": (
                    'Unknown name "additional_properties" at '
                    "'generation_config.response_schema': Cannot find field. "
                    f"key={SECRET}"
                ),
                "status": "INVALID_ARGUMENT",
            }
        }

    client = GeminiClient(
        SECRET,
        http_post=fake_post,
        max_calls=3,
        max_retries=3,
        retry_backoff_seconds=0.5,
        sleep_fn=sleeps.append,
    )
    with pytest.raises(IntelligenceSchemaError) as exc_info:
        client.analyze_job(_job(), build_initial_candidate_profile())

    assert len(calls) == 1
    assert sleeps == []
    assert client.calls_used == 1
    message = str(exc_info.value)
    assert "HTTP 400" in message
    assert "not retried" in message
    assert SECRET not in message
    assert "[REDACTED]" in message


def test_gemini_rest_retries_transient_5xx_then_succeeds() -> None:
    responses: list[tuple[int, dict[str, Any]]] = [
        (503, {"error": {"message": "temporarily unavailable"}}),
        (502, {"error": {"message": "bad gateway"}}),
        (
            200,
            {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(VALID_PAYLOAD)}]}}
                ]
            },
        ),
    ]
    calls: list[int] = []
    sleeps: list[float] = []

    def fake_post(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        calls.append(1)
        return responses.pop(0)

    client = GeminiClient(
        SECRET,
        http_post=fake_post,
        max_calls=3,
        max_retries=2,
        retry_backoff_seconds=0.25,
        sleep_fn=sleeps.append,
    )
    result = client.analyze_job(_job(), build_initial_candidate_profile())

    assert result.job_id == "job_gemini"
    assert len(calls) == 3
    assert sleeps == [0.25, 0.5]
    assert client.calls_used == 1


def test_gemini_rest_transient_5xx_exhaustion_raises_with_attempts() -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    def fake_post(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        calls.append(1)
        return 503, {"error": {"message": "service unavailable"}}

    client = GeminiClient(
        SECRET,
        http_post=fake_post,
        max_calls=3,
        max_retries=1,
        retry_backoff_seconds=0.5,
        sleep_fn=sleeps.append,
    )
    with pytest.raises(IntelligenceAPIError) as exc_info:
        client.analyze_job(_job(), build_initial_candidate_profile())

    assert not isinstance(exc_info.value, IntelligenceSchemaError)
    assert len(calls) == 2
    assert sleeps == [0.5]
    assert client.calls_used == 1
    message = str(exc_info.value)
    assert "HTTP 503" in message
    assert "after 2 attempts" in message


def test_gemini_rest_retries_429_then_succeeds_or_raises_quota() -> None:
    sleeps: list[float] = []
    responses: list[tuple[int, dict[str, Any]]] = [
        (429, {"error": {"message": "rate limited"}}),
        (
            200,
            {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(VALID_PAYLOAD)}]}}
                ]
            },
        ),
    ]
    calls: list[int] = []

    def fake_post_success(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        calls.append(1)
        return responses.pop(0)

    client = GeminiClient(
        SECRET,
        http_post=fake_post_success,
        max_calls=2,
        max_retries=1,
        retry_backoff_seconds=0.5,
        sleep_fn=sleeps.append,
    )
    result = client.analyze_job(_job(), build_initial_candidate_profile())
    assert result.job_id == "job_gemini"
    assert len(calls) == 2
    assert sleeps == [0.5]
    assert client.calls_used == 1

    quota_calls: list[int] = []
    quota_sleeps: list[float] = []

    def fake_post_quota(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        quota_calls.append(1)
        return 429, {"error": {"message": "quota exceeded"}}

    quota_client = GeminiClient(
        SECRET,
        http_post=fake_post_quota,
        max_calls=2,
        max_retries=2,
        retry_backoff_seconds=0.5,
        sleep_fn=quota_sleeps.append,
    )
    with pytest.raises(IntelligenceQuotaError) as exc_info:
        quota_client.analyze_job(_job(), build_initial_candidate_profile())
    assert len(quota_calls) == 3
    assert quota_sleeps == [0.5, 1.0]
    assert quota_client.calls_used == 1
    assert "HTTP 429" in str(exc_info.value)
    assert "after 3 attempts" in str(exc_info.value)


def test_gemini_sdk_retries_transient_5xx_then_succeeds() -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    class FakeModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise ServerError(
                    503,
                    {
                        "error": {
                            "code": 503,
                            "message": "backend unavailable",
                            "status": "UNAVAILABLE",
                        }
                    },
                )
            return SimpleNamespace(text=json.dumps(VALID_PAYLOAD))

    client = GeminiClient(
        SECRET,
        sdk_client=SimpleNamespace(models=FakeModels()),
        max_calls=2,
        max_retries=1,
        retry_backoff_seconds=0.5,
        sleep_fn=sleeps.append,
    )
    result = client.analyze_job(_job(), build_initial_candidate_profile())
    assert result.job_id == "job_gemini"
    assert len(calls) == 2
    assert sleeps == [0.5]
    assert client.calls_used == 1


def test_gemini_sdk_auth_errors_are_not_retried() -> None:
    for status in (401, 403):
        calls: list[int] = []

        class FakeModels:
            def generate_content(
                self, *, model: str, contents: str, config: Any, status_code: int = status
            ) -> Any:
                calls.append(1)
                raise ClientError(
                    status_code,
                    {
                        "error": {
                            "code": status_code,
                            "message": "permission denied",
                            "status": "UNAUTHENTICATED",
                        }
                    },
                )

        client = GeminiClient(
            SECRET,
            sdk_client=SimpleNamespace(models=FakeModels()),
            max_calls=2,
            max_retries=2,
            retry_backoff_seconds=0.0,
        )
        with pytest.raises(IntelligenceAuthError):
            client.analyze_job(_job(), build_initial_candidate_profile())
        assert len(calls) == 1


def test_gemini_malformed_responses_raise_without_fabricating_analysis() -> None:
    class InvalidJsonModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            return SimpleNamespace(text="{not-json")

    invalid_json_client = GeminiClient(
        SECRET,
        sdk_client=SimpleNamespace(models=InvalidJsonModels()),
        max_calls=2,
        max_retries=2,
        retry_backoff_seconds=0.0,
    )
    with pytest.raises(IntelligenceResponseError, match="invalid JSON"):
        invalid_json_client.analyze_job(_job(), build_initial_candidate_profile())
    assert invalid_json_client.calls_used == 1

    class InvalidSchemaModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            return SimpleNamespace(
                text=json.dumps({"job_id": "job_gemini", "required_skills": "Java"})
            )

    invalid_schema_client = GeminiClient(
        SECRET,
        sdk_client=SimpleNamespace(models=InvalidSchemaModels()),
        max_calls=2,
        max_retries=0,
        retry_backoff_seconds=0.0,
    )
    with pytest.raises(
        IntelligenceResponseError, match="does not match JobAnalysisResult"
    ):
        invalid_schema_client.analyze_job(_job(), build_initial_candidate_profile())

    class NonObjectModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            return SimpleNamespace(text=json.dumps(["not", "an", "object"]))

    non_object_client = GeminiClient(
        SECRET,
        sdk_client=SimpleNamespace(models=NonObjectModels()),
        max_calls=2,
        max_retries=0,
        retry_backoff_seconds=0.0,
    )
    with pytest.raises(IntelligenceResponseError, match="not an object"):
        non_object_client.analyze_job(_job(), build_initial_candidate_profile())

    def no_candidates_post(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        return 200, {"candidates": []}

    no_candidates_client = GeminiClient(
        SECRET,
        http_post=no_candidates_post,
        max_calls=2,
        max_retries=0,
        retry_backoff_seconds=0.0,
    )
    with pytest.raises(IntelligenceResponseError, match="no candidates"):
        no_candidates_client.analyze_job(_job(), build_initial_candidate_profile())

    def malformed_candidate_post(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        return 200, {"candidates": [{"content": {"parts": []}}]}

    malformed_client = GeminiClient(
        SECRET,
        http_post=malformed_candidate_post,
        max_calls=2,
        max_retries=0,
        retry_backoff_seconds=0.0,
    )
    with pytest.raises(IntelligenceResponseError, match="empty content"):
        malformed_client.analyze_job(_job(), build_initial_candidate_profile())


def test_gemini_sdk_429_retries_then_raises_quota_without_retrying_auth() -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    class QuotaModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            calls.append(1)
            raise ClientError(
                429,
                {
                    "error": {
                        "code": 429,
                        "message": f"quota exceeded key={SECRET}",
                        "status": "RESOURCE_EXHAUSTED",
                    }
                },
            )

    client = GeminiClient(
        SECRET,
        sdk_client=SimpleNamespace(models=QuotaModels()),
        max_calls=2,
        max_retries=2,
        retry_backoff_seconds=0.25,
        sleep_fn=sleeps.append,
    )
    with pytest.raises(IntelligenceQuotaError) as exc_info:
        client.analyze_job(_job(), build_initial_candidate_profile())

    assert len(calls) == 3
    assert sleeps == [0.25, 0.5]
    assert client.calls_used == 1
    message = str(exc_info.value)
    assert "HTTP 429" in message
    assert "after 3 attempts" in message
    assert SECRET not in message


def test_gemini_non_schema_400_is_permanent_for_sdk_and_rest() -> None:
    sdk_calls: list[int] = []
    sdk_sleeps: list[float] = []

    class BadRequestModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            sdk_calls.append(1)
            raise ClientError(
                400,
                {
                    "error": {
                        "code": 400,
                        "message": "Invalid JSON payload received",
                        "status": "INVALID_ARGUMENT",
                    }
                },
            )

    sdk_client = GeminiClient(
        SECRET,
        sdk_client=SimpleNamespace(models=BadRequestModels()),
        max_calls=2,
        max_retries=2,
        retry_backoff_seconds=0.25,
        sleep_fn=sdk_sleeps.append,
    )
    with pytest.raises(IntelligenceAPIError) as sdk_exc:
        sdk_client.analyze_job(_job(), build_initial_candidate_profile())
    assert not isinstance(sdk_exc.value, IntelligenceSchemaError)
    assert sdk_calls == [1]
    assert sdk_sleeps == []
    assert sdk_exc.value.status_code == 400
    assert "not retried" in str(sdk_exc.value)

    rest_calls: list[int] = []
    rest_sleeps: list[float] = []

    def bad_request_post(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        rest_calls.append(1)
        return 400, {"error": {"message": "Invalid JSON payload received"}}

    rest_client = GeminiClient(
        SECRET,
        http_post=bad_request_post,
        max_calls=2,
        max_retries=2,
        retry_backoff_seconds=0.25,
        sleep_fn=rest_sleeps.append,
    )
    with pytest.raises(IntelligenceAPIError) as rest_exc:
        rest_client.analyze_job(_job(), build_initial_candidate_profile())
    assert not isinstance(rest_exc.value, IntelligenceSchemaError)
    assert rest_calls == [1]
    assert rest_sleeps == []
    assert "HTTP 400" in str(rest_exc.value)
    assert "not retried" in str(rest_exc.value)


def test_runner_records_gemini_schema_failure_and_generates_no_fake_resumes(
    tmp_path: Path,
) -> None:
    class FailingLLM:
        calls_used = 0

        def analyze_job(self, job: Job, profile: Any) -> Any:
            self.calls_used += 1
            raise IntelligenceSchemaError(
                "Gemini API rejected the structured-output schema "
                "(HTTP 400 INVALID_ARGUMENT); not retried. "
                f"Detail: Unknown name additional_properties key={SECRET}"
            )

    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "MOCK_MODE": "true",
            "GENERATED_OUTPUT_DIR": str(tmp_path / "generated"),
            "JOB_HISTORY_BACKEND": "disabled",
            "GEMINI_API_KEY": SECRET,
        },
    )
    record = run_agent(
        settings,
        discovery_client=MockFirecrawlClient(
            sample_jobs_path=SAMPLE_JOBS, max_calls=20
        ),
        llm_client=FailingLLM(),
    )

    assert record.quota_status == "ok"
    assert record.errors
    assert record.errors[0]["stage"] == "pipeline"
    assert record.errors[0]["category"] == "intelligence_schema_error"
    assert "HTTP 400" in record.errors[0]["message"]
    assert "additional_properties" in record.errors[0]["message"]
    assert SECRET not in json.dumps(record.model_dump(mode="json"))
    assert record.counts["recommended"] == 0
    assert record.counts["generated_pdf"] == 0
    assert record.counts["generated_docx"] == 0
    assert not list((tmp_path / "generated").rglob("*_Resume.pdf"))
    assert not list((tmp_path / "generated").rglob("*_Resume.docx"))
