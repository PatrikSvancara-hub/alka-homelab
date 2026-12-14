"""SearXNG-shape proxy with Alka intelligence layer.

Forwards GET ``/api/v1/web/searxng-proxy/search`` to the internal
SearXNG container, applies URL guard, and returns a SearXNG-shaped JSON
so OWU can swap ``SEARXNG_QUERY_URL`` upstream with zero code change.

NEVER-BREAK invariant: any failure in the intelligence layer falls back
to raw SearXNG passthrough — the proxy returns 5xx ONLY when the
upstream SearXNG container is itself unreachable.

Plan: docs/plans/plan_web_search_standardized_api.md §5.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from urllib.parse import urlsplit

from src.ai.searxng.searxng import fetch as searxng_fetch
from src.common.api.request.web_proxy_request import SearXngQueryParams
from src.core.config import settings
from src.core.url_guard import _normalize_url, validate_urls
from src.exceptions.base import AppException, ValidationException
from src.exceptions.http_api_exceptions import (
    HttpApiError,
    HttpStatusError,
    HttpTimeoutError,
)
from src.interfaces.web.i_searxng_proxy_service import ISearXngProxyService
from src.utils.web_relevance import _strip_diacritics

logger = logging.getLogger(__name__)


_INTENT_LATEST = (
    "najnovsi",
    "najnovsie",
    "najnovsia verzia",
    "posledna verzia",
    "latest",
    "today",
    "yesterday",
    "news",
    "this week",
    "this month",
    "dnes",
    "vcera",
    "tento tyzden",
    "now",
    "current",
    "currently",
    "recent",
    "recently",
    "update",
    "new version",
    "just released",
    "prave teraz",
    "aktualne",
)
_INTENT_LISTING = (
    "zoznam",
    "list",
    "top ",
    "best",
    "najlep",
    "nejlep",
    "tipy",
    "recommend",
    "odporuc",
    "odporúč",
    "random",
    "all versions",
    "all models",
    "which versions",
    "ktore su",
    "vsetky verzie",
)
_INTENT_LOOKUP = (
    "ake je",
    "what is",
    "is x",
    "existuje",
    "exists",
    "does x",
    "ma x",
    "support",
)


_INTENT_STEM_PREFIX_LEN = 7
"""Word-initial prefix compared for keys opted into ``_INTENT_STEM_KEYS``.
7 is the shortest prefix that stays collision-free against the nearest
neighbour word: "suppose" vs key "support" share only 5 chars ("suppo"),
so web_relevance's 5-char stems would misfire here."""

_INTENT_STEM_KEYS: frozenset[str] = frozenset({"aktualne"})
"""Opt-in set for the word-initial stem fallback — one deliberate key at a
time, never a blanket rule.

A blanket 7-char stem rule over all tuple keys is NOT safe: independent
verification caught the real English word "recommencement"
flipping the intent via the "recommend" stem ("yesterda" likewise).
"aktualne" is the only key that needs the fallback today — SK/CZ adjective
endings ("aktuálny/aktuálna/aktualni") can never substring-match the ASCII
key after diacritic stripping, while every other key already covers its
inflections by substring ("najnovsi" ⊂ "najnovsia"). New members require
an EN-collision review; the negative tests in
tests/test_searxng_grounding_fix.py lock this property."""


def _intent_key_matches(key: str, q: str, tokens: list[str]) -> bool:
    """One intent key against a normalized query.

    Substring match as before; the word-initial stem fallback applies ONLY
    to keys explicitly listed in ``_INTENT_STEM_KEYS``. Phrase keys keep
    strict substring semantics.
    """
    if key in q:
        return True
    if key not in _INTENT_STEM_KEYS:
        return False
    stem = key[:_INTENT_STEM_PREFIX_LEN]
    return any(token.startswith(stem) for token in tokens)


def _detect_intent_heuristic(query: str) -> str:
    """Cheap intent classification (~1ms). Drives snippet length cap
    in the formatter and downstream prompt rules elsewhere."""
    q = _strip_diacritics(query).lower()
    tokens = q.split()
    if any(_intent_key_matches(k, q, tokens) for k in _INTENT_LATEST):
        return "latest"
    if any(_intent_key_matches(k, q, tokens) for k in _INTENT_LISTING):
        return "listing"
    if any(_intent_key_matches(k, q, tokens) for k in _INTENT_LOOKUP):
        return "lookup"
    return "general"


_CANONICAL_BOOST_TOP_N = 8
"""Boost window: only the first ``_CANONICAL_BOOST_TOP_N`` post-guard results
are examined, mirroring the caller-side result count (TASK.md P3: "top-8")."""

_BOOSTABLE_INTENTS = frozenset({"latest", "lookup"})
"""Intent set the boost applies to. Listing/general stay untouched — promoting
a canonical host in a listing query would destroy the diversification the
caller asked for (TASK.md P3: "inak žiadny zásah")."""


def _canonical_host_allowlist() -> list[str]:
    """Parsed ``WEB_SEARXNG_CANONICAL_HOSTS`` (domains, lowercase, no paths).

    Entries are matched only as a full host or a subdomain suffix
    (``python.org`` ⊃ ``www.python.org``); path components in a malformed
    entry can therefore never match — matching is against the URL's hostname.
    """
    raw = settings.web_searxng_canonical_hosts or ""
    return [h.strip().lower().lstrip(".") for h in raw.split(",") if h.strip()]


def _canonical_boost(results: list[dict], intent: str) -> list[dict]:
    """Move the first allowlisted result within the top-8 window to position 1.

    Pure and defensive by contract (caller wraps in the never-break net):
    intent outside ``_BOOSTABLE_INTENTS``, empty allowlist, no allowlisted
    host in the window, or an already-first canonical host all return the
    input list unchanged (identity — TASK.md P3: "bez allowlist hitu =
    identity"). Relative order of everything else is preserved.
    """
    if intent not in _BOOSTABLE_INTENTS or not results:
        return results
    allowlist = _canonical_host_allowlist()
    if not allowlist:
        return results
    window = results[:_CANONICAL_BOOST_TOP_N]
    for idx, snippet in enumerate(window):
        url = (snippet.get("url") or "").strip()
        if not url:
            continue
        try:
            host = (urlsplit(url).hostname or "").lower().rstrip(".")
        except ValueError:
            continue
        if not host:
            continue
        if any(host == d or host.endswith(f".{d}") for d in allowlist):
            if idx == 0:
                return results
            boosted = [snippet] + [s for j, s in enumerate(window) if j != idx]
            boosted.extend(results[_CANONICAL_BOOST_TOP_N:])
            return boosted
    return results


async def _apply_url_guard(
    snippets: list[dict],
    timeout: float | None = None,
) -> tuple[list[dict], bool]:
    """Drop snippets whose URL fails host-match reachability check.

    Returns ``(accepted, guard_failed)`` (P5, N1/B17). ``guard_failed=True``
    means the check could not run (timeout / any guard exception) and the
    input list came back unchanged — the caller then does raw passthrough
    (never-break invariant). ``guard_failed=False`` makes ``accepted`` an
    AUTHORITATIVE verdict: an empty list is a real "nothing is reachable"
    answer and must NOT be silently replaced by the unvalidated raw input.
    Contract caveat (audit Z1): code outside the internal try (list prep,
    verdict loop) may still raise for malformed input — callers must keep
    the surrounding ``except Exception`` net, as ``proxy_search`` does.
    """
    if not snippets:
        return snippets, False

    urls = [(s.get("url") or "").strip() for s in snippets]
    candidates = [u for u in urls if u]
    if not candidates:
        return snippets, False

    try:
        wait_timeout = (
            timeout
            if timeout is not None
            else float(settings.web_searxng_proxy_url_guard_budget_s) + 1.0
        )
        survivors = await asyncio.wait_for(
            validate_urls(candidates),
            timeout=wait_timeout,
        )
    except Exception as exc:
        logger.warning(
            "searxng_proxy: URL guard failed (%s: %s) — keeping all snippets",
            type(exc).__name__,
            exc,
        )
        return snippets, True

    accepted: list[dict] = []
    dropped: list[str] = []
    for snippet, url in zip(snippets, urls, strict=True):
        if not url:
            accepted.append(snippet)
            continue
        if _normalize_url(url) in survivors:
            accepted.append(snippet)
        else:
            dropped.append(url)

    if dropped:
        logger.info(
            "searxng_proxy: URL guard dropped %d unreachable URL(s)",
            len(dropped),
        )
    return accepted, False


_STRICT_YEAR_RE = re.compile(r"\b(?:1[89]\d{2}|20\d{2})\b")
"""4-digit year tokens in the query (decade plausible range 1800-2099).
Version numbers like "3.14" are deliberately NOT years."""

_STRICT_COUNTRY_RULES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"\bsk\b|slovensk|slovak"), ("slovensk", "slovak", ".sk")),
    (re.compile(r"rakous|austria"), ("rakous", ".at")),
    (re.compile(r"\bcz\b|cesk|czech"), ("cesk", "czech", ".cz")),
    (re.compile(r"\bhu\b|madarsk|hungar"), ("madarsk", "hungar", ".hu")),
    (re.compile(r"\bpl\b|polsk|poland"), ("polsk", "poland", ".pl")),
)


def _strict_tokens_gate(results: list[dict], query: str) -> list[dict]:
    """D2 discipline: year/country tokens in the query must appear in the
    snippet (title+content+url) or in its ``publishedDate``.

    Experiment behind ``WEB_SEARXNG_STRICT_TOKENS`` (default off = strict
    identity). Like the URL guard, an executed gate verdict is authoritative
    — an empty kept-list is returned as-is (honest "nothing matches the
    year/country" instead of silently passing D2-violating junk).
    """
    if not settings.web_searxng_strict_tokens or not results:
        return results
    q = _strip_diacritics(query).lower()
    years = set(_STRICT_YEAR_RE.findall(q))
    country_stems: tuple[str, ...] = ()
    for trigger, stems in _STRICT_COUNTRY_RULES:
        if trigger.search(q):
            country_stems += stems
    if not years and not country_stems:
        return results

    kept: list[dict] = []
    for snippet in results:
        hay = _strip_diacritics(
            " ".join(
                (
                    snippet.get("title") or "",
                    snippet.get("content") or "",
                    snippet.get("url") or "",
                )
            )
        ).lower()
        if years:
            published_year = (snippet.get("publishedDate") or "")[:4]
            if published_year not in years and not any(y in hay for y in years):
                continue
        if country_stems and not any(stem in hay for stem in country_stems):
            continue
        kept.append(snippet)
    if len(kept) != len(results):
        logger.info(
            "searxng_proxy: strict-token gate dropped %d/%d snippet(s) q=%r",
            len(results) - len(kept),
            len(results),
            query,
        )
    return kept


def _searxng_shape_response(
    query: str,
    results: list[dict],
    unresponsive_engines: list | None = None,
) -> dict:
    """Reconstruct top-level SearXNG ``/search?format=json`` envelope.

    ``number_of_results`` is the count of items RETURNED after guard +
    caller cap — not an upstream "total hits" total the way raw SearXNG's
    own field means (B7: pageno is functional since P3, so consumers must
    not read this as a pagination total). Empty sibling arrays (``answers``,
    ``corrections``, ``infoboxes``, ``suggestions``) are emitted as ``[]``
    so OWU's response parser sees the same shape it expects from upstream.
    ``unresponsive_engines`` (P7/N7) carries the upstream suspension list
    (e.g. ``[["duckduckgo", "captcha"]]``) verbatim instead of the old
    hardcoded ``[]`` that claimed all engines healthy.
    """
    return {
        "query": query,
        "number_of_results": len(results),
        "results": results,
        "answers": [],
        "corrections": [],
        "infoboxes": [],
        "suggestions": [],
        "unresponsive_engines": list(unresponsive_engines or []),
    }


class SearXngProxyService(ISearXngProxyService):
    """Orchestrates fetch + URL guard + SearXNG-shape response."""

    async def search_from_query(
        self,
        *,
        q: str,
        format: str,
        language: str | None,
        categories: str | None,
        pageno: int | None,
        time_range: str | None,
        safesearch: int | None,
    ) -> dict:
        if not settings.web_searxng_proxy_enabled:
            raise AppException(
                message="SearXNG proxy is disabled (WEB_SEARXNG_PROXY_ENABLED=false)",
                status_code=503,
            )

        try:
            params = SearXngQueryParams.from_request_query(
                q=q,
                format=format,
                language=language,
                categories=categories,
                pageno=pageno,
                time_range=time_range,
                safesearch=safesearch,
                result_count_cap=settings.web_searxng_proxy_result_count_cap,
            )
        except ValueError as exc:
            raise ValidationException(message=str(exc)) from exc

        try:
            return await self.proxy_search(params)
        except (HttpTimeoutError, HttpStatusError, HttpApiError) as exc:
            upstream_code = getattr(exc, "status_code", None)
            status = upstream_code if upstream_code in (429, 503) else 502
            logger.warning("searxng_proxy: upstream error (%s) -> %d", exc, status)
            raise AppException(
                message=f"Upstream SearXNG unavailable: {exc}",
                status_code=status,
            ) from exc

    async def proxy_search(self, params: SearXngQueryParams) -> dict:
        t0 = time.monotonic()

        status_meta: dict = {}
        try:
            raw, status_meta = await searxng_fetch(
                params.q,
                language=params.language,
                categories=params.categories,
                time_range=params.time_range,
                pageno=params.pageno,
                safesearch=params.safesearch,
                include_status_meta=True,
            )
        except (HttpTimeoutError, HttpStatusError, HttpApiError) as exc:
            logger.warning("searxng_proxy: upstream fetch failed (%s)", exc)
            raise

        if raw is None:
            error_status = status_meta.get("error_status")
            if error_status in (429, 503):
                raise HttpStatusError(
                    status_code=error_status,
                    body=f"SearXNG upstream answered HTTP {error_status}",
                    url="searxng-upstream/search",
                )
            raise HttpApiError("SearXNG returned no results (upstream error)")

        intent = _detect_intent_heuristic(params.q)

        try:
            validated, guard_failed = await _apply_url_guard(raw)
            results = raw if guard_failed else validated
            guard_ok = not guard_failed
        except Exception as exc:
            logger.warning(
                "searxng_proxy: intelligence layer crashed (%s: %s) — raw passthrough",
                type(exc).__name__,
                exc,
            )
            results = raw
            guard_ok = False

        if guard_ok:
            try:
                results = _strict_tokens_gate(results, params.q)
                results = _canonical_boost(results, intent)
            except Exception as exc:
                logger.warning(
                    "searxng_proxy: canonical boost crashed (%s: %s) — ranking untouched",
                    type(exc).__name__,
                    exc,
                )

        capped = results[: params.result_count_cap]
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        logger.info(
            "searxng_proxy: q=%r lang=%s cats=%s pageno=%d intent=%s raw=%d capped=%d elapsed=%dms",
            params.q,
            params.language,
            params.categories,
            params.pageno,
            intent,
            len(raw),
            len(capped),
            elapsed_ms,
        )

        return _searxng_shape_response(
            query=params.q,
            results=capped,
            unresponsive_engines=status_meta.get("unresponsive_engines"),
        )
