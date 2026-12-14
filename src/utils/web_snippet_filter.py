from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

SNIPPET_CONTENT_CHAR_CAP: int = 600
"""Content cap per SearXNG snippet shown to the answer model.

Raised from 250-500 (per-intent) to a flat 1000 (see
bugs/plan_searxng_grounding_fix.md) to stop truncating specific facts
out of otherwise-usable snippets. Lowered to 400 (operator decision), then
raised to 600 after Open WebUI integration testing showed that shorter
snapshots could cause repeated searches instead of one targeted page fetch.
"""

_INTENT_LIMITS: dict[str, int] = {"listing": 7, "latest": 5}
_DEFAULT_LIMIT: int = 5


def snippet_len_for_intent(query_intent: str) -> int:
    """Content cap for a snippet — flat across intents (see
    ``SNIPPET_CONTENT_CHAR_CAP``); kept as a function so callers don't
    need to know the constant name."""
    return SNIPPET_CONTENT_CHAR_CAP


def format_snippet(idx: int, r: dict, snippet_len: int) -> str:
    """Format one SearXNG result as ``[N] Title / URL / Date / content``.

    URL sits on its own line so the answer model can cite it verbatim;
    results without a URL drop the line rather than emitting an empty
    placeholder the model could mistake for a citable source.
    ``publishedDate`` (when the engine supplies it) is trimmed to the
    date part — freshness signal for LATEST-type queries.
    """
    title = (r.get("title") or "").strip() or "(no title)"
    url = (r.get("url") or "").strip()
    date = (r.get("publishedDate") or "").strip()[:10]
    content = (r.get("content") or "")[:snippet_len].strip()

    lines = [f"[{idx}] {title}"]
    if url:
        lines.append(f"    URL: {url}")
    if date:
        lines.append(f"    Date: {date}")
    lines.append(f"    {content}")
    return "\n".join(lines)


async def filter_web_snippets(
    snippets: list[dict],
    query: str,
    query_intent: str = "general",
) -> str | None:
    """Trim raw SearXNG snippets to a per-intent count.

    ``query`` is accepted for call-site compatibility and future use but
    no longer consulted — SearXNG's own relevance ranking already orders
    ``snippets``, so this is a plain top-N truncation, not a filter.

    Returns ``None`` when there are no snippets to show.
    """
    if not snippets:
        return None

    limit = _INTENT_LIMITS.get(query_intent, _DEFAULT_LIMIT)
    snippet_len = snippet_len_for_intent(query_intent)
    return "\n".join(format_snippet(i + 1, r, snippet_len) for i, r in enumerate(snippets[:limit]))
