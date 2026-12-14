"""Transaction contract for MCP project/task lifecycle mutations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from src.db.repositories.session_project_repository import SessionProjectRow
from src.db.repositories.session_task_repository import SessionTaskRow


@dataclass(frozen=True)
class TaskLifecycleResult:
    """One mutation result, including expected application-level failures."""

    task: SessionTaskRow | None = None
    project: SessionProjectRow | None = None
    error: str | None = None
    auto_closed: bool = False
    event_ids: tuple[int, ...] = ()


class ITaskLifecycleService(ABC):
    """Coordinates project/task mutations that span multiple aggregates."""

    @abstractmethod
    async def create_project(
        self,
        session: AsyncSession,
        *,
        session_id: str,
        user_id: str,
        title: str,
        description: str | None,
        template_ref: str | None,
    ) -> TaskLifecycleResult:
        """Create a project and its initial state event atomically."""
        ...

    @abstractmethod
    async def create_task(
        self,
        session: AsyncSession,
        *,
        session_id: str,
        user_id: str,
        title: str,
        project_id: int | None,
        seq: int,
        description: str | None,
    ) -> TaskLifecycleResult:
        """Create a task without allowing a terminal parent to gain work."""
        ...

    @abstractmethod
    async def mark_task_done(
        self,
        session: AsyncSession,
        *,
        task_id: int,
        user_id: str,
        result_note: str | None,
    ) -> TaskLifecycleResult:
        """Complete one task and atomically auto-close its open parent."""
        ...

    @abstractmethod
    async def add_task_dependency(
        self,
        session: AsyncSession,
        *,
        task_id: int,
        depends_on_task_id: int,
        user_id: str,
    ) -> TaskLifecycleResult:
        """Add one immutable same-project predecessor edge."""
        ...

    @abstractmethod
    async def close_project(
        self,
        session: AsyncSession,
        *,
        project_id: int,
        user_id: str,
    ) -> TaskLifecycleResult:
        """Manually close an open project without changing its child rows."""
        ...

    @abstractmethod
    async def record_work_event(
        self,
        session: AsyncSession,
        *,
        user_id: str,
        project_id: int | None,
        task_id: int | None,
        event_type: str,
        payload: dict[str, object],
        artifact_uri: str | None,
        artifact_sha256: str | None,
    ) -> TaskLifecycleResult:
        """Append a generic event without mutating project or task state."""
        ...
