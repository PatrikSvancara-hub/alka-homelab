"""``mcp.alka-web-search`` — the web-search-only MCP server.

OpenCode's ``mcp`` config can enable web search independently
of the OWU bridge / session task tools. Same Bearer + ``X-Homelab``
gate as ``mcp.alka``, different URL and a single-tool catalogue.

The endpoint is mounted at ``POST /api/v1/mcp/search``.

See ``documentations/MCP.md`` for the ``alka-web-search`` client configuration.

Protocol skeleton (dispatch/initialize/tools-list/tools-call) lives in
:class:`src.services.api.mcp.protocol_base.McpProtocolServiceBase` —
identical behaviour to ``mcp.alka``, just a different tool catalogue
and a single ``_execute_tool`` branch.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.common.api.mcp import McpToolCallResult
from src.common.enums.mcp.tool_name import McpToolName
from src.core.config import settings
from src.interfaces.web.i_searxng_proxy_service import ISearXngProxyService
from src.services.api.mcp.catalog import _SEARCH_TOOLS
from src.services.api.mcp.protocol_base import McpProtocolServiceBase
from src.services.api.mcp.results import _err, _ok
from src.utils.web_search_rate import sliding_window_ok

logger = logging.getLogger(__name__)

_CONTENT_URL_RE = re.compile(r"URL: (\S+)")


def _web_search_rate_ok(identity: str) -> bool:
    """Record one call for ``identity``; False when the 60 s cap is hit.

    Thin wrapper over the shared sliding-window helper (extracted in P6 so
    the OWU proxy route enforces the same semantics — behavior identical
    to the original F3 in-place implementation).
    """
    return sliding_window_ok("mcp_web_search", identity, settings.mcp_web_search_rate_limit_per_min)


class McpWebSearchService(McpProtocolServiceBase):
    """``mcp.alka-search`` — single-tool MCP server: ``web_search``."""

    _tools = _SEARCH_TOOLS

    def __init__(
        self,
        searxng_proxy_service: ISearXngProxyService | None = None,
    ) -> None:
        """Optionally inject a custom SearXNG proxy backend for tests.
        Production callers leave the argument out and the service
        constructs the default implementation."""
        if searxng_proxy_service is None:
            from src.services.web.searxng_proxy import SearXngProxyService

            searxng_proxy_service = SearXngProxyService()
        self._searxng = searxng_proxy_service

    async def _execute_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        session: AsyncSession,
    ) -> McpToolCallResult:
        if name == McpToolName.WEB_SEARCH:
            return await self._tool_web_search(arguments)
        return _err(f"unknown tool: {name}")

    async def _tool_web_search(
        self,
        args: dict[str, Any],
    ) -> McpToolCallResult:
        """Search the web via the SearXNG proxy service (read-only).

        Snippets are trimmed to a per-intent count by default
        (``filter=false`` returns the raw engine output, up to
        ``max_results``). Snippet filtering uses
        ``src/utils/web_snippet_filter.py`` without calling a model. Engine failures
        degrade to an explanatory error — the model continues without
        web context.
        """
        from src.common.api.request.web_proxy_request import (
            SearXngQueryParams,
            normalize_categories,
        )
        from src.utils.web_snippet_filter import (
            SNIPPET_CONTENT_CHAR_CAP,
            filter_web_snippets,
            format_snippet,
        )

        query = (args.get("query") or "").strip()
        if not query:
            return _err("'query' is required and must be non-empty.")

        identity = (args.get("user_id") or "").strip() or "anonymous"
        if not _web_search_rate_ok(identity):
            return _err(
                "Web search rate limit reached "
                f"({settings.mcp_web_search_rate_limit_per_min}/min per user). "
                "Wait a moment and retry, or answer from already-fetched results.",
            )

        max_results = args.get("max_results") or 7
        try:
            max_results = max(1, min(int(max_results), settings.mcp_web_search_max_results))
        except (TypeError, ValueError):
            max_results = 7

        cats, dropped_cats = normalize_categories(args.get("categories"))

        try:
            params = SearXngQueryParams.from_request_query(
                q=query,
                format="json",
                language=(args.get("language") or "auto"),
                categories=cats,
                pageno=1,
                time_range=(args.get("time_range") or None),
                safesearch=0,
                result_count_cap=max_results,
            )
        except ValueError as exc:
            return _err(f"invalid search arguments: {exc}")

        try:
            payload = await self._searxng.proxy_search(params)
        except Exception as exc:
            logger.warning("mcp: web_search failed: %s: %s", type(exc).__name__, exc)
            return _err(
                "SearXNG is unreachable — web search temporarily unavailable. "
                "Continue without live web context or try again later.",
            )

        results = list(payload.get("results") or [])[:max_results]
        fallback_note = ""
        if dropped_cats:
            fallback_note = (
                f"[note: categories {', '.join(sorted(set(dropped_cats)))} are not SearXNG "
                f"categories — searched as {params.categories!r} instead]\n"
            )
        if not results:
            return _ok(f"{fallback_note}No web results for {query!r}. Try different keywords.")

        use_filter = args.get("filter")
        use_filter = True if use_filter is None else bool(use_filter)

        text: str | None = None
        if use_filter:
            from src.services.web.searxng_proxy import _detect_intent_heuristic

            text = await filter_web_snippets(
                results,
                query,
                _detect_intent_heuristic(query),
            )
        if not text:
            text = "\n".join(
                format_snippet(i + 1, r, SNIPPET_CONTENT_CHAR_CAP) for i, r in enumerate(results)
            )

        content_blocks = await self._web_search_content_blocks(args, query, text, results)
        return _ok(fallback_note + text + content_blocks)

    @staticmethod
    async def _web_search_content_blocks(
        args: dict[str, Any],
        query: str,
        chosen_text: str,
        results: list[dict],
    ) -> str:
        """Build the ``--- Content from [N] <url> ---`` blocks (or "").

        SSRF containment: candidate URLs are ONLY those present in the
        SearXNG payload (already reachability-guarded by the proxy);
        URLs the filter model might have invented never match the
        allowlist. ``include_content`` defaults by query intent —
        latest / lookup want the answer, listing enumerations are
        already covered by the snippets. Non-fatal on every failure.
        """
        from src.services.web.searxng_proxy import _detect_intent_heuristic
        from src.utils.web_content_fetch import fetch_page_texts

        max_pages = settings.mcp_web_search_content_max_pages
        if max_pages <= 0:
            return ""
        include = args.get("include_content")
        if include is None:
            include = _detect_intent_heuristic(query) in ("latest", "lookup")
        if not include:
            return ""

        ordered_urls = [u for u in ((r.get("url") or "").strip() for r in results) if u]
        allowed = set(ordered_urls)
        seen_order = [u for u in _CONTENT_URL_RE.findall(chosen_text) if u in allowed]
        candidates = list(dict.fromkeys(seen_order or ordered_urls))[:max_pages]

        try:
            pages = await fetch_page_texts(
                candidates,
                max_chars=settings.mcp_web_search_content_max_chars,
                timeout=settings.mcp_web_search_content_timeout,
            )
        except Exception as exc:
            logger.warning("mcp: web_search content fetch failed: %s", exc)
            return ""
        if not pages:
            return ""

        index_of = {u: i + 1 for i, u in enumerate(ordered_urls)}
        blocks = [
            f"--- Content from [{index_of.get(url, '?')}] {url} ---\n{page_text}"
            for url, page_text in pages
        ]
        return "\n\n" + "\n\n".join(blocks)
