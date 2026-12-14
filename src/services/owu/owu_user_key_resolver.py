"""Resolve a specific OWU user's most recent unexpired API key.

Used by the per-user header-trust path in :func:`require_auth`. OWU
UI sets ``X-OpenWebUI-User-Id`` on every upstream call when
``ENABLE_FORWARD_USER_INFO_HEADERS=true``; the auth layer calls
:meth:`OwuUserKeyResolver.get_for_user` with that UUID and stashes
the returned ``sk-...`` on ``request.state.owu_bearer`` so PR-D2
wiring forwards it to OWU REST and OWU's per-user ACL filters every
KB / template / tool response down to the caller's scope.

Sibling of :class:`OwuApiKeyResolver` (admin path); they share the
same schema assumptions about OWU's ``api_key`` table. Differences:

  * Per-user cache (``dict[user_id, (token, expiry)]``) vs. the
    admin's single-value cache — multi-user traffic doesn't thrash
    one slot.
  * Returns ``None`` when the user has no key rather than raising:
    the caller converts that into a 401 with operator guidance
    ("create an API key in OWU"). DB-level failures still raise so
    503 stays distinct from "user has no key".
  * No admin lookup step — the user_id arrives pre-resolved from
    the trusted header, so the query is a direct row read.
"""

from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.db.session import engine
from src.interfaces.owu.i_owu_user_key_resolver import IOwuUserKeyResolver

logger = logging.getLogger(__name__)


_CACHE_TTL_SECONDS: float = 60.0

_DB_TIMEOUT_SECONDS: float = 5.0


def _owu_error(*args: object, **kwargs: object) -> Exception:
    from src.services.owu.owu_knowledge_service import OwuKnowledgeError

    return OwuKnowledgeError(*args, **kwargs)


class OwuUserKeyResolver(IOwuUserKeyResolver):
    """Postgres-backed implementation — newest unexpired key per user."""

    def __init__(self, db_engine: AsyncEngine | None = None) -> None:
        self._engine = db_engine or engine
        self._cache: dict[str, tuple[str, float]] = {}

    async def get_for_user(self, user_id: str) -> str | None:
        if not user_id:
            return None
        now = time.monotonic()
        cached = self._cache.get(user_id)
        if cached is not None and now < cached[1]:
            return cached[0]

        token = await self._fetch_from_db(user_id)
        if token is not None:
            self._cache[user_id] = (token, now + _CACHE_TTL_SECONDS)
        return token

    async def _fetch_from_db(self, user_id: str) -> str | None:
        """One round-trip per cache miss. Returns the plaintext key or
        ``None`` when the user has no usable row."""
        now_epoch = int(time.time())
        sql = text(
            'SELECT "key" FROM api_key '
            "WHERE user_id = :user_id "
            "AND (expires_at IS NULL OR expires_at > :now_epoch) "
            "ORDER BY created_at DESC LIMIT 1"
        )
        try:
            async with asyncio.timeout(_DB_TIMEOUT_SECONDS):
                async with self._engine.begin() as conn:
                    row = (
                        await conn.execute(
                            sql,
                            {"user_id": user_id, "now_epoch": now_epoch},
                        )
                    ).first()
        except TimeoutError as exc:
            logger.error(
                "OwuUserKeyResolver: DB lookup for user_id=%s exceeded %.1fs",
                user_id,
                _DB_TIMEOUT_SECONDS,
            )
            raise _owu_error(
                "Timed out reading the OWU api_key table — Postgres is slow "
                "or overloaded. Retry the request in a moment.",
            ) from exc
        except Exception as exc:
            logger.warning(
                "OwuUserKeyResolver: DB query failed for user_id=%s: %s: %s",
                user_id,
                type(exc).__name__,
                exc,
            )
            raise _owu_error(
                "Failed to read the OWU api_key table from Postgres. "
                "Check the fastapi container can reach the postgres "
                "service and that the api_key table exists.",
            ) from exc

        if row is None or not row[0]:
            return None
        return str(row[0])
