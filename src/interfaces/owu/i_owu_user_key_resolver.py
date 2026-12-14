"""Service contract for the OWU per-user API key resolver."""

from __future__ import annotations

from abc import ABC, abstractmethod


class IOwuUserKeyResolver(ABC):
    """Resolve the bearer token that belongs to a specific OWU user.

    Used by the per-user header-trust path in :func:`require_auth`:
    OWU UI forwards ``X-OpenWebUI-User-Id`` on every upstream call
    (``ENABLE_FORWARD_USER_INFO_HEADERS=true``), and the auth layer
    looks up that user's most recent unexpired ``sk-...`` key in
    OWU's own ``api_key`` table — then stashes it on
    ``request.state.owu_bearer`` so PR-D2 wiring forwards it to OWU
    REST calls and OWU's server-side ACL filters per-user.

    The contract is per-user (vs. :class:`IOwuApiKeyResolver` which
    only knows about the admin) and explicitly nullable: a freshly
    onboarded user without a key returns ``None`` and the caller
    converts that into a clear 401 ("create an API key in OWU"),
    not a 5xx.
    """

    @abstractmethod
    async def get_for_user(self, user_id: str) -> str | None:
        """Return the user's newest unexpired ``sk-...`` key, or None.

        Cached in-process per ``user_id`` with the same short TTL the
        admin resolver uses so a fresh key created in the OWU UI
        propagates within seconds without a restart.

        Args:
            user_id: OWU user UUID (string form). The header carries
                ``X-OpenWebUI-User-Id`` so the caller already has it
                in UUID-string form; no conversion happens here.

        Returns:
            The plaintext key string, or ``None`` if the user has no
            key (never created one or every key has expired).

        Raises:
            OwuKnowledgeError: when Postgres itself is unreachable —
                the caller propagates as 503 so operators can tell
                "your token is missing" from "the DB is down".
        """
        ...
