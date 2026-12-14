"""Persistence primitives for idempotent session-registry commands."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class SessionCommandReceiptRow:
    id: int
    user_id: str
    operation: str
    idempotency_key: str
    request_fingerprint: str
    response_text: str | None
    project_id: int | None
    task_id: int | None
    event_ids: tuple[int, ...]
    created_at: datetime
    completed_at: datetime | None


def _row(mapping: dict[str, Any]) -> SessionCommandReceiptRow:
    event_ids = mapping["event_ids"]
    if isinstance(event_ids, str):
        event_ids = json.loads(event_ids)
    return SessionCommandReceiptRow(
        id=mapping["id"],
        user_id=mapping["user_id"],
        operation=mapping["operation"],
        idempotency_key=mapping["idempotency_key"],
        request_fingerprint=mapping["request_fingerprint"],
        response_text=mapping["response_text"],
        project_id=mapping["project_id"],
        task_id=mapping["task_id"],
        event_ids=tuple(event_ids),
        created_at=mapping["created_at"],
        completed_at=mapping["completed_at"],
    )


async def reserve_receipt(
    session: AsyncSession,
    *,
    user_id: str,
    operation: str,
    idempotency_key: str,
    request_fingerprint: str,
) -> SessionCommandReceiptRow | None:
    """Reserve a receipt without raising on a concurrent duplicate request."""
    result = await session.execute(
        text(
            """
            INSERT INTO cli_session_command_receipts
                 (user_id, operation, idempotency_key, request_fingerprint, event_ids)
            VALUES (:user_id, :operation, :idempotency_key, :request_fingerprint, :event_ids)
            ON CONFLICT (user_id, operation, idempotency_key) DO NOTHING
            RETURNING id, user_id, operation, idempotency_key, request_fingerprint,
                      response_text, project_id, task_id, event_ids, created_at, completed_at
            """
        ),
        {
            "user_id": user_id,
            "operation": operation,
            "idempotency_key": idempotency_key,
            "request_fingerprint": request_fingerprint,
            "event_ids": json.dumps([]),
        },
    )
    mapping = result.mappings().one_or_none()
    return _row(dict(mapping)) if mapping is not None else None


async def get_receipt(
    session: AsyncSession,
    *,
    user_id: str,
    operation: str,
    idempotency_key: str,
) -> SessionCommandReceiptRow | None:
    result = await session.execute(
        text(
            """
            SELECT id, user_id, operation, idempotency_key, request_fingerprint,
                   response_text, project_id, task_id, event_ids, created_at, completed_at
            FROM cli_session_command_receipts
            WHERE user_id = :user_id
              AND operation = :operation
              AND idempotency_key = :idempotency_key
            """
        ),
        {
            "user_id": user_id,
            "operation": operation,
            "idempotency_key": idempotency_key,
        },
    )
    mapping = result.mappings().one_or_none()
    return _row(dict(mapping)) if mapping is not None else None


async def finalize_receipt(
    session: AsyncSession,
    *,
    receipt_id: int,
    response_text: str,
    project_id: int | None,
    task_id: int | None,
    event_ids: tuple[int, ...],
) -> None:
    """Persist a successful response before its savepoint is released."""
    dialect = session.bind.dialect.name if session.bind else ""
    event_ids_expr = "CAST(:event_ids AS JSONB)" if dialect == "postgresql" else ":event_ids"
    result = await session.execute(
        text(
            f"""
            UPDATE cli_session_command_receipts
            SET response_text = :response_text,
                project_id = :project_id,
                task_id = :task_id,
                event_ids = {event_ids_expr},
                completed_at = CURRENT_TIMESTAMP
            WHERE id = :receipt_id
              AND response_text IS NULL
            """
        ),
        {
            "receipt_id": receipt_id,
            "response_text": response_text,
            "project_id": project_id,
            "task_id": task_id,
            "event_ids": json.dumps(list(event_ids)),
        },
    )
    if result.rowcount != 1:
        raise RuntimeError("idempotency receipt finalization failed")
