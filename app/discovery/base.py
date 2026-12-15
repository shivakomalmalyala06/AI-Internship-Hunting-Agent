"""Discovery client protocol and exceptions for internship search and verification."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.database.models import DiscoveredJobRaw, VerifiedPageResult


class DiscoveryQuotaError(RuntimeError):
    """Raised when Firecrawl / discovery call budget or API quota is exceeded."""


@runtime_checkable
class DiscoveryClient(Protocol):
    """Interface implemented by both MockFirecrawlClient and live FirecrawlClient."""

    @property
    def calls_used(self) -> int:
        """Number of discovery/verification requests made during the current run."""
        ...

    def search_internships(
        self,
        roles: list[str],
        locations: list[str],
        limit: int = 10,
    ) -> list[DiscoveredJobRaw]:
        """Search for internship leads matching roles and locations."""
        ...

    def verify_employer_page(self, url: str) -> VerifiedPageResult:
        """Inspect an employer page to check whether the internship is open."""
        ...
