"""Unit tests for Phase 2 discovery queries, normalisation, deduplication, verification, and FirecrawlClient."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from firecrawl import Firecrawl, FirecrawlError
from firecrawl.v2.types import (
    Document,
    DocumentMetadata,
    SearchData,
    SearchResultWeb,
)

from app.agent.runner import run_agent
from app.config.settings import load_settings
from app.database.models import (
    DiscoveredJobRaw,
    Job,
    RunRecord,
    VerificationStatus,
    VerifiedPageResult,
)
from app.deployment import diagnostics
from app.discovery.base import DiscoveryQuotaError
from app.discovery.firecrawl_client import (
    DiscoveryAuthError,
    DiscoveryEndpointRetiredError,
    DiscoveryRequestError,
    DiscoveryResponseError,
    FirecrawlClient,
)
from app.discovery.normalizer import (
    canonicalize_url,
    compute_job_fingerprint,
    normalize_and_deduplicate,
    normalize_location,
)
from app.discovery.queries import build_discovery_queries
from app.discovery.verifier import verify_jobs
from app.intelligence.mock_gemini import MockGeminiClient
from app.main import main as cli_main


def test_query_builder_respects_priority_and_budget() -> None:
    settings = load_settings(
        env_file=None,
        environ={
            "MOCK_MODE": "true",
            "MAX_FIRECRAWL_CALLS_PER_RUN": "12",
            "PREFERRED_LOCATIONS": "Hyderabad,Remote India,Bengaluru",
        },
    )
    queries = build_discovery_queries(settings)
    assert len(queries) == 3
    assert queries[0].location == "Hyderabad"
    assert "Java Developer Intern" in queries[0].query_text


def test_canonicalize_url_strips_tracking_and_preserves_job_id() -> None:
    raw = "HTTPS://Careers.Example.com/jobs/view/?id=42&utm_source=linkedin&ref=feed/"
    assert canonicalize_url(raw) == "https://careers.example.com/jobs/view?id=42"
    assert canonicalize_url("https://example.com/intern/") == "https://example.com/intern"


def test_normalize_location_and_fingerprint_stability() -> None:
    assert normalize_location("Bangalore") == "Bengaluru"
    assert normalize_location("Hyd") == "Hyderabad"
    assert normalize_location("Remote (India)") == "Remote India"

    fp1 = compute_job_fingerprint("Deccan Cloud Systems", "Java Backend Intern", "Hyderabad")
    fp2 = compute_job_fingerprint("Deccan Cloud Systems Pvt. Ltd.", "Java Backend Intern", "Hyd")
    assert fp1 == fp2


def test_deduplication_prefers_newer_posting_and_preserves_provenance() -> None:
    older = DiscoveredJobRaw(
        source_url="https://board1.example.com/job/1?utm_source=x",
        title="Java Backend Intern",
        company="Deccan Cloud Systems",
        location="Hyd",
        work_mode="Unknown",
        stipend_text="Not stated",
        employer_url="https://careers.example.com/deccan/1",
        raw_text="Java Backend Intern short text.",
        discovered_at=datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc),
    )
    newer = DiscoveredJobRaw(
        source_url="https://board2.example.org/job/1",
        title="Java Backend Intern",
        company="Deccan Cloud Systems Pvt Ltd",
        location="Hyderabad",
        work_mode="Hybrid",
        stipend_text="INR 20,000/month",
        employer_url="https://careers.example.com/deccan/1?ref=board2",
        raw_text="Java Backend Intern detailed description for 2028 batch.",
        discovered_at=datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc),
    )

    result = normalize_and_deduplicate([older, newer])
    assert len(result.jobs) == 1
    assert len(result.duplicate_records) == 1
    assert result.duplicate_records[0].status == VerificationStatus.DUPLICATE

    job = result.jobs[0]
    assert job.location == "Hyderabad"
    assert job.work_mode == "Hybrid"
    assert job.stipend_text == "INR 20,000/month"
    assert job.is_paid is True
    assert job.is_internship is True
    assert len(job.provenance) == 2
    assert job.provenance[0].source_url == "https://board2.example.org/job/1"
    assert job.provenance[1].source_url == "https://board1.example.com/job/1"


class _CountingFakeClient:
    def __init__(self, responses: dict[str, VerifiedPageResult]) -> None:
        self.responses = responses
        self.calls_used = 0
        self.visited_urls: list[str] = []

    def search_internships(self, roles, locations, limit=10):
        return []

    def verify_employer_page(self, url: str) -> VerifiedPageResult:
        self.calls_used += 1
        self.visited_urls.append(url)
        return self.responses[url]


def test_verify_jobs_classifies_all_states_and_caches_duplicate_urls() -> None:
    jobs = [
        Job(
            job_id="j1",
            fingerprint="fp1",
            company="Alpha",
            title="Java Intern",
            location="Hyderabad",
            description="Java internship",
            source_url="https://src.example.com/1",
            employer_url="https://careers.example.com/open",
            apply_url="https://careers.example.com/open/apply",
        ),
        Job(
            job_id="j2",
            fingerprint="fp2",
            company="Alpha",
            title="Java Intern Copy",
            location="Hyderabad",
            description="Java internship",
            source_url="https://src.example.com/2",
            employer_url="https://careers.example.com/open?utm_source=repeat",
            apply_url="https://careers.example.com/open/apply",
        ),
        Job(
            job_id="j3",
            fingerprint="fp3",
            company="Beta",
            title="Backend Intern",
            location="Bengaluru",
            description="Closed",
            source_url="https://src.example.com/3",
            employer_url="https://careers.example.com/closed",
            apply_url="https://careers.example.com/closed",
        ),
        Job(
            job_id="j4",
            fingerprint="fp4",
            company="Gamma",
            title="SDE Intern",
            location="Remote India",
            description="Blocked",
            source_url="https://src.example.com/4",
            employer_url="https://careers.example.com/blocked",
            apply_url="https://careers.example.com/blocked",
        ),
        Job(
            job_id="j5",
            fingerprint="fp5",
            company="Delta",
            title="Full-time Java Engineer",
            location="Pune",
            description="Full-time role",
            source_url="https://src.example.com/5",
            employer_url="https://careers.example.com/fulltime",
            apply_url="https://careers.example.com/fulltime",
        ),
    ]

    client = _CountingFakeClient(
        {
            "https://careers.example.com/open": VerifiedPageResult(
                url="https://careers.example.com/open",
                status=VerificationStatus.VERIFIED_OPEN,
                is_open=True,
                extracted_text="Java Developer Intern open for 2028 batch.",
                evidence="Open internship page",
                reason="Open",
            ),
            "https://careers.example.com/closed": VerifiedPageResult(
                url="https://careers.example.com/closed",
                status=VerificationStatus.CLOSED,
                is_open=False,
                extracted_text="Applications closed.",
                evidence="Closed notice",
                reason="Closed",
            ),
            "https://careers.example.com/blocked": VerifiedPageResult(
                url="https://careers.example.com/blocked",
                status=VerificationStatus.VERIFIED_OPEN,
                is_open=True,
                extracted_text="Please solve CAPTCHA to continue.",
                evidence="Gate detected",
                reason="Open",
            ),
            "https://careers.example.com/fulltime": VerifiedPageResult(
                url="https://careers.example.com/fulltime",
                status=VerificationStatus.VERIFIED_OPEN,
                is_open=True,
                extracted_text="Full-time Senior Engineer position.",
                evidence="Full-time only",
                reason="Open",
            ),
        }
    )

    batch = verify_jobs(jobs, client)
    assert len(batch.verified_open) == 2
    assert len(batch.closed) == 1
    assert len(batch.unverified) == 1
    assert len(batch.rejected) == 1
    # j1 and j2 share canonical URL -> only 1 verify call for both!
    assert client.calls_used == 4


def _fake_response(status_code: int, payload: dict[str, Any]) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response._content = json.dumps(payload).encode("utf-8")
    response.headers["Content-Type"] = "application/json"
    response.url = "https://api.firecrawl.dev/v2/test"
    return response


class _FakeSdk:
    def __init__(
        self,
        *,
        search_response: Any = None,
        scrape_response: Any = None,
        search_error: Exception | None = None,
        scrape_error: Exception | None = None,
    ) -> None:
        self.search_response = search_response
        self.scrape_response = scrape_response
        self.search_error = search_error
        self.scrape_error = scrape_error
        self.search_calls: list[tuple[str, dict[str, Any]]] = []
        self.scrape_calls: list[tuple[str, dict[str, Any]]] = []

    def search(self, query: str, **kwargs: Any) -> Any:
        self.search_calls.append((query, kwargs))
        if self.search_error is not None:
            raise self.search_error
        return self.search_response

    def scrape(self, url: str, **kwargs: Any) -> Any:
        self.scrape_calls.append((url, kwargs))
        if self.scrape_error is not None:
            raise self.scrape_error
        return self.scrape_response


def test_live_firecrawl_client_mocked_http_transport() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_http(url, payload, headers, timeout):
        assert headers["Authorization"] == "Bearer fc-live-test"
        assert timeout == 30
        calls.append((url, payload))
        if url == "https://api.firecrawl.dev/v2/search":
            return 200, {
                "success": True,
                "data": {
                    "web": [
                        {
                            "url": "https://careers.example.com/java-intern",
                            "title": "Java Intern",
                            "description": "Java Spring Boot Internship in Hyderabad",
                            "metadata": {"ogSiteName": "Example Tech"},
                        }
                    ]
                },
            }
        if url == "https://api.firecrawl.dev/v2/scrape":
            if payload["url"].endswith("/blocked"):
                return 403, {"error": "Forbidden"}
            return 200, {
                "success": True,
                "data": {
                    "markdown": "Java Intern open for 2028 students.",
                    "metadata": {"statusCode": 200},
                },
            }
        raise AssertionError(f"Unexpected URL: {url}")

    client = FirecrawlClient("fc-live-test", max_calls=5, http_post=fake_http)
    leads = client.search_internships(["Java Intern"], ["Hyderabad"], limit=5)
    assert len(leads) == 1
    assert leads[0].source_url == "https://careers.example.com/java-intern"
    assert leads[0].title == "Java Intern"
    assert leads[0].raw_text == "Java Spring Boot Internship in Hyderabad"
    assert leads[0].company == "Example Tech"
    assert leads[0].location == "Unknown"
    search_url, search_payload = calls[0]
    assert search_url == "https://api.firecrawl.dev/v2/search"
    assert '"Java Intern"' in search_payload["query"]
    assert '"Hyderabad"' in search_payload["query"]
    assert search_payload["query"].endswith("internship apply")
    assert search_payload["limit"] == 5
    assert search_payload["scrapeOptions"] == {"formats": ["markdown"]}

    verified = client.verify_employer_page("https://careers.example.com/java-intern")
    assert verified.status == VerificationStatus.VERIFIED_OPEN
    scrape_url, scrape_payload = calls[1]
    assert scrape_url == "https://api.firecrawl.dev/v2/scrape"
    assert scrape_payload == {
        "url": "https://careers.example.com/java-intern",
        "formats": ["markdown"],
        "onlyMainContent": True,
    }

    blocked = client.verify_employer_page("https://careers.example.com/blocked")
    assert blocked.status == VerificationStatus.UNVERIFIED
    assert blocked.is_open is False
    assert client.calls_used == 3


def test_v2_sdk_parses_search_results_and_scrape_documents() -> None:
    sdk = _FakeSdk(
        search_response=SearchData(
            web=[
                SearchResultWeb(
                    url="https://careers.example.com/a",
                    title="Java Intern",
                    description="Backend internship for 2028 batch",
                ),
                Document(
                    url=None,
                    title="Platform Intern",
                    markdown="# Platform Intern\nOpen role",
                    metadata=DocumentMetadata(
                        og_site_name="Example Cloud",
                        source_url="https://careers.example.com/b",
                    ),
                ),
            ]
        ),
        scrape_response=Document(
            url="https://careers.example.com/a",
            markdown="Java Intern open for 2028 students.",
            metadata=DocumentMetadata(status_code=200),
        ),
    )
    client = FirecrawlClient("fc-sdk-secret", sdk_client=sdk)
    leads = client.search_internships(
        ["Java Intern", "Backend Intern"],
        ["Hyderabad", "Remote India"],
        limit=6,
    )
    assert len(sdk.search_calls) == 1
    query, kwargs = sdk.search_calls[0]
    assert '"Java Intern"' in query and '"Backend Intern"' in query
    assert '"Hyderabad"' in query and '"Remote India"' in query
    assert kwargs == {"limit": 6}
    assert len(leads) == 2
    assert leads[0].source_url == "https://careers.example.com/a"
    assert leads[0].title == "Java Intern"
    assert leads[0].raw_text == "Backend internship for 2028 batch"
    assert leads[0].company == "Unknown"
    assert leads[0].employer_url == leads[0].source_url
    assert leads[1].source_url == "https://careers.example.com/b"
    assert leads[1].company == "Example Cloud"
    assert leads[1].raw_text == "# Platform Intern\nOpen role"

    verified = client.verify_employer_page(
        "https://careers.example.com/a?utm_source=linkedin"
    )
    assert len(sdk.scrape_calls) == 1
    assert sdk.scrape_calls[0][0] == "https://careers.example.com/a"
    assert sdk.scrape_calls[0][1] == {
        "formats": ["markdown"],
        "only_main_content": True,
    }
    assert verified.status == VerificationStatus.VERIFIED_OPEN
    assert verified.extracted_text == "Java Intern open for 2028 students."
    assert client.calls_used == 2


def test_live_client_uses_v2_sdk_and_real_request_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, str], dict[str, Any], Any]] = []

    def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
        calls.append((url, dict(headers or {}), dict(json or {}), timeout))
        if url.endswith("/v2/search"):
            return _fake_response(
                200,
                {
                    "success": True,
                    "data": {
                        "web": [
                            {
                                "url": "https://careers.example.com/java",
                                "title": "Java Intern",
                                "description": "Java and Spring internship",
                            }
                        ]
                    },
                },
            )
        if url.endswith("/v2/scrape"):
            return _fake_response(
                200,
                {
                    "success": True,
                    "data": {
                        "markdown": "Java Intern open for 2028.",
                        "metadata": {
                            "statusCode": 200,
                            "sourceURL": "https://careers.example.com/java",
                        },
                    },
                },
            )
        raise AssertionError(f"Unexpected SDK URL: {url}")

    monkeypatch.setattr(requests, "post", fake_post)
    client = FirecrawlClient("fc-sdk-live-test", timeout_seconds=9)
    leads = client.search_internships(["Java Intern"], ["Hyderabad"], limit=3)
    assert len(leads) == 1
    assert leads[0].source_url == "https://careers.example.com/java"
    assert leads[0].raw_text == "Java and Spring internship"

    verified = client.verify_employer_page(
        "https://careers.example.com/java?utm_source=test"
    )
    assert verified.status == VerificationStatus.VERIFIED_OPEN
    assert len(calls) == 2
    search_url, search_headers, search_payload, search_timeout = calls[0]
    assert search_url == "https://api.firecrawl.dev/v2/search"
    assert search_headers["Authorization"] == "Bearer fc-sdk-live-test"
    assert search_timeout == 9
    assert '"Java Intern"' in search_payload["query"]
    assert search_payload["limit"] == 3
    scrape_url, scrape_headers, scrape_payload, scrape_timeout = calls[1]
    assert scrape_url == "https://api.firecrawl.dev/v2/scrape"
    assert scrape_headers["Authorization"] == "Bearer fc-sdk-live-test"
    assert scrape_timeout == 9
    assert scrape_payload["url"] == "https://careers.example.com/java"
    assert scrape_payload["formats"] == ["markdown"]
    assert scrape_payload["onlyMainContent"] is True


def test_v2_empty_search_results_return_empty_list() -> None:
    client = FirecrawlClient(
        "fc-empty",
        http_post=lambda u, p, h, t: (200, {"success": True, "data": {"web": []}}),
    )
    assert client.search_internships(["Java"], ["Hyderabad"]) == []
    assert client.calls_used == 1

    sdk = _FakeSdk(search_response=SearchData(web=[]))
    sdk_client = FirecrawlClient("fc-empty-sdk", sdk_client=sdk)
    assert sdk_client.search_internships(["Java"], ["Hyderabad"], limit=2) == []
    assert sdk.search_calls[0][1] == {"limit": 2}


@pytest.mark.parametrize(
    "payload",
    [
        {"success": True},
        {"success": True, "data": {}},
        {"success": True, "data": {"web": None}},
        {"success": True, "data": {"web": "not-a-list"}},
        {"success": True, "data": {"web": [{"title": "Missing URL"}]}},
        {"success": True, "data": {"web": ["not-an-object"]}},
        {"success": False, "error": "search failed"},
        {"success": True, "data": "malformed"},
    ],
)
def test_v2_malformed_search_response_raises_instead_of_empty(
    payload: dict[str, Any],
) -> None:
    client = FirecrawlClient(
        "fc-malformed-search",
        http_post=lambda u, p, h, t: (200, payload),
    )
    with pytest.raises(DiscoveryResponseError):
        client.search_internships(["Java"], ["Hyderabad"])


def test_v2_malformed_sdk_search_response_raises() -> None:
    missing_web = _FakeSdk(search_response=SearchData(web=None))
    with pytest.raises(DiscoveryResponseError):
        FirecrawlClient("fc", sdk_client=missing_web).search_internships(
            ["Java"], ["Hyderabad"]
        )

    bad_item = _FakeSdk(search_response=SimpleNamespace(web=["bad-entry"]))
    with pytest.raises(DiscoveryResponseError):
        FirecrawlClient("fc", sdk_client=bad_item).search_internships(
            ["Java"], ["Hyderabad"]
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"success": True, "data": {}},
        {"success": True, "data": "not-a-dict"},
        {"success": False, "error": "scrape failed"},
    ],
)
def test_v2_malformed_scrape_response_raises(payload: dict[str, Any]) -> None:
    client = FirecrawlClient(
        "fc-malformed-scrape",
        http_post=lambda u, p, h, t: (200, payload),
    )
    with pytest.raises(DiscoveryResponseError):
        client.verify_employer_page("https://careers.example.com/job")


def test_v2_malformed_sdk_scrape_response_raises() -> None:
    sdk = _FakeSdk(scrape_response=SimpleNamespace())
    client = FirecrawlClient("fc", sdk_client=sdk)
    with pytest.raises(DiscoveryResponseError):
        client.verify_employer_page("https://careers.example.com/job")
    assert client.calls_used == 1


def test_http_410_reports_retired_endpoint_and_never_retries() -> None:
    calls: list[str] = []
    secret = "fc-live-secret-123"

    def fake_http(url, payload, headers, timeout):
        calls.append(url)
        return 410, {"error": f"Gone for {secret}"}

    client = FirecrawlClient(secret, http_post=fake_http)
    with pytest.raises(DiscoveryEndpointRetiredError) as exc_info:
        client.search_internships(["Java"], ["Hyderabad"])
    assert len(calls) == 1
    assert client.calls_used == 1
    message = str(exc_info.value)
    assert "HTTP 410" in message
    assert "/search" in message
    assert "retired" in message
    assert "do not retry" in message
    assert secret not in message
    assert "[REDACTED]" in message
    assert exc_info.value.endpoint == "/search"
    assert exc_info.value.status_code == 410

    scrape_client = FirecrawlClient(
        "fc-gone",
        http_post=lambda u, p, h, t: (410, {"error": "Endpoint gone"}),
    )
    with pytest.raises(DiscoveryEndpointRetiredError) as scrape_exc:
        scrape_client.verify_employer_page("https://careers.example.com/job")
    assert "/scrape" in str(scrape_exc.value)


def test_sdk_http_410_reports_retired_endpoint_and_is_not_retried() -> None:
    sdk = _FakeSdk(search_error=FirecrawlError("Gone", status_code=410))
    client = FirecrawlClient("fc", sdk_client=sdk)
    with pytest.raises(DiscoveryEndpointRetiredError) as exc_info:
        client.search_internships(["Java"], ["Hyderabad"])
    assert len(sdk.search_calls) == 1
    assert client.calls_used == 1
    assert "HTTP 410" in str(exc_info.value)
    assert "do not retry" in str(exc_info.value)
    assert exc_info.value.endpoint == "/search"


def test_transient_failures_surface_as_request_errors() -> None:
    for status in (408, 500, 502, 503):
        client = FirecrawlClient(
            "fc-transient",
            http_post=lambda u, p, h, t, s=status: (s, {"error": "temporary"}),
        )
        with pytest.raises(DiscoveryRequestError):
            client.search_internships(["Java"], ["Hyderabad"])
        assert client.calls_used == 1

    def timeout_post(u, p, h, t):
        raise requests.Timeout("timed out")

    timeout_client = FirecrawlClient("fc-timeout", http_post=timeout_post)
    with pytest.raises(DiscoveryRequestError):
        timeout_client.search_internships(["Java"], ["Hyderabad"])

    sdk_500 = _FakeSdk(search_error=FirecrawlError("server error", status_code=500))
    with pytest.raises(DiscoveryRequestError):
        FirecrawlClient("fc", sdk_client=sdk_500).search_internships(
            ["Java"], ["Hyderabad"]
        )

    sdk_transport = _FakeSdk(search_error=requests.ConnectionError("connection reset"))
    with pytest.raises(DiscoveryRequestError):
        FirecrawlClient("fc", sdk_client=sdk_transport).search_internships(
            ["Java"], ["Hyderabad"]
        )


def test_rest_search_403_is_error_not_empty_discovery() -> None:
    client = FirecrawlClient(
        "fc-search-blocked",
        http_post=lambda u, p, h, t: (403, {"error": "Forbidden"}),
    )
    with pytest.raises(DiscoveryRequestError):
        client.search_internships(["Java"], ["Hyderabad"])
    assert client.calls_used == 1


def test_sdk_retries_transient_failure_but_not_410(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = [
        _fake_response(502, {"success": False, "error": "bad gateway"}),
        _fake_response(
            200,
            {
                "success": True,
                "data": {
                    "web": [
                        {
                            "url": "https://careers.example.com/retry-ok",
                            "title": "Java Intern",
                            "description": "Recovered after transient failure",
                        }
                    ]
                },
            },
        ),
    ]
    calls: list[str] = []

    def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
        calls.append(url)
        return responses.pop(0)

    monkeypatch.setattr(requests, "post", fake_post)
    sdk = Firecrawl(api_key="fc-retry", backoff_factor=0.0)
    assert sdk._v2_client.http_client.max_retries == 3
    client = FirecrawlClient("fc-retry", sdk_client=sdk)
    leads = client.search_internships(["Java"], ["Hyderabad"])
    assert len(leads) == 1
    assert leads[0].source_url == "https://careers.example.com/retry-ok"
    assert len(calls) == 2

    calls_410: list[str] = []

    def fake_post_410(url, headers=None, json=None, timeout=None, **kwargs):
        calls_410.append(url)
        return _fake_response(410, {"success": False, "error": "endpoint retired"})

    monkeypatch.setattr(requests, "post", fake_post_410)
    client_410 = FirecrawlClient(
        "fc-retry",
        sdk_client=Firecrawl(api_key="fc-retry", backoff_factor=0.0),
    )
    with pytest.raises(DiscoveryEndpointRetiredError):
        client_410.search_internships(["Java"], ["Hyderabad"])
    assert len(calls_410) == 1


def test_live_firecrawl_client_handles_auth_and_quota_errors() -> None:
    client_401 = FirecrawlClient(
        "fc-bad",
        http_post=lambda u, p, h, t: (401, {"error": "Invalid key"}),
    )
    with pytest.raises(DiscoveryAuthError):
        client_401.search_internships(["Java"], ["Hyderabad"])

    for status in (402, 429):
        client_limit = FirecrawlClient(
            "fc-limit",
            http_post=lambda u, p, h, t, s=status: (s, {"error": "Limit"}),
        )
        with pytest.raises(DiscoveryQuotaError):
            client_limit.verify_employer_page("https://careers.example.com/1")

    for status, expected in (
        (401, DiscoveryAuthError),
        (402, DiscoveryQuotaError),
        (429, DiscoveryQuotaError),
    ):
        sdk = _FakeSdk(scrape_error=FirecrawlError("API error", status_code=status))
        client = FirecrawlClient("fc", sdk_client=sdk)
        with pytest.raises(expected):
            client.verify_employer_page("https://careers.example.com/1")


def test_firecrawl_client_enforces_per_run_call_budget() -> None:
    sdk = _FakeSdk(search_response=SearchData(web=[]))
    client = FirecrawlClient("fc-budget", max_calls=1, sdk_client=sdk)
    assert client.search_internships(["Java"], ["Hyderabad"]) == []
    assert client.calls_used == 1
    with pytest.raises(DiscoveryQuotaError):
        client.verify_employer_page("https://careers.example.com/job")
    assert len(sdk.search_calls) == 1
    assert sdk.scrape_calls == []


def test_v2_search_output_deduplicates_and_normalizes() -> None:
    sdk = _FakeSdk(
        search_response=SearchData(
            web=[
                SearchResultWeb(
                    url="https://careers.example.com/jobs/42/?utm_source=linkedin",
                    title="Java Backend Intern (Urgent)",
                    description="Hyderabad 2028 batch",
                ),
                SearchResultWeb(
                    url="https://careers.example.com/jobs/42",
                    title="Java Backend Intern",
                    description="Hyderabad 2028 batch internship",
                ),
            ]
        )
    )
    client = FirecrawlClient("fc-dedupe", sdk_client=sdk)
    leads = client.search_internships(["Java Backend Intern"], ["Hyderabad"])
    assert len(leads) == 2
    result = normalize_and_deduplicate(leads)
    assert len(result.jobs) == 1
    assert len(result.duplicate_records) == 1
    job = result.jobs[0]
    assert job.title == "Java Backend Intern"
    assert job.canonical_url == "https://careers.example.com/jobs/42"
    assert job.source_url == "https://careers.example.com/jobs/42"
    assert len(job.provenance) == 2


def test_runner_records_retired_endpoint_failure_in_history_and_summary(
    tmp_path,
) -> None:
    class _RetiredDiscovery:
        calls_used = 0

        def search_internships(self, roles, locations, limit=10):
            raise DiscoveryEndpointRetiredError(
                "Firecrawl endpoint /search is permanently retired (HTTP 410); "
                "do not retry.",
                endpoint="/search",
                status_code=410,
            )

        def verify_employer_page(self, url):
            raise AssertionError("verification should not run after discovery failure")

    history_path = tmp_path / "history.json"
    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "MOCK_MODE": "true",
            "GENERATED_OUTPUT_DIR": str(tmp_path / "generated"),
            "JOB_HISTORY_BACKEND": "local",
            "JOB_HISTORY_PATH": str(history_path),
        },
    )
    record = run_agent(
        settings,
        discovery_client=_RetiredDiscovery(),
        llm_client=MockGeminiClient(),
    )
    assert record.quota_status == "ok"
    assert record.counts["discovered"] == 0
    assert len(record.errors) == 1
    assert record.errors[0]["category"] == "discovery_endpoint_retired"
    assert "HTTP 410" in record.errors[0]["message"]
    assert history_path.is_file()

    payload = diagnostics.build_diagnostics_payload(
        {
            "MOCK_MODE": "true",
            "JOB_HISTORY_BACKEND": "local",
            "JOB_HISTORY_PATH": str(history_path),
            "AGENT_EXIT_CODE": "1",
        }
    )
    summary = diagnostics.render_step_summary(payload)
    assert "Agent exit code: `1`" in summary
    assert "Last run errors: `1`" in summary
    assert "discovery_endpoint_retired" in summary


def test_cli_returns_failure_when_discovery_error_is_recorded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = RunRecord(
        run_id="run_discovery_failure",
        started_at=datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc),
        completed_at=datetime(2026, 12, 18, 2, 1, tzinfo=timezone.utc),
        counts={"discovered": 0},
        errors=[
            {
                "stage": "pipeline",
                "category": "discovery_endpoint_retired",
                "message": "Firecrawl endpoint /search is permanently retired (HTTP 410)",
            }
        ],
        quota_status="ok",
    )
    monkeypatch.setattr(
        "app.main.run_agent", lambda settings, sample_jobs_path=None: record
    )
    exit_code = cli_main(["--mock", "--env-file", "nonexistent.env"])
    assert exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["errors"][0]["category"] == "discovery_endpoint_retired"
    assert "HTTP 410" in payload["errors"][0]["message"]


def test_runner_records_generic_discovery_failure_in_history_and_summary(
    tmp_path,
) -> None:
    class _MalformedDiscovery:
        calls_used = 0

        def search_internships(self, roles, locations, limit=10):
            raise DiscoveryResponseError(
                "Firecrawl search returned a malformed 'data' payload"
            )

        def verify_employer_page(self, url):
            raise AssertionError("verification should not run after discovery failure")

    history_path = tmp_path / "history.json"
    settings = load_settings(
        env_file=tmp_path / "missing.env",
        environ={
            "MOCK_MODE": "true",
            "GENERATED_OUTPUT_DIR": str(tmp_path / "generated"),
            "JOB_HISTORY_BACKEND": "local",
            "JOB_HISTORY_PATH": str(history_path),
        },
    )
    record = run_agent(
        settings,
        discovery_client=_MalformedDiscovery(),
        llm_client=MockGeminiClient(),
    )
    assert record.quota_status == "ok"
    assert record.counts["discovered"] == 0
    assert len(record.errors) == 1
    assert record.errors[0]["stage"] == "pipeline"
    assert record.errors[0]["category"] == "discovery_error"
    assert "malformed" in record.errors[0]["message"]

    payload = diagnostics.build_diagnostics_payload(
        {
            "MOCK_MODE": "true",
            "JOB_HISTORY_BACKEND": "local",
            "JOB_HISTORY_PATH": str(history_path),
            "AGENT_EXIT_CODE": "1",
        }
    )
    summary = diagnostics.render_step_summary(payload)
    assert "Last run errors: `1`" in summary
    assert "discovery_error" in summary
