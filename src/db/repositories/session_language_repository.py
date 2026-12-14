from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_CACHE_MAX_ENTRIES: int = 1024
_MISSING = object()

_cache: OrderedDict[str, object] = OrderedDict()
_cache_lock = Lock()


def _cache_get(session_id: str) -> object:
    if not session_id:
        return None
    with _cache_lock:
        value = _cache.get(session_id)
        if value is None:
            return None
        _cache.move_to_end(session_id)
        return value


def _cache_put(session_id: str, value: object) -> None:
    if not session_id:
        return
    with _cache_lock:
        _cache[session_id] = value
        _cache.move_to_end(session_id)
        while len(_cache) > _CACHE_MAX_ENTRIES:
            _cache.popitem(last=False)


def _cache_invalidate(session_id: str) -> None:
    if not session_id:
        return
    with _cache_lock:
        _cache.pop(session_id, None)


def _cache_clear_all() -> None:
    """Debug / ops escape hatch — invalidate the entire cache."""
    with _cache_lock:
        _cache.clear()


@dataclass(frozen=True)
class SessionLanguage:
    """Snapshot of one session_languages row.

    Attributes:
        session_id:         Stable session identifier.
        locked_lang:        ISO 639-1 code locked on the first user message.
                            Empty string means no lock (row should not exist
                            in that case — empty is only returned by the
                            in-memory fallback).
        translation_target: ISO 639-1 code for a one-shot translate-last
                            directive. Empty string when no directive is
                            active.
    """

    session_id: str
    locked_lang: str
    translation_target: str


async def get_session_language(session: AsyncSession, *, session_id: str) -> SessionLanguage | None:
    """Return the lock row for ``session_id`` or None when no lock exists.

    Reads pass through the process-lifetime cache (negative entries
    included), avoiding a DB round-trip on every request.
    """
    if not session_id:
        return None
    cached = _cache_get(session_id)
    if cached is _MISSING:
        return None
    if cached is not None:
        return cached

    result = await session.execute(
        text(
            """
            SELECT session_id, locked_lang, translation_target
            FROM session_languages
            WHERE session_id = :session_id
            """
        ),
        {"session_id": session_id},
    )
    row = result.fetchone()
    value = (
        SessionLanguage(session_id=row[0], locked_lang=row[1], translation_target=row[2])
        if row is not None
        else None
    )
    _cache_put(session_id, value if value is not None else _MISSING)
    return value


async def lock_session_language(
    session: AsyncSession, *, session_id: str, locked_lang: str
) -> None:
    """Insert the lock row when missing — no-op when one already exists.

    Idempotent. The first writer wins; concurrent callers do not race because
    Postgres serialises the INSERT on the PK conflict.
    """
    if not session_id or not locked_lang:
        return
    await session.execute(
        text(
            """
            INSERT INTO session_languages (session_id, locked_lang)
            VALUES (:session_id, :locked_lang)
            ON CONFLICT (session_id) DO NOTHING
            """
        ),
        {"session_id": session_id, "locked_lang": locked_lang},
    )
    await session.flush()
    _cache_invalidate(session_id)


async def switch_session_language(
    session: AsyncSession, *, session_id: str, locked_lang: str
) -> None:
    """Force the lock to a new language — used for ``switch_language`` directive."""
    if not session_id or not locked_lang:
        return
    await session.execute(
        text(
            """
            INSERT INTO session_languages (session_id, locked_lang)
            VALUES (:session_id, :locked_lang)
            ON CONFLICT (session_id) DO UPDATE
            SET locked_lang = EXCLUDED.locked_lang,
                translation_target = '',
                updated_at = CURRENT_TIMESTAMP
            """
        ),
        {"session_id": session_id, "locked_lang": locked_lang},
    )
    await session.flush()
    _cache_invalidate(session_id)


async def set_translation_target(
    session: AsyncSession, *, session_id: str, translation_target: str
) -> None:
    """Set the one-shot translation_target on an existing lock row.

    No-op when no lock exists yet — callers must lock first.
    """
    if not session_id:
        return
    await session.execute(
        text(
            """
            UPDATE session_languages
            SET translation_target = :translation_target,
                updated_at = CURRENT_TIMESTAMP
            WHERE session_id = :session_id
            """
        ),
        {
            "session_id": session_id,
            "translation_target": translation_target or "",
        },
    )
    await session.flush()
    _cache_invalidate(session_id)


async def clear_translation_target(session: AsyncSession, *, session_id: str) -> None:
    """Clear translation_target after the one-shot directive completes."""
    await set_translation_target(session, session_id=session_id, translation_target="")


async def get_session_language_asyncpg(pool: Any, *, session_id: str) -> SessionLanguage | None:
    """asyncpg variant — same shape as ``get_session_language``.

    Reads pass through the process-lifetime cache (negative entries
    included), avoiding a DB round-trip on every request.
    """
    if not session_id:
        return None
    cached = _cache_get(session_id)
    if cached is _MISSING:
        return None
    if cached is not None:
        return cached

    row = await pool.fetchrow(
        """
        SELECT session_id, locked_lang, translation_target
        FROM session_languages
        WHERE session_id = $1
        """,
        session_id,
    )
    value = (
        SessionLanguage(
            session_id=row["session_id"],
            locked_lang=row["locked_lang"],
            translation_target=row["translation_target"],
        )
        if row is not None
        else None
    )
    _cache_put(session_id, value if value is not None else _MISSING)
    return value


async def lock_session_language_asyncpg(pool: Any, *, session_id: str, locked_lang: str) -> None:
    """asyncpg variant of ``lock_session_language``."""
    if not session_id or not locked_lang:
        return
    await pool.execute(
        """
        INSERT INTO session_languages (session_id, locked_lang)
        VALUES ($1, $2)
        ON CONFLICT (session_id) DO NOTHING
        """,
        session_id,
        locked_lang,
    )
    _cache_invalidate(session_id)


async def switch_session_language_asyncpg(pool: Any, *, session_id: str, locked_lang: str) -> None:
    """asyncpg variant of ``switch_session_language``."""
    if not session_id or not locked_lang:
        return
    await pool.execute(
        """
        INSERT INTO session_languages (session_id, locked_lang)
        VALUES ($1, $2)
        ON CONFLICT (session_id) DO UPDATE
        SET locked_lang = EXCLUDED.locked_lang,
            translation_target = '',
            updated_at = CURRENT_TIMESTAMP
        """,
        session_id,
        locked_lang,
    )
    _cache_invalidate(session_id)


async def set_translation_target_asyncpg(
    pool: Any, *, session_id: str, translation_target: str
) -> None:
    """asyncpg variant of ``set_translation_target``."""
    if not session_id:
        return
    await pool.execute(
        """
        UPDATE session_languages
        SET translation_target = $2,
            updated_at = CURRENT_TIMESTAMP
        WHERE session_id = $1
        """,
        session_id,
        translation_target or "",
    )
    _cache_invalidate(session_id)


async def clear_translation_target_asyncpg(pool: Any, *, session_id: str) -> None:
    """asyncpg variant of ``clear_translation_target``."""
    await set_translation_target_asyncpg(pool, session_id=session_id, translation_target="")
