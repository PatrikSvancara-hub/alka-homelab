"""Append-only event primitives for the FastAPI session registry."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_STATE_PAYLOAD_KEYS: dict[str, frozenset[str]] = {
    "project.created": frozenset({"status"}),
    "task.created": frozenset({"status", "seq"}),
    "task.completed": frozenset({"from_status", "to_status", "result_note_present"}),
    "task.cancelled": frozenset({"from_status", "to_status", "result_note_present"}),
    "project.closed": frozenset({"from_status", "to_status", "reason", "open_task_count"}),
    "project.auto_closed": frozenset({"from_status", "to_status", "reason", "trigger_event_type"}),
}
_RESERVED_EVENT_TYPES = frozenset({"decision", "evidence", "test_result", "review", "handoff"})
EVENT_TYPES = frozenset(_STATE_PAYLOAD_KEYS) | _RESERVED_EVENT_TYPES
GENERIC_EVENT_TYPES = _RESERVED_EVENT_TYPES
_GENERIC_PAYLOAD_KEYS = {
    "decision": frozenset({"summary"}),
    "evidence": frozenset({"summary"}),
    "review": frozenset({"summary"}),
    "handoff": frozenset({"summary"}),
    "test_result": frozenset({"command", "outcome", "environment", "summary"}),
}
_PAYLOAD_CAPS = {"summary": 2000, "command": 1000, "environment": 200}
_TEST_OUTCOMES = frozenset({"passed", "failed", "skipped", "error"})


@dataclass(frozen=True)
class SessionRegistryEventRow:
    id: int
    event_type: str
    payload: dict[str, object]
    project_id: int | None
    task_id: int | None
    occurred_at: object


def validate_state_event(event_type: str, payload: Mapping[str, object]) -> None:
    """Reject non-state or non-canonical lifecycle payloads before writing."""
    expected = _STATE_PAYLOAD_KEYS.get(event_type)
    if expected is None or set(payload) != expected:
        raise ValueError(f"invalid payload for event type {event_type!r}")


def validate_generic_event(event_type: str, payload: Mapping[str, object]) -> None:
    expected = _GENERIC_PAYLOAD_KEYS.get(event_type)
    if expected is None or set(payload) != expected:
        raise ValueError(f"invalid payload for event type {event_type!r}")
    for key, value in payload.items():
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > _PAYLOAD_CAPS.get(key, 2000)
        ):
            raise ValueError(f"invalid {key!r} for event type {event_type!r}")
    if event_type == "test_result" and payload["outcome"] not in _TEST_OUTCOMES:
        raise ValueError("test_result outcome must be passed, failed, skipped, or error")


async def append_state_event(
    session: AsyncSession,
    *,
    user_id: str,
    aggregate_type: str,
    aggregate_id: int,
    aggregate_version: int,
    project_id: int | None,
    task_id: int | None,
    event_type: str,
    payload: Mapping[str, object],
) -> int:
    """Append one validated lifecycle event in the caller's transaction."""
    if aggregate_type not in {"project", "task"} or not user_id or aggregate_id <= 0:
        raise ValueError("invalid event aggregate")
    if aggregate_version <= 0:
        raise ValueError("event aggregate_version must be positive")
    validate_state_event(event_type, payload)

    dialect = session.bind.dialect.name if session.bind else ""
    payload_expr = "CAST(:payload AS JSONB)" if dialect == "postgresql" else ":payload"
    result = await session.execute(
        text(
            f"""
            INSERT INTO cli_session_registry_events
                 (user_id, aggregate_type, aggregate_id, aggregate_version,
                 project_id, task_id, event_type, payload_schema_version, payload,
                 actor_type, source)
            VALUES
                (:user_id, :aggregate_type, :aggregate_id, :aggregate_version,
                :project_id, :task_id, :event_type, 1, {payload_expr}, 'user', 'mcp')
            RETURNING id
            """
        ),
        {
            "user_id": user_id,
            "aggregate_type": aggregate_type,
            "aggregate_id": aggregate_id,
            "aggregate_version": aggregate_version,
            "project_id": project_id,
            "task_id": task_id,
            "event_type": event_type,
            "payload": json.dumps(dict(payload)),
        },
    )
    await session.flush()
    event_id = result.scalar_one()
    return int(event_id)


async def append_generic_event(
    session: AsyncSession,
    *,
    user_id: str,
    aggregate_type: str,
    aggregate_id: int,
    project_id: int | None,
    task_id: int | None,
    event_type: str,
    payload: Mapping[str, object],
    artifact_uri: str | None,
    artifact_sha256: str | None,
) -> int:
    """Append one non-state event without changing aggregate row versions."""
    if aggregate_type not in {"project", "task"} or not user_id or aggregate_id <= 0:
        raise ValueError("invalid event aggregate")
    validate_generic_event(event_type, payload)
    if artifact_uri is not None and (not artifact_uri or len(artifact_uri) > 2048):
        raise ValueError("invalid artifact_uri")
    if artifact_sha256 is not None:
        if (
            artifact_uri is None
            or len(artifact_sha256) != 64
            or any(char not in "0123456789abcdef" for char in artifact_sha256)
        ):
            raise ValueError("invalid artifact_sha256")

    dialect = session.bind.dialect.name if session.bind else ""
    payload_expr = "CAST(:payload AS JSONB)" if dialect == "postgresql" else ":payload"
    result = await session.execute(
        text(
            f"""
            INSERT INTO cli_session_registry_events
                 (user_id, aggregate_type, aggregate_id, aggregate_version,
                  project_id, task_id, event_type, payload_schema_version, payload,
                  actor_type, source, artifact_uri, artifact_sha256)
            VALUES (:user_id, :aggregate_type, :aggregate_id, NULL,
                    :project_id, :task_id, :event_type, 1, {payload_expr},
                    'user', 'mcp', :artifact_uri, :artifact_sha256)
            RETURNING id
            """
        ),
        {
            "user_id": user_id,
            "aggregate_type": aggregate_type,
            "aggregate_id": aggregate_id,
            "project_id": project_id,
            "task_id": task_id,
            "event_type": event_type,
            "payload": json.dumps(dict(payload)),
            "artifact_uri": artifact_uri,
            "artifact_sha256": artifact_sha256,
        },
    )
    await session.flush()
    return int(result.scalar_one())


async def list_related_events(
    session: AsyncSession,
    *,
    user_id: str,
    project_id: int | None,
    task_id: int | None,
    event_type: str | None,
    limit: int,
) -> list[SessionRegistryEventRow]:
    if (project_id is None) == (task_id is None):
        raise ValueError("provide exactly one project_id or task_id")
    if event_type is not None and event_type not in GENERIC_EVENT_TYPES:
        raise ValueError("invalid generic event type")
    target = "project_id = :target_id" if project_id is not None else "task_id = :target_id"
    type_clause = "AND event_type = :event_type" if event_type else ""
    result = await session.execute(
        text(
            "SELECT id, event_type, payload, project_id, task_id, occurred_at "
            "FROM cli_session_registry_events "
            f"WHERE user_id = :user_id AND {target} {type_clause} "
            "ORDER BY occurred_at DESC, id DESC LIMIT :limit"
        ),
        {
            "user_id": user_id,
            "target_id": project_id or task_id,
            "event_type": event_type,
            "limit": limit,
        },
    )
    rows = []
    for row in result.mappings():
        payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
        rows.append(
            SessionRegistryEventRow(
                id=row["id"],
                event_type=row["event_type"],
                payload=payload,
                project_id=row["project_id"],
                task_id=row["task_id"],
                occurred_at=row["occurred_at"],
            )
        )
    return rows
