"""
Public SearXNG package.

Re-exports the small public surface of :mod:`src.ai.searxng.searxng`
so callers never reach into the implementation file directly. Anything
prefixed with ``_`` in the implementation stays private; if a caller
needs it, it should be promoted to the public list below first.

``filter_snippets`` / ``get_web_context`` /
``get_web_context_multilingual`` were removed — see the module docstring
in ``searxng.py`` for why. ``fetch()`` is the only remaining export,
backing the live SearXNG proxy route.
"""

from src.ai.searxng.searxng import fetch

__all__ = [
    "fetch",
]
