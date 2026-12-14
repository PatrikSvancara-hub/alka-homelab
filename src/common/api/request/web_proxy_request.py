"""SearXNG-shape proxy query params (GET /api/v1/web/searxng-proxy/search).

Mirror of the upstream SearXNG ``/search`` query params so OWU can repoint
``SEARXNG_QUERY_URL`` at this endpoint without code change. Validation
rules live here so the controller stays a thin wrapper.

Plan: docs/plans/plan_web_search_standardized_api.md §5.3 + §5.4.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.core.search_time_range import SearchTimeRange

_ALLOWED_CATEGORIES: frozenset[str] = frozenset(
    {"general", "news", "it", "images", "videos", "music", "files", "science", "social_media"}
)

_CATEGORY_ALIASES: dict[str, str] = {
    "shopping": "it",
    "shop": "it",
    "products": "it",
    "product": "it",
    "store": "it",
    "stores": "it",
    "e-shop": "it",
    "eshop": "it",
    "ecommerce": "it",
    "buy": "it",
    "maps": "general",
    "map": "general",
    "dictionary": "general",
    "lyrics": "general",
    "radio": "general",
}


def normalize_categories(categories: str | None) -> tuple[str, list[str]]:
    """Normalize a comma-separated categories string to SearXNG-valid values.

    Returns ``(normalized, dropped)`` — ``normalized`` is never empty
    (unknown names degrade to ``general``, aliased names map to their
    SearXNG equivalent), ``dropped`` lists the original names that had
    no exact match so callers can surface the fallback to the model.
    """
    cats = (categories or "general,news").strip()
    normalized: list[str] = []
    dropped: list[str] = []
    for raw in cats.split(","):
        category = raw.strip().lower()
        if not category:
            continue
        if category in _ALLOWED_CATEGORIES:
            mapped = category
        elif category in _CATEGORY_ALIASES:
            mapped = _CATEGORY_ALIASES[category]
            dropped.append(category)
        else:
            mapped = "general"
            dropped.append(category)
        if mapped not in normalized:
            normalized.append(mapped)
    if not normalized:
        normalized = ["general"]
    return ",".join(normalized), dropped


@dataclass(frozen=True, slots=True)
class SearXngQueryParams:
    """Validated query params forwarded to the upstream SearXNG container.

    Construct via ``from_request_query()`` so validation lives in one
    place. The dataclass itself is frozen — once the controller hands it
    to the service, downstream code cannot mutate caller intent.
    """

    q: str
    language: str
    categories: str
    pageno: int
    time_range: SearchTimeRange | None
    safesearch: int | None
    result_count_cap: int

    @classmethod
    def from_request_query(
        cls,
        q: str,
        format: str,
        language: str | None,
        categories: str | None,
        pageno: int | None,
        time_range: str | None,
        safesearch: int | None,
        result_count_cap: int,
    ) -> SearXngQueryParams:
        """Validate raw query params; raise ``ValueError`` on bad input.

        The controller catches ``ValueError`` and maps to HTTP 400.
        """
        if format and format.lower() != "json":
            raise ValueError(f"format={format!r} is not supported by the proxy — use format=json")

        q_clean = (q or "").strip()
        if not q_clean:
            raise ValueError("q is required")
        if len(q_clean) > 400:
            raise ValueError(f"q exceeds 400 chars (got {len(q_clean)})")

        cats = (categories or "general,news").strip()
        for category in cats.split(","):
            if category.strip() and category.strip() not in _ALLOWED_CATEGORIES:
                raise ValueError(
                    f"unknown category {category!r} — allowed: {sorted(_ALLOWED_CATEGORIES)}"
                )

        page = pageno if pageno and pageno >= 1 else 1
        cap = max(1, min(result_count_cap, 50))

        tr = SearchTimeRange.parse(time_range)

        return cls(
            q=q_clean,
            language=(language or "auto").strip(),
            categories=cats,
            pageno=page,
            time_range=tr,
            safesearch=safesearch,
            result_count_cap=cap,
        )
