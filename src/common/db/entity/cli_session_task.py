from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from src.common.db.entity.base import Base
from src.common.enums import CliSessionStatus


class CliSessionTask(Base):
    """A single actionable step inside a CLI session.

    Lives at one of two levels:

      * Attached to a :class:`CliSessionProject` for multi-step goals
        (``project_id`` set, ``seq`` orders within the project).
      * Standalone for single-step goals (``project_id`` is ``NULL``,
        ``seq`` is ``0``).

    Lifecycle: ``open`` -> ``done`` (success) or ``cancelled`` (user
    skipped or invalidated by a goal change). The row is never deleted
    on completion — the closed history stays addressable for
    ``list_project_tasks`` queries and audit trails.
    """

    __tablename__ = "cli_session_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="", index=True
    )
    project_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("cli_session_projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=CliSessionStatus.OPEN.value,
        server_default=CliSessionStatus.OPEN.value,
    )
    result_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
