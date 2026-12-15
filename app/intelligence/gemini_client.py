"""Live Gemini API client with minimum-profile prompt, structured JSON, and quota guards."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable

from pydantic import SecretStr

from app.database.models import (
    CandidateProfile,
    Job,
    JobAnalysisResult,
)
from app.intelligence.base import IntelligenceQuotaError

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

HttpPostFn = Callable[[str, dict[str, Any], dict[str, str], int], tuple[int, dict[str, Any]]]


class IntelligenceAuthError(RuntimeError):
    """Raised when Gemini API authentication fails (HTTP 401/403)."""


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
    ) -> None:
        raw_key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        if not raw_key or not raw_key.strip():
            raise IntelligenceAuthError("GEMINI_API_KEY is required for live GeminiClient")
        self._api_key = raw_key.strip()
        self._model = model
        self._max_calls = max_calls
        self._timeout_seconds = timeout_seconds
        self._sdk_client = sdk_client
        self._http_post = http_post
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

    def _call_rest(self, prompt: str) -> str:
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
            },
        }
        status, data = post_fn(url, payload, headers, self._timeout_seconds)
        if status in (401, 403):
            raise IntelligenceAuthError(f"Gemini API authentication failed (HTTP {status})")
        if status == 429:
            raise IntelligenceQuotaError("Gemini API quota or rate limit exceeded (HTTP 429)")
        if status >= 400:
            raise RuntimeError(f"Gemini API request failed (HTTP {status})")

        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError("Gemini API returned no candidates")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict)).strip()
        if not text:
            raise RuntimeError("Gemini API returned empty content")
        return text

    def analyze_job(self, job: Job, profile: CandidateProfile) -> JobAnalysisResult:
        """Analyze a shortlisted job via Gemini and validate structured JSON output."""
        self._consume_call()
        prompt = build_job_analysis_prompt(job, profile)

        sdk = self._resolve_sdk_client()
        if sdk is not None:
            from google.genai import types  # type: ignore[import-not-found]

            response = sdk.models.generate_content(
                model=self._model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    response_mime_type="application/json",
                    response_schema=JobAnalysisResult,
                ),
            )
            raw_text = response.text or ""
        else:
            raw_text = self._call_rest(prompt)

        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Gemini returned invalid JSON for job {job.job_id}") from exc

        if isinstance(parsed, dict) and not parsed.get("job_id"):
            parsed["job_id"] = job.job_id
        return JobAnalysisResult.model_validate(parsed)
