"""Job normalisation, URL canonicalisation, and provenance-preserving deduplication."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.database.models import (
    DiscoveredJobRaw,
    Job,
    JobVerification,
    ProvenanceRecord,
    VerificationStatus,
)

_TRACKING_PARAM_PREFIXES = ("utm_", "fbclid", "gclid", "mc_", "trk")
_TRACKING_PARAM_NAMES = {"ref", "source", "src", "referrer", "campaign"}

_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:private\s+limited|pvt\.?\s*ltd\.?|limited|ltd\.?|inc\.?|corp\.?|corporation|llc|llp)\b\.?",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"\s+")
_BRACKET_NOISE_RE = re.compile(r"\((?:urgent|immediate|hiring\s+now)\)", re.IGNORECASE)

_LOCATION_ALIASES: dict[str, str] = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "bengaluru, karnataka": "Bengaluru",
    "bangalore, karnataka": "Bengaluru",
    "hyd": "Hyderabad",
    "hyderabad": "Hyderabad",
    "hyderabad, telangana": "Hyderabad",
    "remote": "Remote India",
    "remote india": "Remote India",
    "remote (india)": "Remote India",
    "work from home": "Remote India",
    "wfh": "Remote India",
    "wfh india": "Remote India",
    "pan india": "India",
    "india": "India",
}


def canonicalize_url(url: str) -> str:
    """Normalize scheme/host, strip tracking params, and trim trailing slashes."""
    raw = url.strip()
    if not raw:
        return ""

    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = re.sub(r"/{2,}", "/", parsed.path).rstrip("/") or "/"

    kept_params: list[tuple[str, str]] = []
    for k, v in parse_qsl(parsed.query, keep_blank_values=False):
        k_lower = k.lower()
        if k_lower in _TRACKING_PARAM_NAMES or k_lower.startswith(_TRACKING_PARAM_PREFIXES):
            continue
        kept_params.append((k, v))
    kept_params.sort(key=lambda item: item[0].lower())
    query = urlencode(kept_params)

    return urlunparse((scheme, netloc, path, "", query, ""))


def normalize_whitespace(text: str) -> str:
    """Collapse repeated whitespace and strip ends."""
    return _WHITESPACE_RE.sub(" ", text or "").strip()


def normalize_company_for_fingerprint(company: str) -> str:
    """Normalize company name for deduplication fingerprinting."""
    cleaned = _COMPANY_SUFFIX_RE.sub("", company or "")
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    return normalize_whitespace(cleaned).lower() or "unknown"


def normalize_title_for_display(title: str) -> str:
    """Clean noisy whitespace while preserving the core job title."""
    cleaned = _BRACKET_NOISE_RE.sub("", title or "")
    return normalize_whitespace(cleaned) or "Unknown Role"


def normalize_title_for_fingerprint(title: str) -> str:
    """Canonicalize role title for deduplication fingerprinting."""
    cleaned = normalize_title_for_display(title).lower()
    cleaned = re.sub(r"[^\w\s+]", " ", cleaned)
    return normalize_whitespace(cleaned)


def normalize_location(location: str) -> str:
    """Map common Indian city/remote aliases to canonical location strings."""
    cleaned = normalize_whitespace(location)
    if not cleaned:
        return "Unknown"
    alias = _LOCATION_ALIASES.get(cleaned.lower())
    if alias:
        return alias
    return cleaned


def compute_job_fingerprint(
    company: str,
    title: str,
    location: str,
    canonical_url: str = "",
) -> str:
    """Derive a stable SHA-256 fingerprint from normalized identity fields."""
    norm_company = normalize_company_for_fingerprint(company)
    norm_title = normalize_title_for_fingerprint(title)
    norm_loc = normalize_location(location).lower()

    if norm_company == "unknown" and canonical_url:
        basis = f"url|{canonical_url}"
    else:
        basis = f"{norm_company}|{norm_title}|{norm_loc}"

    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def infer_is_paid(stipend_text: str, raw_text: str) -> bool | None:
    """Determine paid vs unpaid status only from explicit listing evidence."""
    combined = f"{stipend_text} {raw_text}".lower()
    if "unpaid" in combined or "no stipend" in combined:
        return False
    if any(marker in combined for marker in ("inr", "rs.", "rs ", "₹", "/month", "per month")):
        return True
    if "paid internship" in combined:
        return True
    return None


def infer_is_internship(title: str, raw_text: str) -> bool | None:
    """Classify whether the posting explicitly describes an internship."""
    title_lower = (title or "").lower()
    text_lower = (raw_text or "").lower()
    if "intern" in title_lower or "internship" in text_lower:
        return True
    if "full-time" in text_lower or "full time" in text_lower:
        return False
    return None


def _prefer_non_empty(primary: str, fallback: str, unknown_tokens: set[str]) -> str:
    if primary and primary.strip().lower() not in unknown_tokens:
        return primary.strip()
    if fallback and fallback.strip().lower() not in unknown_tokens:
        return fallback.strip()
    return primary or fallback


@dataclass
class DeduplicationResult:
    """Normalized unique jobs plus explicit duplicate audit records."""

    jobs: list[Job] = field(default_factory=list)
    duplicate_records: list[JobVerification] = field(default_factory=list)


def normalize_and_deduplicate(raw_leads: list[DiscoveredJobRaw]) -> DeduplicationResult:
    """Normalize raw discovery leads, merge duplicates, and preserve provenance.

    When multiple raw leads share a fingerprint (or non-empty canonical employer URL),
    the newer posting's attributes are preferred while preserving every source URL
    and timestamp in `Job.provenance`.
    """
    if not raw_leads:
        return DeduplicationResult()

    grouped: dict[str, list[DiscoveredJobRaw]] = {}
    url_to_fp: dict[str, str] = {}

    # Sort newest first so the primary record reflects the freshest listing while
    # retaining older provenance entries.
    ordered_leads = sorted(raw_leads, key=lambda r: r.discovered_at, reverse=True)

    for lead in ordered_leads:
        can_emp = canonicalize_url(lead.employer_url)
        can_src = canonicalize_url(lead.source_url)
        fp = compute_job_fingerprint(
            company=lead.company,
            title=lead.title,
            location=lead.location,
            canonical_url=can_emp or can_src,
        )

        # Also merge if canonical employer URL already seen under another phrasing
        if can_emp and can_emp in url_to_fp:
            fp = url_to_fp[can_emp]
        elif can_emp:
            url_to_fp[can_emp] = fp

        grouped.setdefault(fp, []).append(lead)

    unique_jobs: list[Job] = []
    duplicate_records: list[JobVerification] = []
    unknown_set = {"", "unknown", "not stated"}

    for idx, (fp, leads) in enumerate(grouped.items(), start=1):
        newest = leads[0]
        job_id = f"job_{idx}_{fp[:8]}"

        merged_location = normalize_location(newest.location)
        merged_work_mode = normalize_whitespace(newest.work_mode) or "Unknown"
        merged_stipend = normalize_whitespace(newest.stipend_text) or "Not stated"
        merged_duration = normalize_whitespace(newest.duration_text) or "Not stated"
        merged_employer_url = canonicalize_url(newest.employer_url) or canonicalize_url(
            newest.source_url
        )
        merged_apply_url = canonicalize_url(newest.apply_url) or merged_employer_url
        merged_description = newest.raw_text

        provenance: list[ProvenanceRecord] = []
        for lead_idx, lead in enumerate(leads):
            provenance.append(
                ProvenanceRecord(
                    source_url=canonicalize_url(lead.source_url) or lead.source_url,
                    discovered_at=lead.discovered_at,
                    raw_title=lead.title,
                    raw_location=lead.location,
                    employer_url=canonicalize_url(lead.employer_url) or lead.employer_url,
                    apply_url=canonicalize_url(lead.apply_url) or lead.apply_url,
                )
            )
            if lead_idx > 0:
                merged_location = _prefer_non_empty(
                    merged_location, normalize_location(lead.location), unknown_set
                )
                merged_work_mode = _prefer_non_empty(
                    merged_work_mode, normalize_whitespace(lead.work_mode), unknown_set
                )
                merged_stipend = _prefer_non_empty(
                    merged_stipend, normalize_whitespace(lead.stipend_text), unknown_set
                )
                merged_duration = _prefer_non_empty(
                    merged_duration, normalize_whitespace(lead.duration_text), unknown_set
                )
                if len(lead.raw_text or "") > len(merged_description or ""):
                    merged_description = lead.raw_text

                duplicate_records.append(
                    JobVerification(
                        job_id=job_id,
                        status=VerificationStatus.DUPLICATE,
                        checked_at=newest.discovered_at,
                        evidence=f"Merged duplicate source: {lead.source_url}",
                        reason=f"Matched fingerprint {fp} with newer sighting from {newest.source_url}",
                    )
                )

        unique_jobs.append(
            Job(
                job_id=job_id,
                fingerprint=fp,
                company=normalize_whitespace(newest.company) or "Unknown Company",
                title=normalize_title_for_display(newest.title),
                location=merged_location,
                work_mode=merged_work_mode,
                description=merged_description,
                source_url=canonicalize_url(newest.source_url) or newest.source_url,
                employer_url=merged_employer_url,
                apply_url=merged_apply_url,
                canonical_url=merged_employer_url,
                stipend_text=merged_stipend,
                is_paid=infer_is_paid(merged_stipend, merged_description),
                is_internship=infer_is_internship(newest.title, merged_description),
                duration_text=merged_duration,
                discovered_at=newest.discovered_at,
                provenance=provenance,
            )
        )

    return DeduplicationResult(jobs=unique_jobs, duplicate_records=duplicate_records)
