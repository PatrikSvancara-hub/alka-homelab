# =============================================================================
# mlx/mlx_gateway/interfaces/i_backend_process_service.py
#
# Contract for lifecycle ownership of the native mlx-serve child process.
# =============================================================================

from abc import ABC, abstractmethod

from ..models import BackendState


class IBackendProcessService(ABC):
    """Own and supervise one native backend process."""

    @property
    @abstractmethod
    def generation(self) -> int: ...

    @property
    @abstractmethod
    def state(self) -> BackendState: ...

    @abstractmethod
    async def ensure_ready(self) -> None: ...

    @abstractmethod
    def observe_state(self) -> BackendState: ...

    @abstractmethod
    async def probe_owned_ready(self) -> bool: ...

    @abstractmethod
    def invalidate(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...
