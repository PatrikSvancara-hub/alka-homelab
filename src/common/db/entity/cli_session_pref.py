from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Integer, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from src.common.db.entity.base import Base


class CliSessionPref(Base):
    """One preference row per (session, user, key).

    Reasoning effort moved to OpenCode model variants. This dormant entity
    is kept for future session-level preferences (user_id is an
    audit column — surfaces stamp different identities).
    """

    __tablename__ = "cli_session_prefs"
    __table_args__ = (
        UniqueConstraint(
            "session_id",
            "user_id",
            "pref_key",
            name="uq_cli_session_prefs_scope_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    pref_key: Mapped[str] = mapped_column(Text, nullable=False)
    pref_value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
