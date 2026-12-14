"""Service contract for the OWU admin API key resolver."""

from __future__ import annotations

from abc import ABC, abstractmethod


class IOwuApiKeyResolver(ABC):
    """Resolve the bearer token Alka uses to talk to Open WebUI.

    The bearer is **not** stored in Alka's own ``.env`` — it lives in
    OWU's ``api_key`` table, plaintext, keyed off the OWU admin user's
    UUID. Concrete implementations query that table on demand (with a
    short in-process cache) so the operator does not have to copy a
    ``sk-...`` value into ``.env`` after every rotation.

    Failure modes (admin user missing, no key generated yet, key
    expired) are surfaced as :class:`OwuKnowledgeError` so the calling
    MCP handler can format a user-facing message instead of leaking a
    raw SQL / database exception into the response.
    """

    @abstractmethod
    async def get(self) -> str:
        """Return the current OWU bearer token (``sk-...``).

        Cached in-process; the cache TTL is an implementation detail
        but is short enough to pick up a rotation done in the OWU UI
        without a service restart.

        Raises:
            OwuKnowledgeError: when no usable admin API key exists.
        """
        ...
