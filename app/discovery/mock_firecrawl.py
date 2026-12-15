"""Mock Firecrawl client backed by synthetic local fixtures (no API key required)."""

from __future__ import annotations

import json
from pathlib import Path

from app.database.models import DiscoveredJobRaw, VerificationStatus, VerifiedPageResult
from app.discovery.base import DiscoveryQuotaError
from app.discovery.normalizer import canonicalize_url


DEFAULT_SAMPLE_JOBS_PATH = Path("data/sample_jobs/sample_jobs.json")


class MockFirecrawlClient:
    """Deterministic local mock of Firecrawl search and page verification."""

    def __init__(
        self,
        sample_jobs_path: str | Path = DEFAULT_SAMPLE_JOBS_PATH,
        max_calls: int = 20,
        simulate_quota_error: bool = False,
    ) -> None:
        self._sample_jobs_path = Path(sample_jobs_path)
        self._max_calls = max_calls
        self._simulate_quota_error = simulate_quota_error
        self._calls_used = 0
        self._fixtures: list[DiscoveredJobRaw] = self._load_fixtures()

    @property
    def calls_used(self) -> int:
        return self._calls_used

    def _load_fixtures(self) -> list[DiscoveredJobRaw]:
        if not self._sample_jobs_path.is_file():
            return []
        raw_items = json.loads(self._sample_jobs_path.read_text(encoding="utf-8"))
        return [DiscoveredJobRaw.model_validate(item) for item in raw_items]

    def _consume_call(self) -> None:
        if self._simulate_quota_error:
            raise DiscoveryQuotaError("Simulated Firecrawl API quota exhaustion")
        if self._calls_used >= self._max_calls:
            raise DiscoveryQuotaError(
                f"Firecrawl per-run budget reached ({self._max_calls} calls)"
            )
        self._calls_used += 1

    def search_internships(
        self,
        roles: list[str],
        locations: list[str],
        limit: int = 10,
    ) -> list[DiscoveredJobRaw]:
        """Return synthetic internship leads filtered up to `limit`."""
        self._consume_call()
        if not self._fixtures:
            return []

        role_tokens = {token.lower() for role in roles for token in role.split() if len(token) > 2}
        matched: list[DiscoveredJobRaw] = []
        for item in self._fixtures:
            haystack = f"{item.title} {item.raw_text} {item.location}".lower()
            if not role_tokens or any(tok in haystack for tok in role_tokens):
                matched.append(item)
        return matched[:limit]

    def verify_employer_page(self, url: str) -> VerifiedPageResult:
        """Simulate verifying an official employer posting URL against fixture data."""
        self._consume_call()
        canonical_target = canonicalize_url(url)
        for item in self._fixtures:
            candidate_urls = {
                canonicalize_url(item.employer_url),
                canonicalize_url(item.source_url),
                canonicalize_url(item.apply_url),
            }
            if canonical_target in candidate_urls or url in {
                item.employer_url,
                item.source_url,
                item.apply_url,
            }:
                text_lower = item.raw_text.lower()
                if any(
                    marker in text_lower
                    for marker in ("captcha", "login required", "sign in to view", "access denied")
                ):
                    return VerifiedPageResult(
                        url=url,
                        status=VerificationStatus.UNVERIFIED,
                        is_open=False,
                        extracted_text=item.raw_text,
                        evidence="Mock employer page requires login or CAPTCHA verification.",
                        reason="Page gated by access control (not bypassed)",
                    )
                if "applications closed" in text_lower or "closed" in text_lower:
                    return VerifiedPageResult(
                        url=url,
                        status=VerificationStatus.CLOSED,
                        is_open=False,
                        extracted_text=item.raw_text,
                        evidence="Mock employer page explicitly indicates applications are closed.",
                        reason="Listing marked closed on employer page",
                    )
                return VerifiedPageResult(
                    url=url,
                    status=VerificationStatus.VERIFIED_OPEN,
                    is_open=True,
                    extracted_text=item.raw_text,
                    evidence="Mock employer page indicates internship is currently open.",
                    reason="Verified open in synthetic fixture",
                )

        return VerifiedPageResult(
            url=url,
            status=VerificationStatus.UNVERIFIED,
            is_open=False,
            extracted_text="",
            evidence="URL not present in synthetic fixtures.",
            reason="Could not verify listing against employer source",
        )
