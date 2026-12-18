"""Live Firecrawl client (API v2) with quota guards, SDK/REST support, and safe error handling."""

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

# Firecrawl retired the legacy v1 endpoints on 2026-12-10; the client targets v2.
FIRECRAWL_API_BASE = "https://api.firecrawl.dev/v2"

HttpPostFn = Callable[[str, dict[str, Any], dict[str, str], int], tuple[int, dict[str, Any]]]

_SEARCH_ITEM_FIELDS = ("url", "title", "description", "markdown", "metadata")


class DiscoveryError(RuntimeError):
    """Base class for live Firecrawl discovery failures that must be reported."""


class DiscoveryAuthError(DiscoveryError):
    """Raised when Firecrawl authentication fails (HTTP 401)."""


class DiscoveryEndpointRetiredError(DiscoveryError):
    """Raised when Firecrawl reports HTTP 410 for a permanently retired endpoint.

    Retired endpoints must not be retried; callers should surface this error in
    the run summary so the integration can be migrated.
    """

    def __init__(self, message: str, *, endpoint: str = "", status_code: int = 410) -> None:
        super().__init__(message)
        self.endpoint = endpoint
        self.status_code = status_code


class DiscoveryRequestError(DiscoveryError):
    """Raised for non-retired Firecrawl HTTP/transport failures (e.g. 5xx, timeouts)."""


class DiscoveryResponseError(DiscoveryError):
    """Raised when Firecrawl returns a malformed or unexpected success payload."""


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
            if not raw:
                return resp.status, {}
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError as exc:
                raise DiscoveryResponseError(
                    "Firecrawl returned a malformed (non-JSON) HTTP response"
                ) from exc
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw_err) if raw_err else {}
        except json.JSONDecodeError:
            parsed = {"error": raw_err}
        return exc.code, parsed


def _extract_error_detail(data: Any) -> str:
    if isinstance(data, dict):
        for key in ("error", "details", "message"):
            value = data.get(key)
            if value:
                return str(value)
        return ""
    if data is None:
        return ""
    return str(data)


def _first_value(obj: Any, *names: str) -> Any:
    """Read the first non-None field from a mapping or an SDK response object."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return None
    for name in names:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    return None


def _coerce_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _sdk_error_status(exc: Exception) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None)
    return code if isinstance(code, int) else None


def _is_firecrawl_sdk_error(exc: Exception) -> bool:
    try:
        from firecrawl import FirecrawlError  # type: ignore[import-not-found]
    except ImportError:
        return False
    return isinstance(exc, FirecrawlError)


def _is_transport_error(exc: Exception) -> bool:
    try:
        import requests
    except ImportError:  # pragma: no cover - requests ships with the SDK
        return False
    return isinstance(exc, requests.RequestException)


def _blocked_response(status: int, detail: str = "") -> dict[str, Any]:
    return {"_blocked": True, "status": status, "detail": detail}


def _extract_search_items(
    response: Any,
    scrub: Callable[[Any], str] | None = None,
) -> list[Any]:
    """Extract v2 web search results from an SDK SearchData object or REST payload."""
    clean = scrub or (lambda value: " ".join(str(value or "").split())[:250])
    if response is None:
        raise DiscoveryResponseError("Firecrawl search returned an empty response payload")
    if isinstance(response, dict):
        if response.get("success") is False:
            detail = clean(response.get("error") or "unknown")
            raise DiscoveryResponseError(f"Firecrawl search reported failure: {detail}")
        payload = response.get("data", response)
        if not isinstance(payload, dict):
            raise DiscoveryResponseError("Firecrawl search returned a malformed 'data' payload")
        if "web" not in payload:
            raise DiscoveryResponseError(
                "Firecrawl search response is missing the 'web' results list"
            )
        items = payload.get("web")
    elif isinstance(response, (str, bytes, list, tuple, int, float, bool)):
        raise DiscoveryResponseError("Firecrawl search returned an unexpected response type")
    else:
        if not hasattr(response, "web"):
            raise DiscoveryResponseError(
                "Firecrawl search response is missing the 'web' results list"
            )
        items = response.web
    if items is None:
        raise DiscoveryResponseError(
            "Firecrawl search response is missing the 'web' results list"
        )
    if not isinstance(items, (list, tuple)):
        raise DiscoveryResponseError("Firecrawl search 'web' results must be a list")
    return list(items)


_DOCUMENT_MARKERS = (
    "markdown",
    "content",
    "html",
    "rawHtml",
    "metadata",
    "links",
    "screenshot",
    "json",
    "url",
    "title",
)


def _extract_scrape_document(
    response: Any,
    scrub: Callable[[Any], str] | None = None,
) -> Any:
    """Extract the v2 scrape document from an SDK Document object or REST payload."""
    clean = scrub or (lambda value: " ".join(str(value or "").split())[:250])
    if response is None:
        raise DiscoveryResponseError("Firecrawl scrape returned an empty response payload")
    if isinstance(response, dict):
        if response.get("success") is False:
            detail = clean(response.get("error") or "unknown")
            raise DiscoveryResponseError(f"Firecrawl scrape reported failure: {detail}")
        data = response.get("data", response)
        if not isinstance(data, dict):
            raise DiscoveryResponseError("Firecrawl scrape returned a malformed 'data' payload")
        if not any(key in data for key in _DOCUMENT_MARKERS):
            raise DiscoveryResponseError(
                "Firecrawl scrape response is missing document content/metadata fields"
            )
        return data
    if isinstance(response, (str, bytes, list, tuple, int, float, bool)):
        raise DiscoveryResponseError("Firecrawl scrape returned an unexpected response type")
    if not any(
        getattr(response, marker, None) is not None for marker in _DOCUMENT_MARKERS
    ):
        raise DiscoveryResponseError(
            "Firecrawl scrape response is missing document content/metadata fields"
        )
    return response


def _parse_search_item(item: Any, discovered_at: datetime) -> DiscoveredJobRaw:
    """Convert one Firecrawl v2 web result into the existing DiscoveredJobRaw contract."""
    if not isinstance(item, dict) and not any(
        hasattr(item, field) for field in _SEARCH_ITEM_FIELDS
    ):
        raise DiscoveryResponseError("Firecrawl search returned a malformed web result entry")

    metadata = _first_value(item, "metadata")
    url = str(_first_value(item, "url") or "").strip()
    if not url:
        url = str(_first_value(metadata, "source_url", "sourceURL") or "").strip()
    if not url:
        raise DiscoveryResponseError("Firecrawl search returned a web result without a URL")

    title = str(
        _first_value(item, "title")
        or _first_value(metadata, "title", "og_title", "ogTitle")
        or "Unknown Role"
    ).strip()
    markdown = _first_value(item, "markdown")
    description = _first_value(item, "description")
    raw_text = str(markdown or description or "").strip()
    company = str(
        _first_value(item, "company")
        or _first_value(metadata, "og_site_name", "ogSiteName")
        or "Unknown"
    ).strip()
    location = str(_first_value(item, "location") or "Unknown").strip()

    return DiscoveredJobRaw(
        source_url=url,
        title=title,
        company=company,
        location=location,
        work_mode=str(_first_value(item, "work_mode") or "Unknown"),
        stipend_text=str(_first_value(item, "stipend") or "Not stated"),
        duration_text=str(_first_value(item, "duration") or "Not stated"),
        employer_url=str(_first_value(item, "employer_url") or url),
        apply_url=str(_first_value(item, "apply_url") or url),
        raw_text=raw_text or title,
        discovered_at=discovered_at,
    )


class FirecrawlClient:
    """Firecrawl v2 discovery & verification client implementing DiscoveryClient."""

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

    def _scrub(self, text: Any) -> str:
        """Normalize untrusted error text, strip the live API key, and bound length."""
        cleaned = " ".join(str(text or "").split())
        if self._api_key:
            cleaned = cleaned.replace(self._api_key, "[REDACTED]")
        return cleaned[:300]

    def _resolve_sdk_client(self) -> Any:
        if self._sdk_client is not None:
            return self._sdk_client
        if self._http_post is not None:
            return None
        try:
            # firecrawl>=4 exposes the v2 client as `Firecrawl`; never fall back
            # to the retired v1 `FirecrawlApp` integration.
            from firecrawl import Firecrawl  # type: ignore[import-not-found]
        except ImportError:
            return None
        # Keep the SDK default transient retry policy (max_retries=3). HTTP 410
        # responses are mapped to DiscoveryEndpointRetiredError and never retried.
        self._sdk_client = Firecrawl(
            api_key=self._api_key,
            timeout=self._timeout_seconds,
        )
        return self._sdk_client

    def _raise_for_endpoint_status(
        self, endpoint: str, status: int, raw_detail: str = ""
    ) -> None:
        if status == 410:
            detail = self._scrub(raw_detail)
            suffix = f" Server detail: {detail}" if detail else ""
            raise DiscoveryEndpointRetiredError(
                f"Firecrawl endpoint {endpoint} is permanently retired (HTTP 410); "
                f"do not retry. Verify the Firecrawl SDK/API version and update the "
                f"integration to a supported endpoint.{suffix}",
                endpoint=endpoint,
                status_code=410,
            )
        if status == 401:
            raise DiscoveryAuthError("Firecrawl rejected API key (HTTP 401)")
        if status in (402, 429):
            raise DiscoveryQuotaError(f"Firecrawl quota/rate limit exceeded (HTTP {status})")
        detail = self._scrub(raw_detail)
        suffix = f": {detail}" if detail else ""
        raise DiscoveryRequestError(
            f"Firecrawl request to {endpoint} failed (HTTP {status}){suffix}"
        )

    def _post(self, endpoint: str, payload: dict[str, Any]) -> Any:
        post_fn = self._http_post or _default_http_post
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            status, data = post_fn(
                f"{FIRECRAWL_API_BASE}{endpoint}",
                payload,
                headers,
                self._timeout_seconds,
            )
        except DiscoveryError:
            raise
        except json.JSONDecodeError as exc:
            raise DiscoveryResponseError(
                f"Firecrawl request to {endpoint} returned a malformed JSON payload"
            ) from exc
        except Exception as exc:
            if _is_transport_error(exc) or isinstance(exc, (TimeoutError, OSError)):
                detail = self._scrub(str(exc))
                raise DiscoveryRequestError(
                    f"Firecrawl request to {endpoint} failed "
                    f"({type(exc).__name__}): {detail or 'transport error'}"
                ) from exc
            detail = self._scrub(str(exc))
            raise DiscoveryRequestError(
                f"Firecrawl request to {endpoint} failed "
                f"({type(exc).__name__}): {detail or 'unexpected error'}"
            ) from exc
        if isinstance(status, bool) or not isinstance(status, int):
            raise DiscoveryResponseError(
                f"Firecrawl request to {endpoint} returned an invalid HTTP status"
            )
        if status == 403:
            return _blocked_response(status, self._scrub(_extract_error_detail(data)))
        if status >= 400:
            self._raise_for_endpoint_status(
                endpoint, status, _extract_error_detail(data)
            )
        if not isinstance(data, dict):
            raise DiscoveryResponseError(
                f"Firecrawl request to {endpoint} returned a malformed JSON payload"
            )
        if data.get("success") is False:
            detail = self._scrub(_extract_error_detail(data))
            raise DiscoveryResponseError(
                f"Firecrawl request to {endpoint} reported failure: {detail or 'unknown'}"
            )
        return data

    def _call_sdk(
        self,
        sdk: Any,
        endpoint: str,
        call: Callable[[Any], Any],
        *,
        allow_blocked: bool = False,
    ) -> Any:
        try:
            return call(sdk)
        except Exception as exc:
            if isinstance(exc, (DiscoveryError, DiscoveryQuotaError)):
                raise
            status = _sdk_error_status(exc)
            if status is not None:
                if status == 403 and allow_blocked:
                    return _blocked_response(status, self._scrub(str(exc)))
                self._raise_for_endpoint_status(endpoint, status, str(exc))
            if _is_firecrawl_sdk_error(exc):
                detail = self._scrub(str(exc))
                raise DiscoveryRequestError(
                    f"Firecrawl request to {endpoint} failed: {detail or 'unknown error'}"
                ) from exc
            detail = self._scrub(str(exc))
            raise DiscoveryRequestError(
                f"Firecrawl request to {endpoint} failed "
                f"({type(exc).__name__}): {detail or 'unexpected error'}"
            ) from exc

    def search_internships(
        self,
        roles: list[str],
        locations: list[str],
        limit: int = 10,
    ) -> list[DiscoveredJobRaw]:
        """Search Firecrawl v2 for internship listings matching roles and locations."""
        self._consume_call()
        role_clause = " OR ".join(f'"{r}"' for r in roles[:3]) if roles else '"Java Intern"'
        loc_clause = " OR ".join(f'"{loc}"' for loc in locations[:3]) if locations else "India"
        query = f"({role_clause}) ({loc_clause}) internship apply"

        sdk = self._resolve_sdk_client()
        if sdk is not None:
            response = self._call_sdk(
                sdk,
                "/search",
                lambda client: client.search(query, limit=limit),
            )
        else:
            response = self._post(
                "/search",
                {
                    "query": query,
                    "limit": limit,
                    "scrapeOptions": {"formats": ["markdown"]},
                },
            )
        if isinstance(response, dict) and response.get("_blocked"):
            detail = self._scrub(response.get("detail"))
            suffix = f": {detail}" if detail else ""
            raise DiscoveryRequestError(
                f"Firecrawl search denied access (HTTP {response.get('status', 403)}){suffix}"
            )

        items = _extract_search_items(response, self._scrub)
        now = datetime.now(timezone.utc)
        results = [_parse_search_item(item, now) for item in items]
        return results

    def verify_employer_page(self, url: str) -> VerifiedPageResult:
        """Scrape an employer URL via Firecrawl v2 and classify verification conservatively."""
        self._consume_call()
        target_url = canonicalize_url(url) or url
        checked_at = datetime.now(timezone.utc)

        sdk = self._resolve_sdk_client()
        if sdk is not None:
            response = self._call_sdk(
                sdk,
                "/scrape",
                lambda client: client.scrape(
                    target_url,
                    formats=["markdown"],
                    only_main_content=True,
                ),
                allow_blocked=True,
            )
        else:
            response = self._post(
                "/scrape",
                {"url": target_url, "formats": ["markdown"], "onlyMainContent": True},
            )

        if isinstance(response, dict) and response.get("_blocked"):
            return VerifiedPageResult(
                url=target_url,
                status=VerificationStatus.UNVERIFIED,
                is_open=False,
                extracted_text="",
                evidence="Target site returned HTTP 403 / access restriction.",
                reason="Site access restricted; not bypassed",
                checked_at=checked_at,
            )

        data = _extract_scrape_document(response, self._scrub)
        metadata = _first_value(data, "metadata")
        status_code = _coerce_int(_first_value(metadata, "status_code", "statusCode"))
        markdown = str(
            _first_value(data, "markdown") or _first_value(data, "content") or ""
        ).strip()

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
