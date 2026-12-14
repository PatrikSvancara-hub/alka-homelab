"""
ENTITY TEMPLATE — SQLAlchemy ORM Model (DB Table)
==================================================
Pattern: Entity represents the database table structure ONLY.
- Suffix: *Entity (e.g. XxxEntity, ClientEntity)
- No business logic
- No request/response fields mixed in
- Mapped to/from domain models exclusively in the repository layer

Rule: ❌ Never pass XxxEntity directly to service or controller layer
      ✅ Repository maps Entity → Response/Domain model before returning
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import String, Integer, DateTime, Boolean, ForeignKey, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


# ---------------------------------------------------------------------------
# Declarative base — define once per project, import everywhere
# Replace with your project's actual Base import
# ---------------------------------------------------------------------------
class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Base entity — common fields for all tables
# Equivalent of Entity<long> base class from .NET
# ---------------------------------------------------------------------------
class EntityBase(Base):
    """
    Abstract base for all entities.
    Provides id, created_at, updated_at, deleted_at (soft delete).
    """

    __abstract__ = True  # SQLAlchemy: do not create a table for this class

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # Audit timestamps — set automatically via server_default / onupdate
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        onupdate=func.now(),
        nullable=True,
    )

    # Soft delete — equivalent of DeletedAt pattern in .NET entities
    # Repositories filter WHERE deleted_at IS NULL by default
    deleted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None


# ---------------------------------------------------------------------------
# Concrete entity — replace Xxx with your domain name
# ---------------------------------------------------------------------------
class XxxEntity(EntityBase):
    """
    DB entity for the 'xxx' table.
    Maps 1:1 to a database table row.
    No business logic — only structure and relationships.
    """

    __tablename__ = "xxx"

    # --- Columns ---
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # status: Mapped[str] = mapped_column(String(50), nullable=False, default="active")

    # --- Foreign keys ---
    # parent_id: Mapped[Optional[int]] = mapped_column(
    #     Integer, ForeignKey("parent.id"), nullable=True
    # )

    # --- Relationships (navigation properties) ---
    # parent: Mapped[Optional["ParentEntity"]] = relationship(back_populates="xxx_items")
    # children: Mapped[list["ChildEntity"]] = relationship(back_populates="xxx")

    def __repr__(self) -> str:
        return f"<XxxEntity id={self.id} name={self.name!r}>"
