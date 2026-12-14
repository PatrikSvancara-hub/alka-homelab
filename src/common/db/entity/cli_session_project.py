from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from src.common.db.entity.base import Base
from src.common.enums import CliSessionStatus


class CliSessionProject(Base):
    """Container for multi-step CLI session goals.

    Created on demand via the ``create_project`` MCP tool (or implicitly
    by ``create_tasks_batch``). A project is the parent of one or more
    :class:`CliSessionTask` rows; it transitions ``open`` -> ``done`` when
    every task underneath it is in a terminal state. The row is never
    deleted on completion so the history stays auditable.
    """

    __tablename__ = "cli_session_projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="", index=True
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=CliSessionStatus.OPEN.value,
        server_default=CliSessionStatus.OPEN.value,
    )
    template_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
