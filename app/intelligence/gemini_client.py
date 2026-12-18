"""Live Gemini API client with minimum-profile prompt, structured JSON, and quota guards."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from pydantic import SecretStr, ValidationError

from app.database.models import (
    CandidateProfile,
    Job,
    JobAnalysisResult,
)
from app.intelligence.base import (
    IntelligenceAPIError,
    IntelligenceAuthError,
    IntelligenceQuotaError,
    IntelligenceResponseError,
    IntelligenceSchemaError,
)
from app.intelligence.gemini_schema import build_gemini_job_analysis_schema

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

HttpPostFn = Callable[[str, dict[str, Any], dict[str, str], int], tuple[int, dict[str, Any]]]


def _exception_status_code(exc: Exception) -> int | None:
    """Extract an HTTP status code from SDK or transport exceptions."""
    for attr in ("status_code", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        return code
    return None


def _is_transient_exception(exc: Exception) -> bool:
    """Identify transport failures that are appropriate to retry."""
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    name = type(exc).__name__.lower()
    module = type(exc).__module__.lower()
    if any(
        token in name
        for token in (
            "timeout",
            "connection",
            "network",
            "transport",
            "protocolerror",
            "readerror",
            "writeerror",
        )
    ):
        return True
    return module.startswith(("httpx", "httpcore", "requests", "urllib3", "aiohttp"))


def _is_schema_error_detail(detail: str) -> bool:
    text = detail.lower()
    return any(
        token in text
        for token in (
            "response_schema",
            "responseschema",
            "response_json_schema",
            "responsejsonschema",
            "additional_properties",
            "additionalproperties",
            "unknown name",
            "schema",
        )
    )


def build_minimum_profile_context(profile: CandidateProfile) -> dict[str, Any]:
    """Extract only the minimum non-PII candidate summary required for job analysis."""
    return {
        "headline": profile.headline,
        "education": [
            {
                "degree": ed.degree,
                "expected_graduation_year": ed.expected_graduation_year,
                "cgpa": ed.cgpa,
                "status": ed.status,
            }
            for ed in profile.education
        ],
        "skills": [
            {"skill": sk.skill, "proficiency": sk.proficiency.value}
            for sk in profile.skills
        ],
        "projects": [
            {
                "name": p.name,
                "status": p.status.value,
                "technologies": list(p.technologies),
            }
            for p in profile.projects
        ],
        "verified_facts": list(profile.verified_facts),
    }


def build_job_analysis_prompt(job: Job, profile: CandidateProfile) -> str:
    """Build a strict, evidence-only structured analysis prompt for Gemini."""
    min_profile = build_minimum_profile_context(profile)
    job_payload = {
        "job_id": job.job_id,
        "company": job.company,
        "title": job.title,
        "location": job.location,
        "work_mode": job.work_mode,
        "stipend_text": job.stipend_text,
        "duration_text": job.duration_text,
        "description": job.description[:6000],
    }
    return (
        "Analyze the internship listing against the minimum candidate profile and return "
        "ONLY valid JSON matching the JobAnalysisResult schema.\n"
        "Rules:\n"
        "- Separate required_skills from preferred_skills.\n"
        "- Never invent candidate skills, experience, or project completion states.\n"
        "- Never infer unknown requirements as satisfied; list unknowns under uncertainties.\n"
        "- eligibility_decision must be ELIGIBLE, PARTIAL_UNCERTAIN, or INELIGIBLE.\n\n"
        f"Candidate profile (non-PII): {json.dumps(min_profile)}\n"
        f"Job listing: {json.dumps(job_payload)}\n"
    )


def _default_http_post(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_seconds: int,
) -> tuple[int, dict[str, Any]]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url=url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw_err) if raw_err else {}
        except json.JSONDecodeError:
            parsed = {"error": raw_err}
        return exc.code, parsed


class GeminiClient:
    """Live Gemini client implementing LLMClient with strict quota and secret safeguards."""

    def __init__(
        self,
        api_key: SecretStr | str,
        *,
        model: str = "gemini-2.5-flash",
        max_calls: int = 15,
        timeout_seconds: int = 30,
        sdk_client: Any = None,
        http_post: HttpPostFn | None = None,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.5,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        raw_key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        if not raw_key or not raw_key.strip():
            raise IntelligenceAuthError("GEMINI_API_KEY is required for live GeminiClient")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must be >= 0")
        self._api_key = raw_key.strip()
        self._model = model
        self._max_calls = max_calls
        self._timeout_seconds = timeout_seconds
        self._sdk_client = sdk_client
        self._http_post = http_post
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._sleep = sleep_fn or time.sleep
        self._calls_used = 0

    @property
    def calls_used(self) -> int:
        return self._calls_used

    def _consume_call(self) -> None:
        if self._calls_used >= self._max_calls:
            raise IntelligenceQuotaError(
                f"Gemini per-run call budget reached ({self._max_calls} calls)"
            )
        self._calls_used += 1

    def _scrub(self, text: Any, *, limit: int = 400) -> str:
        """Normalize untrusted API detail, remove the API key, and bound length."""
        cleaned = " ".join(str(text or "").split())
        if self._api_key:
            cleaned = cleaned.replace(self._api_key, "[REDACTED]")
        return cleaned[:limit]

    def _resolve_sdk_client(self) -> Any:
        if self._sdk_client is not None:
            return self._sdk_client
        if self._http_post is not None:
            return None
        try:
            from google import genai  # type: ignore[import-not-found]

            self._sdk_client = genai.Client(api_key=self._api_key)
            return self._sdk_client
        except ImportError:
            return None

    def _raise_for_http_status(self, status: int, detail: str = "") -> None:
        clean_detail = self._scrub(detail)
        suffix = f" Detail: {clean_detail}" if clean_detail else ""
        if status in (401, 403):
            raise IntelligenceAuthError(
                f"Gemini API authentication failed (HTTP {status}){suffix}"
            )
        if status == 429:
            raise IntelligenceAPIError(
                f"Gemini API quota or rate limit exceeded (HTTP 429){suffix}",
                status_code=429,
                retryable=True,
            )
        if status == 408 or 500 <= status <= 599:
            raise IntelligenceAPIError(
                f"Gemini API request failed (HTTP {status}){suffix}",
                status_code=status,
                retryable=True,
            )
        if status == 400 and _is_schema_error_detail(detail):
            raise IntelligenceSchemaError(
                "Gemini API rejected the structured-output schema "
                "(HTTP 400 INVALID_ARGUMENT); not retried. Verify Gemini JSON Schema "
                "compatibility and remove unsupported fields such as "
                f"additional_properties.{suffix}",
                status_code=400,
            )
        if 400 <= status < 500:
            raise IntelligenceAPIError(
                f"Gemini API request failed (HTTP {status}; not retried){suffix}",
                status_code=status,
            )
        raise IntelligenceAPIError(
            f"Gemini API returned an unexpected HTTP status ({status}){suffix}",
            status_code=status,
        )

    def _raise_for_sdk_exception(self, exc: Exception) -> None:
        status = _exception_status_code(exc)
        if status is not None:
            self._raise_for_http_status(status, str(exc))
        detail = self._scrub(str(exc) or type(exc).__name__)
        if _is_transient_exception(exc):
            raise IntelligenceAPIError(
                f"Gemini API transport failure ({type(exc).__name__}): "
                f"{detail or 'transport error'}",
                retryable=True,
            ) from exc
        if _is_schema_error_detail(detail):
            raise IntelligenceSchemaError(
                "Gemini SDK rejected the structured-output schema configuration: "
                f"{detail or type(exc).__name__}",
                status_code=400,
            ) from exc
        raise IntelligenceAPIError(
            f"Gemini SDK call failed ({type(exc).__name__}; not retried): "
            f"{detail or 'unexpected error'}"
        ) from exc

    def _generate_sdk_once(
        self,
        sdk: Any,
        prompt: str,
        response_schema: dict[str, Any],
    ) -> str:
        from google.genai import types  # type: ignore[import-not-found]

        try:
            response = sdk.models.generate_content(
                model=self._model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    response_mime_type="application/json",
                    response_json_schema=response_schema,
                ),
            )
        except Exception as exc:
            if isinstance(exc, IntelligenceAPIError):
                raise
            self._raise_for_sdk_exception(exc)
            raise AssertionError("unreachable")  # pragma: no cover
        try:
            raw_text = response.text
        except Exception as exc:
            detail = self._scrub(str(exc))
            raise IntelligenceResponseError(
                f"Gemini SDK response could not be read ({type(exc).__name__}): "
                f"{detail or 'no response text'}"
            ) from exc
        text = "" if raw_text is None else str(raw_text)
        if not text.strip():
            raise IntelligenceResponseError("Gemini API returned empty content")
        return text

    def _call_rest_once(
        self,
        prompt: str,
        response_schema: dict[str, Any],
    ) -> str:
        post_fn = self._http_post or _default_http_post
        url = f"{GEMINI_API_BASE}/{self._model}:generateContent"
        headers = {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
                "responseJsonSchema": response_schema,
            },
        }
        try:
            status, data = post_fn(url, payload, headers, self._timeout_seconds)
        except json.JSONDecodeError as exc:
            detail = self._scrub(str(exc))
            raise IntelligenceResponseError(
                "Gemini API returned a malformed (non-JSON) HTTP response: "
                f"{detail or 'invalid JSON'}"
            ) from exc
        except Exception as exc:
            if isinstance(exc, IntelligenceAPIError):
                raise
            detail = self._scrub(str(exc) or type(exc).__name__)
            if _is_transient_exception(exc):
                raise IntelligenceAPIError(
                    f"Gemini API transport failure ({type(exc).__name__}): "
                    f"{detail or 'transport error'}",
                    retryable=True,
                ) from exc
            raise IntelligenceAPIError(
                f"Gemini API request failed ({type(exc).__name__}; not retried): "
                f"{detail or 'unexpected error'}"
            ) from exc

        if isinstance(status, bool) or not isinstance(status, int):
            raise IntelligenceResponseError("Gemini API returned an invalid HTTP status")
        if status >= 400:
            detail = ""
            if isinstance(data, dict):
                error_value = data.get("error")
                if isinstance(error_value, dict):
                    detail = str(
                        error_value.get("message")
                        or error_value.get("details")
                        or error_value
                    )
                elif error_value:
                    detail = str(error_value)
                else:
                    detail = str(
                        data.get("message") or data.get("details") or data
                    )
            elif data is not None:
                detail = str(data)
            self._raise_for_http_status(status, detail)
        if not isinstance(data, dict):
            raise IntelligenceResponseError("Gemini API returned a malformed JSON payload")
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise IntelligenceResponseError("Gemini API returned no candidates")
        candidate = candidates[0]
        if not isinstance(candidate, dict):
            raise IntelligenceResponseError("Gemini API returned malformed candidate content")
        content = candidate.get("content")
        if not isinstance(content, dict):
            raise IntelligenceResponseError("Gemini API returned no candidate content")
        parts = content.get("parts")
        if not isinstance(parts, list):
            raise IntelligenceResponseError("Gemini API returned malformed candidate content")
        text = "".join(
            str(part.get("text", "")) for part in parts if isinstance(part, dict)
        ).strip()
        if not text:
            raise IntelligenceResponseError("Gemini API returned empty content")
        return text

    def _call_rest(self, prompt: str) -> str:
        """Call the REST fallback with the sanitized schema and retry policy."""
        response_schema = build_gemini_job_analysis_schema()
        return self._with_retries(
            lambda: self._call_rest_once(prompt, response_schema)
        )

    def _with_retries(self, attempt_fn: Callable[[], str]) -> str:
        total_attempts = self._max_retries + 1
        for attempt_number in range(1, total_attempts + 1):
            try:
                return attempt_fn()
            except IntelligenceAPIError as exc:
                if not exc.retryable:
                    # Permanent errors (400 schema/request failures, malformed
                    # responses, auth errors) must never be retried or lose
                    # their diagnostic category.
                    raise
                if attempt_number >= total_attempts:
                    attempts_label = (
                        "1 attempt"
                        if attempt_number == 1
                        else f"{attempt_number} attempts"
                    )
                    if exc.status_code == 429:
                        raise IntelligenceQuotaError(
                            "Gemini API quota or rate limit exceeded (HTTP 429) "
                            f"after {attempts_label}"
                        ) from exc
                    raise IntelligenceAPIError(
                        f"{exc} (after {attempts_label})",
                        status_code=exc.status_code,
                        retryable=False,
                    ) from exc
                delay = self._retry_backoff_seconds * (2 ** (attempt_number - 1))
                if delay > 0:
                    self._sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    def _parse_analysis(self, raw_text: str, job: Job) -> JobAnalysisResult:
        try:
            parsed = json.loads(raw_text)
        except (json.JSONDecodeError, TypeError) as exc:
            detail = self._scrub(str(exc))
            raise IntelligenceResponseError(
                f"Gemini returned invalid JSON for job {job.job_id}: "
                f"{detail or 'invalid JSON'}"
            ) from exc
        if not isinstance(parsed, dict):
            raise IntelligenceResponseError(
                f"Gemini returned JSON for job {job.job_id} that is not an object"
            )
        if not parsed.get("job_id"):
            parsed["job_id"] = job.job_id
        try:
            return JobAnalysisResult.model_validate(parsed)
        except ValidationError as exc:
            issues: list[str] = []
            for error in exc.errors(include_url=False)[:5]:
                loc = ".".join(str(part) for part in error.get("loc", ())) or "<root>"
                issues.append(f"{loc}: {error.get('msg', 'invalid value')}")
            detail = self._scrub("; ".join(issues) or str(exc))
            raise IntelligenceResponseError(
                "Gemini returned JSON that does not match JobAnalysisResult "
                f"for job {job.job_id}: {detail}"
            ) from exc

    def analyze_job(self, job: Job, profile: CandidateProfile) -> JobAnalysisResult:
        """Analyze a shortlisted job via Gemini and validate structured JSON output."""
        self._consume_call()
        prompt = build_job_analysis_prompt(job, profile)
        response_schema = build_gemini_job_analysis_schema()

        sdk = self._resolve_sdk_client()
        if sdk is not None:
            raw_text = self._with_retries(
                lambda: self._generate_sdk_once(sdk, prompt, response_schema)
            )
        else:
            raw_text = self._with_retries(
                lambda: self._call_rest_once(prompt, response_schema)
            )
        return self._parse_analysis(raw_text, job)
