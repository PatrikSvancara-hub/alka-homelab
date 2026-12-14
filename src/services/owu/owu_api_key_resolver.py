"""Resolve the OWU admin API key from the Postgres ``api_key`` table.

Open WebUI stores user-issued API keys (``sk-...``) plaintext in
``public.api_key`` with one row per (user, key) pair. The MCP bridge
needs **the admin's** key on every ``owu_*`` call — instead of
forcing the operator to copy that value into Alka's ``.env`` after
every rotation, this resolver fetches it lazily from the database the
two services already share and caches it in process memory for a
short window.

Schema assumptions (verified against OWU ≥ 0.5):

  * ``api_key`` table has columns ``id``, ``user_id``, ``"key"``
    (reserved word, double-quoted in SQL), ``expires_at`` (bigint
    epoch, nullable), ``created_at`` (bigint epoch).
  * ``"user"`` (also reserved word) carries the ``role`` column;
    ``role = 'admin'`` identifies workspace admins.
  * The ``"key"`` column is plaintext, **not hashed** — OWU's
    incoming-request auth compares the raw header against this value.

If any of these change in a future OWU release the resolver will
raise :class:`OwuKnowledgeError`. The operator's options at that
point: pin the OWU image to the last working tag, or fall back to a
fixed env-supplied token by re-introducing the previous
``openwebui_admin_token`` setting and short-circuiting :meth:`get`.
"""

from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.db.session import engine
from src.interfaces.owu.i_owu_api_key_resolver import IOwuApiKeyResolver

logger = logging.getLogger(__name__)


_CACHE_TTL_SECONDS: float = 60.0

_DB_TIMEOUT_SECONDS: float = 5.0


def _owu_error(*args: object, **kwargs: object) -> Exception:
    from src.services.owu.owu_knowledge_service import OwuKnowledgeError

    return OwuKnowledgeError(*args, **kwargs)


class OwuApiKeyResolver(IOwuApiKeyResolver):
    """Postgres-backed implementation — picks the most recent unexpired
    API key belonging to the oldest workspace admin user.

    Selection rules (deterministic so behaviour is predictable when
    multiple admins / multiple keys exist):

      1. Admin user = oldest row in ``"user"`` with ``role='admin'``
         (``ORDER BY created_at ASC LIMIT 1``). On a single-admin
         workspace this is unambiguous; on a multi-admin one it
         consistently picks the original owner.
      2. Key = the most recently created **non-expired** key for that
         user (``ORDER BY created_at DESC LIMIT 1``). Newly rotated
         keys take priority over older ones automatically.
      3. ``expires_at IS NULL`` is treated as never-expires (matches
         OWU's UI option ``JWT Expiration = -1``).
    """

    def __init__(self, db_engine: AsyncEngine | None = None) -> None:
        self._engine = db_engine or engine
        self._cached: tuple[str, float] | None = None

    async def get(self) -> str:
        now = time.monotonic()
        if self._cached is not None and now < self._cached[1]:
            return self._cached[0]

        token = await self._fetch_from_db()
        self._cached = (token, now + _CACHE_TTL_SECONDS)
        return token

    async def _fetch_from_db(self) -> str:
        """One round-trip — admin lookup + key fetch in a single
        statement so partial failures (admin exists, no key) surface
        with a tighter error."""
        now_epoch = int(time.time())
        sql = text(
            'SELECT "key" FROM api_key '
            "WHERE user_id = ("
            '  SELECT id FROM "user" '
            "  WHERE role = :role "
            "  ORDER BY created_at ASC LIMIT 1"
            ") "
            "AND (expires_at IS NULL OR expires_at > :now_epoch) "
            "ORDER BY created_at DESC LIMIT 1"
        )
        try:
            async with asyncio.timeout(_DB_TIMEOUT_SECONDS):
                async with self._engine.begin() as conn:
                    row = (
                        await conn.execute(
                            sql,
                            {"role": "admin", "now_epoch": now_epoch},
                        )
                    ).first()
        except TimeoutError as exc:
            logger.error(
                "OwuApiKeyResolver: DB lookup exceeded %.1fs timeout",
                _DB_TIMEOUT_SECONDS,
            )
            raise _owu_error(
                "Timed out reading the OWU admin API key — Postgres is "
                "slow or overloaded. Retry the operation in a moment.",
            ) from exc
        except Exception as exc:
            logger.warning(
                "OwuApiKeyResolver: DB query failed: %s: %s",
                type(exc).__name__,
                exc,
            )
            raise _owu_error(
                "Failed to read the OWU admin API key from Postgres. "
                "Check the fastapi container can reach the postgres "
                "service and that the api_key / user tables exist.",
            ) from exc

        if row is None or not row[0]:
            raise _owu_error(
                "No admin API key found in OWU's api_key table. "
                "Open Open WebUI → Settings → Account → API Keys (as "
                "the workspace admin) and create a key with "
                "JWT Expiration = -1 (never expires).",
            )

        return str(row[0])


class StaticOwuApiKeyResolver(IOwuApiKeyResolver):
    """Resolver that always returns a pre-validated token.

    Used by the per-request OWU bridge DI in :mod:`dependencies` after
    :class:`IOwuTokenValidator` has already proven the caller's
    inbound key is genuine — the service then re-uses **that same
    key** for its outbound OWU REST calls (pass-through). No DB hop,
    no caching, no error path: the heavy lifting happened upstream.

    Keeping the static branch behind the same
    :class:`IOwuApiKeyResolver` interface means the knowledge service
    does not need a parallel code path for "I already know the token";
    it just gets one through the same hook the Postgres-backed
    implementation uses.
    """

    def __init__(self, token: str) -> None:
        self._token = token

    async def get(self) -> str:
        return self._token
