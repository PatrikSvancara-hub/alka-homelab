"""
Shared SearXNG web-search service.

Public API:
  fetch() — raw SearXNG JSON results

NON-FATAL: any failure returns ``None`` and the caller continues without
web context.

The reformulate/filter/multi-language grounding pipeline
(``_reformulate_query``, ``filter_snippets``, ``get_web_context``,
``get_web_context_multilingual``) was removed outright — its only
callers were the removed classifier-driven retrieval pipeline and the
legacy request dispatchers.
``fetch()`` survives because it also backs the live, mounted SearXNG
proxy route (`src/services/web/searxng_proxy.py`).
"""

import json
import logging
import threading
import time
from collections import deque

from src.common.enums.api.header_type import HeaderType
from src.core.api.http_api_client import HttpApiClient
from src.core.config import settings
from src.core.search_time_range import SearchTimeRange
from src.exceptions.http_api_exceptions import (
    HttpApiError,
    HttpStatusError,
    HttpTimeoutError,
)
from src.utils.web_relevance import gate_results
from src.utils.web_search_cache import cache_get, cache_put, make_key

logger = logging.getLogger(__name__)

_SUSPENSION_WINDOW_S = 60.0
_suspension_events: deque[float] = deque()
_suspension_lock = threading.Lock()


def _record_unresponsive(unresponsive: object) -> int:
    """Append suspension events to the rolling window; return window count."""
    pairs = unresponsive if isinstance(unresponsive, (list, tuple)) else []
    now = time.monotonic()
    with _suspension_lock:
        _suspension_events.extend(now for _ in pairs)
        cutoff = now - _SUSPENSION_WINDOW_S
        while _suspension_events and _suspension_events[0] < cutoff:
            _suspension_events.popleft()
        return len(_suspension_events)


_searxng = HttpApiClient(
    base_url=settings.searxng_url,
    timeout=settings.searxng_timeout,
    name="searxng",
)

_SUPPORTED_LANGUAGES: frozenset[str] = frozenset({"en", "sk", "cs", "de", "fr", "pl", "hu"})

_RATE_LIMIT_STATUSES: frozenset[int] = frozenset({429, 503})


async def fetch(
    query: str,
    language: str = "auto",
    categories: str = "general,news",
    time_range: SearchTimeRange | None = None,
    pageno: int = 1,
    safesearch: int | None = None,
    include_status_meta: bool = False,
) -> list[dict] | None | tuple[list[dict] | None, dict]:
    """
    Fetch results from SearXNG JSON API.
    NON-FATAL — returns None on any failure (never raises; this None
    contract is the module's documented public API since 2026-07 — P7/N4/N7
    carries the rate-limit-vs-outage distinction via opt-in ``meta`` instead
    of an exception so the contract stays intact for every caller).

    Args:
        query:      Search query string
        language:   Language code for results (e.g. "sk", "en", "auto")
        categories: Comma-separated SearXNG categories (e.g. "general,news").
                    For a general/news-only request this is translated to
                    an explicit ``engines=`` param — see workaround note
                    below. Any other category (e.g. "it") passes through
                    unchanged.
        time_range: Optional freshness window (:class:`SearchTimeRange`)
        pageno:     1-based result page forwarded upstream (P3:
                    previously accepted by the proxy but silently dropped,
                    making page 2 identical to page 1)
        safesearch: Optional SearXNG safesearch level (0/1/2); ``None``
                    omits the param so the upstream default applies
        include_status_meta: Opt-in richer return (P7) — when True the
                    result is ``(results_or_None, meta)`` with
                    ``meta["error_status"]`` (HTTP code of a failed live
                    upstream call, None on success/timeout/transport
                    error) and ``meta["unresponsive_engines"]`` (SearXNG
                    suspension list from the live — or, on a cache hit,
                    cached — upstream response). Callers that pass True
                    can map 429/503 to a matching client status instead
                    of a uniform 502.

    Returns:
        List of result dicts (up to searxng_max_results) or None on failure;
        a ``(results, meta)`` tuple when ``include_status_meta`` is True.
    """

    def _wrap(results: list[dict] | None, meta: dict):
        return (results, meta) if include_status_meta else results

    lang_param = language if language in _SUPPORTED_LANGUAGES else "auto"

    cache_key = make_key(
        "searxng_fetch",
        query,
        lang_param,
        categories,
        time_range or "",
        pageno,
        safesearch if safesearch is not None else "",
    )
    cached = cache_get(cache_key)
    if cached is not None:
        logger.debug("SearXNG fetch: cache hit for query=%r", query)
        cached_results, cached_unresponsive = cached
        return _wrap(
            list(cached_results),
            {"error_status": None, "unresponsive_engines": list(cached_unresponsive)},
        )

    request_params = {
        "q": query,
        "format": "json",
        "language": lang_param,
        "pageno": pageno,
    }
    if safesearch is not None:
        request_params["safesearch"] = safesearch
    category_set = {c.strip() for c in categories.split(",") if c.strip()}
    if category_set and category_set <= {"general", "news"}:
        request_params["engines"] = settings.searxng_general_news_engines
    else:
        request_params["categories"] = categories
    if time_range:
        request_params["time_range"] = time_range

    try:
        resp = await _searxng.get(
            "/search",
            params=request_params,
            headers={HeaderType.X_FORWARDED_FOR: "127.0.0.1"},
        )
        data = resp.json()
        results = data.get("results", [])
        unresponsive = data.get("unresponsive_engines", [])
        suspensions_60s = _record_unresponsive(unresponsive)
        logger.info(
            "searxng_fetch: unresponsive_engines_json=%s suspensions_last_60s=%d",
            json.dumps(unresponsive, ensure_ascii=False, default=str),
            suspensions_60s,
        )
        if settings.searxng_relevance_gate_enabled:
            gated = gate_results(query, results)
            if len(gated) != len(results):
                logger.info(
                    "SearXNG relevance gate: dropped %d/%d snippet(s) for query=%r",
                    len(results) - len(gated),
                    len(results),
                    query,
                )
            results = gated
        logger.debug(
            "SearXNG fetch: query=%r lang=%s categories=%s pageno=%d results=%d",
            query,
            lang_param,
            categories,
            pageno,
            len(results),
        )
        capped = results[: settings.searxng_max_results]
        if capped:
            ttl_override: float | None = None
            try:
                from src.services.web.searxng_proxy import _detect_intent_heuristic

                if _detect_intent_heuristic(query) == "latest":
                    ttl_override = float(settings.web_searxng_cache_ttl_latest_s)
            except Exception as exc:
                logger.warning("searxng_fetch: intent probe failed (%s)", exc)
            cache_put(cache_key, (list(capped), unresponsive), ttl_s=ttl_override)
        return _wrap(
            list(capped), {"error_status": None, "unresponsive_engines": list(unresponsive)}
        )
    except HttpTimeoutError:
        logger.warning("SearXNG timeout for query: %s", query)
        return _wrap(None, {"error_status": None, "unresponsive_engines": []})
    except HttpStatusError as exc:
        if exc.status_code in _RATE_LIMIT_STATUSES:
            logger.warning(
                "SearXNG rate-limited (HTTP %s) for query: %s — immediate fallback required",
                exc.status_code,
                query,
            )
        else:
            logger.warning(
                "SearXNG HTTP error %s for query: %s",
                exc.status_code,
                query,
            )
        return _wrap(None, {"error_status": exc.status_code, "unresponsive_engines": []})
    except HttpApiError as exc:
        logger.warning("SearXNG fetch failed: %s", exc)
        return _wrap(None, {"error_status": None, "unresponsive_engines": []})
