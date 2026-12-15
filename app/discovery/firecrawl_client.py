"""Live Firecrawl client with quota guards, SDK/REST support, and safe error handling."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

from pydantic import SecretStr

from app.database.models import DiscoveredJobRaw, VerificationStatus, VerifiedPageResult
from app.discovery.base import DiscoveryQuotaError
from app.discovery.normalizer import canonicalize_url

FIRECRAWL_API_BASE = "https://api.firecrawl.dev/v1"

HttpPostFn = Callable[[str, dict[str, Any], dict[str, str], int], tuple[int, dict[str, Any]]]


class DiscoveryAuthError(RuntimeError):
    """Raised when Firecrawl authentication fails (HTTP 401)."""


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


class FirecrawlClient:
    """Firecrawl discovery & verification client implementing DiscoveryClient."""

    def __init__(
        self,
        api_key: SecretStr | str,
        *,
        max_calls: int = 20,
        timeout_seconds: int = 30,
        sdk_client: Any = None,
        http_post: HttpPostFn | None = None,
    ) -> None:
        raw_key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        if not raw_key or not raw_key.strip():
            raise DiscoveryAuthError("FIRECRAWL_API_KEY is required for live FirecrawlClient")
        self._api_key = raw_key.strip()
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
            raise DiscoveryQuotaError(
                f"Firecrawl per-run budget reached ({self._max_calls} calls)"
            )
        self._calls_used += 1

    def _resolve_sdk_client(self) -> Any:
        if self._sdk_client is not None:
            return self._sdk_client
        if self._http_post is not None:
            return None
        try:
            from firecrawl import FirecrawlApp  # type: ignore[import-not-found]

            self._sdk_client = FirecrawlApp(api_key=self._api_key)
            return self._sdk_client
        except ImportError:
            return None

    def _post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        post_fn = self._http_post or _default_http_post
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        status, data = post_fn(
            f"{FIRECRAWL_API_BASE}{endpoint}",
            payload,
            headers,
            self._timeout_seconds,
        )
        if status == 401:
            raise DiscoveryAuthError("Firecrawl rejected API key (HTTP 401)")
        if status in (402, 429):
            raise DiscoveryQuotaError(f"Firecrawl quota/rate limit exceeded (HTTP {status})")
        if status == 403:
            return {"_blocked": True, "status": 403, "data": data}
        if status >= 400:
            raise RuntimeError(f"Firecrawl request failed (HTTP {status}): {data.get('error', 'unknown')}")
        return data

    def search_internships(
        self,
        roles: list[str],
        locations: list[str],
        limit: int = 10,
    ) -> list[DiscoveredJobRaw]:
        """Search Firecrawl for internship listings matching roles and locations."""
        self._consume_call()
        role_clause = " OR ".join(f'"{r}"' for r in roles[:3]) if roles else '"Java Intern"'
        loc_clause = " OR ".join(f'"{loc}"' for loc in locations[:3]) if locations else "India"
        query = f"({role_clause}) ({loc_clause}) internship apply"

        sdk = self._resolve_sdk_client()
        if sdk is not None:
            response = sdk.search(query, params={"limit": limit})
            items = response.get("data", []) if isinstance(response, dict) else list(response or [])
        else:
            response = self._post(
                "/search",
                {
                    "query": query,
                    "limit": limit,
                    "scrapeOptions": {"formats": ["markdown"]},
                },
            )
            items = response.get("data", [])

        now = datetime.now(timezone.utc)
        results: list[DiscoveredJobRaw] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            url = str(item.get("url") or metadata.get("sourceURL") or "").strip()
            if not url:
                continue
            title = str(item.get("title") or metadata.get("title") or "Unknown Role").strip()
            raw_text = str(item.get("markdown") or item.get("description") or "").strip()
            company = str(item.get("company") or metadata.get("ogSiteName") or "Unknown").strip()
            location = str(item.get("location") or "Unknown").strip()
            results.append(
                DiscoveredJobRaw(
                    source_url=url,
                    title=title,
                    company=company,
                    location=location,
                    work_mode=str(item.get("work_mode") or "Unknown"),
                    stipend_text=str(item.get("stipend") or "Not stated"),
                    duration_text=str(item.get("duration") or "Not stated"),
                    employer_url=str(item.get("employer_url") or url),
                    apply_url=str(item.get("apply_url") or url),
                    raw_text=raw_text or title,
                    discovered_at=now,
                )
            )
        return results

    def verify_employer_page(self, url: str) -> VerifiedPageResult:
        """Scrape an employer URL and classify verification state conservatively."""
        self._consume_call()
        target_url = canonicalize_url(url) or url
        checked_at = datetime.now(timezone.utc)

        sdk = self._resolve_sdk_client()
        if sdk is not None:
            response = sdk.scrape_url(target_url, params={"formats": ["markdown"]})
        else:
            response = self._post(
                "/scrape",
                {"url": target_url, "formats": ["markdown"], "onlyMainContent": True},
            )

        if response.get("_blocked"):
            return VerifiedPageResult(
                url=target_url,
                status=VerificationStatus.UNVERIFIED,
                is_open=False,
                extracted_text="",
                evidence="Target site returned HTTP 403 / access restriction.",
                reason="Site access restricted; not bypassed",
                checked_at=checked_at,
            )

        data = response.get("data", response) if isinstance(response, dict) else {}
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        status_code = metadata.get("statusCode")
        markdown = str(data.get("markdown") or data.get("content") or "").strip()

        if status_code in (401, 403, 404, 410):
            status = (
                VerificationStatus.CLOSED
                if status_code in (404, 410)
                else VerificationStatus.UNVERIFIED
            )
            return VerifiedPageResult(
                url=target_url,
                status=status,
                is_open=False,
                extracted_text=markdown,
                evidence=f"Employer page responded with statusCode={status_code}.",
                reason="Listing unavailable or access-gated on employer source",
                checked_at=checked_at,
            )

        if not markdown:
            return VerifiedPageResult(
                url=target_url,
                status=VerificationStatus.UNVERIFIED,
                is_open=False,
                extracted_text="",
                evidence="Employer page returned empty extractable content.",
                reason="Insufficient content extracted from employer page",
                checked_at=checked_at,
            )

        lower = markdown.lower()
        if any(tok in lower for tok in ("applications closed", "no longer accepting", "position filled")):
            return VerifiedPageResult(
                url=target_url,
                status=VerificationStatus.CLOSED,
                is_open=False,
                extracted_text=markdown,
                evidence="Employer page contains closed-application notice.",
                reason="Applications closed on employer page",
                checked_at=checked_at,
            )

        if any(tok in lower for tok in ("captcha", "verify you are human", "sign in to view")):
            return VerifiedPageResult(
                url=target_url,
                status=VerificationStatus.UNVERIFIED,
                is_open=False,
                extracted_text=markdown,
                evidence="Employer page requires login or anti-bot verification.",
                reason="Page gated by login or CAPTCHA (not bypassed)",
                checked_at=checked_at,
            )

        return VerifiedPageResult(
            url=target_url,
            status=VerificationStatus.VERIFIED_OPEN,
            is_open=True,
            extracted_text=markdown,
            evidence=markdown[:240],
            reason="Employer page accessible and appears open for applications",
            checked_at=checked_at,
        )
