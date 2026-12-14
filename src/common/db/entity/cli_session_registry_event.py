"""Immutable lifecycle events for the FastAPI-owned session registry."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, Integer, SmallInteger, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.common.db.entity.base import Base


class CliSessionRegistryEvent(Base):
    """One append-only state transition event; no application update path exists."""

    __tablename__ = "cli_session_registry_events"
    __table_args__ = (
        CheckConstraint(
            "(event_type IN ('project.created', 'task.created', 'task.completed', "
            "'task.cancelled', 'project.closed', 'project.auto_closed') "
            "AND aggregate_version IS NOT NULL) OR "
            "(event_type IN ('decision', 'evidence', 'test_result', 'review', 'handoff') "
            "AND aggregate_version IS NULL)",
            name="ck_cli_registry_events_version_vs_type",
        ),
        CheckConstraint(
            "artifact_uri IS NULL OR length(artifact_uri) BETWEEN 1 AND 2048",
            name="ck_cli_registry_events_artifact_uri_length",
        ),
        CheckConstraint(
            "artifact_sha256 IS NULL OR length(artifact_sha256) = 64",
            name="ck_cli_registry_events_artifact_sha256_length",
        ),
        CheckConstraint(
            "artifact_sha256 IS NULL OR artifact_uri IS NOT NULL",
            name="ck_cli_registry_events_artifact_pair",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    aggregate_type: Mapped[str] = mapped_column(Text, nullable=False)
    aggregate_id: Mapped[int] = mapped_column(Integer, nullable=False)
    aggregate_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    payload_schema_version: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=False
    )
    actor_type: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    artifact_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
