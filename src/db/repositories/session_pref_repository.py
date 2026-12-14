"""Async repository for the ``cli_session_prefs`` table.

Session-scoped key/value preferences (reasoning plan F4). Raw SQL so the
repository runs equivalently against Postgres and the SQLite test
backend. Every read filters by (session_id, user_id) — same isolation
invariant as the session task/project tables.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

PREF_REASONING_EFFORT = "reasoning_effort"


async def upsert_pref(
    session: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    pref_key: str,
    pref_value: str,
) -> None:
    """Insert or update one preference row (scope = session+user+key)."""
    await session.execute(
        text(
            """
            INSERT INTO cli_session_prefs
                (session_id, user_id, pref_key, pref_value, updated_at)
            VALUES (:session_id, :user_id, :pref_key, :pref_value, CURRENT_TIMESTAMP)
            ON CONFLICT (session_id, user_id, pref_key)
            DO UPDATE SET pref_value = :pref_value, updated_at = CURRENT_TIMESTAMP
            """
        ),
        {
            "session_id": session_id,
            "user_id": user_id,
            "pref_key": pref_key,
            "pref_value": pref_value,
        },
    )
    await session.commit()


async def get_pref(
    session: AsyncSession,
    *,
    session_id: str,
    user_id: str,
    pref_key: str,
) -> str | None:
    """Return the preference value, or None when unset."""
    result = await session.execute(
        text(
            """
            SELECT pref_value FROM cli_session_prefs
            WHERE session_id = :session_id
              AND user_id = :user_id
              AND pref_key = :pref_key
            """
        ),
        {
            "session_id": session_id,
            "user_id": user_id,
            "pref_key": pref_key,
        },
    )
    row = result.first()
    return None if row is None else str(row[0])


async def get_pref_for_session(
    session: AsyncSession,
    *,
    session_id: str,
    pref_key: str,
) -> str | None:
    """Return the newest value for (session, key) regardless of writer id.

    The MCP surface stamps rows with the OWU user id while the CLI
    orchestrator identifies callers as ``cli:<session_id>`` — session_id
    is the real preference scope, user_id stays as an audit column.
    """
    result = await session.execute(
        text(
            """
            SELECT pref_value FROM cli_session_prefs
            WHERE session_id = :session_id
              AND pref_key = :pref_key
            ORDER BY updated_at DESC
            LIMIT 1
            """
        ),
        {"session_id": session_id, "pref_key": pref_key},
    )
    row = result.first()
    return None if row is None else str(row[0])
