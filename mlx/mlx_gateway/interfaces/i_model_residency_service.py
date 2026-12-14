# =============================================================================
# mlx/mlx_gateway/interfaces/i_model_residency_service.py
#
# Contract for deterministic one-model residency in the native backend.
# =============================================================================

from abc import ABC, abstractmethod

from ..config import Model


class IModelResidencyService(ABC):
    """Load exactly the requested registered model and track confirmed state."""

    @property
    @abstractmethod
    def loaded_alias(self) -> str | None: ...

    @abstractmethod
    async def ensure_model(self, alias: str) -> Model: ...

    @abstractmethod
    async def unload_current(self) -> None: ...

    @abstractmethod
    def invalidate(self) -> None: ...
