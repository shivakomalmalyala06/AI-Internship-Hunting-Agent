"""Discovery package: query builder, normalization, verification, and Firecrawl clients."""

from app.discovery.base import DiscoveryClient, DiscoveryQuotaError
from app.discovery.firecrawl_client import (
    DiscoveryAuthError,
    DiscoveryEndpointRetiredError,
    DiscoveryError,
    DiscoveryRequestError,
    DiscoveryResponseError,
    FirecrawlClient,
)
from app.discovery.mock_firecrawl import MockFirecrawlClient
from app.discovery.normalizer import (
    DeduplicationResult,
    canonicalize_url,
    compute_job_fingerprint,
    normalize_and_deduplicate,
)
from app.discovery.queries import DiscoveryQuery, build_discovery_queries
from app.discovery.verifier import VerificationBatchResult, verify_jobs

__all__ = [
    "DeduplicationResult",
    "DiscoveryAuthError",
    "DiscoveryClient",
    "DiscoveryEndpointRetiredError",
    "DiscoveryError",
    "DiscoveryQuery",
    "DiscoveryQuotaError",
    "DiscoveryRequestError",
    "DiscoveryResponseError",
    "FirecrawlClient",
    "MockFirecrawlClient",
    "VerificationBatchResult",
    "build_discovery_queries",
    "canonicalize_url",
    "compute_job_fingerprint",
    "normalize_and_deduplicate",
    "verify_jobs",
]
