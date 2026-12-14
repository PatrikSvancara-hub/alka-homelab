"""Fixed-token implementation of :class:`IOwuApiKeyResolver`.

Counterpart to :class:`OwuApiKeyResolver` (which reads the admin token
from OWU's ``api_key`` Postgres table). ``FixedTokenResolver`` returns
whatever ``sk-...`` value was given to it at construction time — no DB
lookup, no cache.

Production use case (PR-D1+): an inbound CLI or MCP request arrives
with the caller's own OWU Bearer in
``Authorization: Bearer ...``. ``require_auth`` validates the token and
stashes it on ``request.state.owu_bearer``; downstream code constructs
an :class:`OwuKnowledgeService` / :class:`OwuRetrievalService` with
``FixedTokenResolver(that_bearer)`` so OWU's server-side ACL filters
``list_collections`` / ``list_prompts`` / ``list_tools`` to the
caller's scope.

Why a separate class instead of a constructor flag on
:class:`OwuApiKeyResolver`: the legacy resolver carries a DB engine
reference + a 60-second admin-key cache. Mixing the "fixed token"
shortcut into it would force every test that constructs the legacy
resolver to mock the engine. Two classes, one interface, zero
inheritance — cleanest separation of concerns.
"""

from __future__ import annotations

from src.interfaces.owu.i_owu_api_key_resolver import IOwuApiKeyResolver


class FixedTokenResolver(IOwuApiKeyResolver):
    """Return a verbatim token. No DB, no cache, no rotation handling."""

    def __init__(self, token: str) -> None:
        if not token or not token.strip():
            raise ValueError(
                "FixedTokenResolver requires a non-empty token. Got "
                f"{token!r}. The caller must capture a real OWU Bearer "
                "via require_auth before constructing this resolver.",
            )
        self._token = token

    async def get(self) -> str:
        return self._token
