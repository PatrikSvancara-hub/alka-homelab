"""Immutable prerequisite edges for project-scoped CLI tasks."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from src.common.db.entity.base import Base


class CliSessionTaskDependency(Base):
    """One directed edge from a task to a prerequisite in the same project."""

    __tablename__ = "cli_session_task_dependencies"
    __table_args__ = (CheckConstraint("task_id <> depends_on_task_id"),)

    task_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cli_session_tasks.id", ondelete="CASCADE"), primary_key=True
    )
    depends_on_task_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cli_session_tasks.id", ondelete="CASCADE"), primary_key=True
    )
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cli_session_projects.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
