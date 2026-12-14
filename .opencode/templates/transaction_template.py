"""
TRANSACTION TEMPLATE — Unit of Work / Multi-Step Atomic Operations
====================================================================
Pattern: Transactions are separated from repositories.
- Used for multi-step operations that MUST succeed or fail atomically
- May call multiple repositories internally
- Never used for single-repository simple CRUD (repository flush handles that)

Rule: ❌ Don't open transactions inside a repository
      ✅ Transaction layer coordinates multiple repository calls atomically

When to use:
  - Creating a resource AND updating a related aggregate (e.g. create order + deduct credits)
  - Any operation that touches more than one aggregate root
  - Any operation where partial failure must trigger full rollback
"""

from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.exceptions.base import ConflictException

from .repository_template import IXxxRepository, XxxRepository

# from .other_repository_template import IOtherRepository, OtherRepository
from .entity_template import XxxEntity
from .models.request_template import XxxCreateRequest
from .models.shared_model_template import IdModel


# ---------------------------------------------------------------------------
# Transaction service interface
# ---------------------------------------------------------------------------
class IXxxTransactionService(ABC):
    """
    Interface for transaction-level operations on Xxx aggregate.
    Keeps the contract visible — implementation can be swapped/mocked.
    """

    @abstractmethod
    async def create_with_related_async(
        self,
        model: XxxCreateRequest,
        # related_id: int,
    ) -> IdModel:
        """
        Creates Xxx AND updates related aggregate atomically.
        If either step fails, the entire operation rolls back.
        """
        ...


# ---------------------------------------------------------------------------
# Concrete implementation
# ---------------------------------------------------------------------------
class XxxTransactionService(IXxxTransactionService):
    """
    Coordinates multi-repository operations under a single DB transaction.
    Session is injected — same session shared across all repositories.
    """

    def __init__(
        self,
        session: AsyncSession,
        xxx_repository: IXxxRepository,
        # other_repository: IOtherRepository,
    ) -> None:
        self._session = session
        self._xxx_repository = xxx_repository
        # self._other_repository = other_repository

    async def create_with_related_async(
        self,
        model: XxxCreateRequest,
    ) -> IdModel:
        # All operations share the same session — either all commit or all rollback
        async with self._transaction():
            # Step 1: create the primary entity
            existing = await self._xxx_repository.find_by_name_async(model.name)
            if existing is not None:
                raise ConflictException(f"Xxx '{model.name}' already exists")

            entity = XxxEntity(name=model.name)
            await self._xxx_repository.add_async(entity)

            # Step 2: update related aggregate (same transaction)
            # related = await self._other_repository.find_async(related_id)
            # if related is None:
            #     raise NotFoundException("Related entity not found")
            # related.xxx_count += 1
            # await self._other_repository.update_async(related)

            # If we reach here without exception → transaction commits on context exit
            return IdModel(id=entity.id)

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[None, None]:
        """
        Internal context manager for explicit transaction control.
        On success: commits. On exception: rolls back.
        """
        async with self._session.begin():
            yield
        # SQLAlchemy: session.begin() auto-commits on __aexit__ if no exception
        # and rolls back if an exception is raised


# ---------------------------------------------------------------------------
# Factory / session manager — used in DI wiring
# Equivalent of UnitOfWork being constructed and disposed per request
# ---------------------------------------------------------------------------
@asynccontextmanager
async def create_transaction_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    """
    Provides a session for transaction-scoped operations.
    Use this in DI to inject a shared session into all repositories
    participating in the same transaction.

    Usage in FastAPI DI:
        async def get_xxx_transaction(
            session: AsyncSession = Depends(get_db_session),
        ) -> IXxxTransactionService:
            repo = XxxRepository(session)
            return XxxTransactionService(session, repo)
    """
    async with session_factory() as session:
        yield session
