"""Service contract for validating incoming Bearer tokens against OWU."""

from __future__ import annotations

from abc import ABC, abstractmethod


class IOwuTokenValidator(ABC):
    """Validate a Bearer token from an inbound HTTP request.

    Concrete implementations check the raw token against OWU's
    ``api_key`` Postgres table — the same table the
    :class:`IOwuApiKeyResolver` reads for outbound calls. By sharing the
    backing store, the operator manages one credential per user in the
    OWU UI and it works for both directions: inbound (OpenCode →
    Alka) and outbound (Alka → OWU).

    Returning the ``user_id`` lets downstream handlers do per-user
    work (audit, pass-through outbound calls, rate limit). The
    validator is **not** an authorization check — it only proves the
    bearer is genuine; the caller decides what they can do with that
    identity.

    Failure modes (missing header, unknown token, expired token) MUST
    raise :class:`fastapi.HTTPException` with status 401 so the
    auth gate behaves identically to any other FastAPI auth dependency.
    """

    @abstractmethod
    async def validate(self, token: str) -> str:
        """Validate the raw Bearer token and return the owning user id.

        Args:
            token: the raw value from ``Authorization: Bearer <token>``
                (already stripped of the ``Bearer`` prefix).

        Returns:
            The OWU ``user_id`` (UUID string) that owns this key. Used
            by downstream handlers for audit and pass-through outbound
            calls.

        Raises:
            fastapi.HTTPException: status 401 when the token is empty,
                unknown, or expired.
        """
        ...
