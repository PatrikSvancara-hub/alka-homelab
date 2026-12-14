"""
REPOSITORY TEMPLATE — Data Access Layer
=========================================
Pattern: One repository per aggregate root / entity.
- All DB access goes through here — never in service or controller
- Returns domain/response models to the service layer, NEVER raw Entity objects
- Prefer ORM (SQLAlchemy) for standard CRUD
- Use raw SQL only for performance-critical reads or complex DB functions — document why
- Mirrors: IClientRepository.cs + ClientRepository.cs + EFRepository<T>.cs

Rule: ❌ Repository.find() must NOT return XxxEntity to the service
      ✅ Repository maps Entity → typed model internally, or returns Entity
         only if the service is responsible for mapping (document which convention you use)

NOTE on mapping strategy:
  Option A (used in .NET via AutoMapper): Repository returns Entity, Service maps it.
  Option B: Repository returns mapped model directly.
  → This template uses Option A (service maps) to keep repository simple.
"""

from abc import ABC, abstractmethod
from typing import Optional
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from .entity_template import XxxEntity
from .models.request_template import XxxCollectionFilterRequest


# ---------------------------------------------------------------------------
# Interface — always define an ABC before the implementation
# ---------------------------------------------------------------------------
class IXxxRepository(ABC):

    @abstractmethod
    async def get_collection_async(
        self,
        filter: XxxCollectionFilterRequest,
    ) -> tuple[list[XxxEntity], int]:
        """Returns (items_on_page, total_count)."""
        ...

    @abstractmethod
    async def find_async(self, xxx_id: int) -> Optional[XxxEntity]:
        """Returns entity or None if not found."""
        ...

    @abstractmethod
    async def find_by_name_async(self, name: str) -> Optional[XxxEntity]: ...

    @abstractmethod
    async def add_async(self, entity: XxxEntity) -> None: ...

    @abstractmethod
    async def update_async(self, entity: XxxEntity) -> None: ...

    @abstractmethod
    async def delete_async(self, entity: XxxEntity) -> None:
        """Soft delete — sets deleted_at timestamp. Use hard delete only if required."""
        ...


# ---------------------------------------------------------------------------
# Concrete implementation
# ---------------------------------------------------------------------------
class XxxRepository(IXxxRepository):

    def __init__(self, session: AsyncSession) -> None:
        # Session injected — equivalent of IApplicationDbContext injection in .NET
        # Session lifetime is managed by the UnitOfWork / DI scope
        self._session = session

    async def get_collection_async(
        self,
        filter: XxxCollectionFilterRequest,
    ) -> tuple[list[XxxEntity], int]:
        # --- Base query (always filter soft-deleted) ---
        base_q = select(XxxEntity).where(
            XxxEntity.deleted_at.is_(None)
        )  # soft delete filter

        # --- Optional search filter ---
        if filter.search_value:
            base_q = base_q.where(XxxEntity.name.ilike(f"%{filter.search_value}%"))

        # --- Count total before pagination ---
        count_q = select(func.count()).select_from(base_q.subquery())
        total: int = (await self._session.execute(count_q)).scalar_one()

        # --- Sorting ---
        # ORM preferred for standard sorts — raw SQL only if needed for performance
        if filter.sort_key == "name":
            order = XxxEntity.name.desc() if filter.sort_desc else XxxEntity.name.asc()
            base_q = base_q.order_by(order)
        else:
            base_q = base_q.order_by(XxxEntity.id.asc())

        # --- Pagination ---
        offset = (filter.page - 1) * filter.page_size
        base_q = base_q.offset(offset).limit(filter.page_size)

        result = await self._session.execute(base_q)
        items = list(result.scalars().all())

        return items, total

    async def find_async(self, xxx_id: int) -> Optional[XxxEntity]:
        # ORM lookup by PK — straightforward
        result = await self._session.execute(
            select(XxxEntity)
            .where(XxxEntity.id == xxx_id)
            .where(XxxEntity.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def find_by_name_async(self, name: str) -> Optional[XxxEntity]:
        result = await self._session.execute(
            select(XxxEntity)
            .where(XxxEntity.name == name)
            .where(XxxEntity.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def add_async(self, entity: XxxEntity) -> None:
        self._session.add(entity)
        await self._session.flush()  # flush to get DB-generated id without full commit
        await self._session.refresh(entity)

    async def update_async(self, entity: XxxEntity) -> None:
        # Entity is already tracked by the session — flush applies changes
        await self._session.flush()

    async def delete_async(self, entity: XxxEntity) -> None:
        # Soft delete — preferred pattern (mirrors DeletedAt in .NET)
        from datetime import datetime, timezone

        entity.deleted_at = datetime.now(timezone.utc)
        await self._session.flush()

        # Hard delete (use ONLY when explicitly required and document why):
        # await self._session.delete(entity)
        # await self._session.flush()

    # -----------------------------------------------------------------------
    # Example: Raw SQL / DB function — use only for performance-critical reads
    # Document why ORM is insufficient here
    # Equivalent of ClientRepository.GetCollectionAsync using FromSqlRaw
    # -----------------------------------------------------------------------
    # async def get_complex_report_async(self, solution_id: int) -> list[dict]:
    #     """
    #     Uses raw SQL stored procedure because this aggregation spans 5 tables
    #     with 100k+ rows and ORM LINQ generates N+1 queries.
    #     Performance requirement: < 200ms at p99.
    #     """
    #     sql = text("SELECT * FROM get_xxx_report(:solution_id_in)")
    #     result = await self._session.execute(sql, {"solution_id_in": solution_id})
    #     return [dict(row) for row in result.mappings()]
