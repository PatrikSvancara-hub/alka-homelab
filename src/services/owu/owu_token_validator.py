"""Validate inbound Bearer tokens against OWU's ``api_key`` table.

Drops the previous ``CLI_API_KEY=alka-local-...`` shared-secret model.
Each OWU user maintains their own ``sk-...`` key in the OWU UI; that
key serves two purposes:

  * **Inbound** — the user sets it as ``ALKA_API_KEY`` in their shell;
    OpenCode sends it as ``Authorization: Bearer sk-...`` on every MCP
    call. This module validates it.
  * **Outbound** — once validated, FastAPI re-uses the *same* key as
    the Bearer for its own calls into the OWU REST API. The caller
    therefore sees only the OWU workspace surface that OWU's own ACL
    grants them (Patrik = admin = everything; Lucinka = user = only
    her own + shared resources).

This pass-through pattern means Alka stores zero credentials of its
own. Rotating a key in OWU UI → propagates to MCP within ~60 s (the
in-process cache TTL) without an Alka restart.
"""

from __future__ import annotations

import asyncio
import logging
import time

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import settings
from src.db.session import engine
from src.interfaces.owu.i_owu_token_validator import IOwuTokenValidator

logger = logging.getLogger(__name__)


_CACHE_TTL_SECONDS: float = 60.0

_DB_TIMEOUT_SECONDS: float = 5.0


class OwuTokenValidator(IOwuTokenValidator):
    """Postgres-backed implementation — validates against OWU's
    ``api_key`` table on first sight, caches the result.

    The positive cache is keyed on the raw token string. Misses are
    held in a SHORT-TTL bounded negative cache (H1b) so a flood of the
    same invalid token doesn't hit Postgres per request; the TTL is
    small (seconds) so a freshly-created key starts working with only a
    brief lag. 503 (DB unreachable) is never cached — that must retry.
    """

    def __init__(self, db_engine: AsyncEngine | None = None) -> None:
        self._engine = db_engine or engine
        self._cache: dict[str, tuple[str, float]] = {}
        self._negative: dict[str, float] = {}

    async def validate(self, token: str) -> str:
        token = (token or "").strip()
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing Bearer token",
            )

        now = time.monotonic()
        cached = self._cache.get(token)
        if cached is not None and now < cached[1]:
            return cached[0]

        neg_expiry = self._negative.get(token)
        if neg_expiry is not None:
            if now < neg_expiry:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=(
                        "Invalid or expired API key. Generate one in OWU "
                        "UI → Settings → Account → API Keys."
                    ),
                )
            del self._negative[token]

        user_id = await self._lookup(token)
        if user_id is None:
            ttl = settings.owu_token_negative_cache_ttl_seconds
            cap = settings.owu_token_negative_cache_max
            if ttl > 0 and cap > 0 and len(self._negative) < cap:
                self._negative[token] = now + ttl
            logger.info(
                "OwuTokenValidator: rejected token (prefix=%s...)",
                token[:6],
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=(
                    "Invalid or expired API key. Generate one in OWU "
                    "UI → Settings → Account → API Keys."
                ),
            )

        self._cache[token] = (user_id, now + _CACHE_TTL_SECONDS)
        return user_id

    async def _lookup(self, token: str) -> str | None:
        """Single-statement DB query — return ``user_id`` if the token
        exists and isn't expired, ``None`` otherwise.

        Accepts ANY role (admin or user) — Alka's auth gate trusts
        OWU's own user-management surface for who is allowed to issue
        keys; per-resource ACL still lives in OWU and applies when the
        caller's key is passed through on outbound REST calls.
        """
        now_epoch = int(time.time())
        sql = text(
            "SELECT user_id FROM api_key "
            'WHERE "key" = :token '
            "AND (expires_at IS NULL OR expires_at > :now_epoch) "
            "LIMIT 1"
        )
        try:
            async with asyncio.timeout(_DB_TIMEOUT_SECONDS):
                async with self._engine.begin() as conn:
                    row = (
                        await conn.execute(
                            sql,
                            {"token": token, "now_epoch": now_epoch},
                        )
                    ).first()
        except TimeoutError as exc:
            logger.error(
                "OwuTokenValidator: DB lookup exceeded %.1fs timeout",
                _DB_TIMEOUT_SECONDS,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=("API key check timed out — try again in a moment."),
            ) from exc
        except Exception as exc:
            logger.exception("OwuTokenValidator: DB query failed")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=("Could not verify API key — Alka's Postgres is unreachable."),
            ) from exc

        if row is None:
            return None
        return str(row[0])
