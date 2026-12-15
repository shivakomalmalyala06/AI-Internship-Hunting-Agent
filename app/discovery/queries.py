"""Discovery search query builder respecting role/location priorities and API budget."""

from __future__ import annotations

from dataclasses import dataclass

from app.config.settings import Settings


@dataclass(frozen=True)
class DiscoveryQuery:
    """Structured search query targeted at internship boards and career pages."""

    role: str
    location: str
    query_text: str


def build_discovery_queries(
    settings: Settings,
    max_queries: int | None = None,
) -> list[DiscoveryQuery]:
    """Build prioritised, budget-aware search queries from user preferences.

    Reserves headroom in `max_firecrawl_calls_per_run` so employer page
    verification calls can run after discovery.
    """
    budget_cap = max(1, settings.max_firecrawl_calls_per_run // 4)
    limit = min(max_queries, budget_cap) if max_queries is not None else budget_cap

    queries: list[DiscoveryQuery] = []
    seen_texts: set[str] = set()

    # Priority 1: Core role + each preferred location in priority order
    for location in settings.preferred_locations:
        for role in settings.target_roles:
            query_text = f'"{role}" "{location}" 2028 OR internship apply'
            if query_text not in seen_texts:
                seen_texts.add(query_text)
                queries.append(
                    DiscoveryQuery(role=role, location=location, query_text=query_text)
                )
            if len(queries) >= limit:
                return queries

    if settings.allow_other_india_locations and len(queries) < limit:
        for role in settings.target_roles:
            query_text = f'"{role}" India internship'
            if query_text not in seen_texts:
                seen_texts.add(query_text)
                queries.append(
                    DiscoveryQuery(role=role, location="India", query_text=query_text)
                )
            if len(queries) >= limit:
                return queries

    return queries
