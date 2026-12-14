# =============================================================================
# mlx/mlx_gateway/interfaces/i_inference_slot_service.py
#
# Contract for bounded, cancellable access to the single inference slot.
# =============================================================================

import asyncio
from abc import ABC, abstractmethod
from typing import Protocol


class IInferenceLease(Protocol):
    async def close(self) -> None: ...


class IInferenceAdmission(Protocol):
    """Bounded right to read one request body and then contend for the slot."""

    async def acquire(self, disconnected: asyncio.Event) -> IInferenceLease: ...

    async def close(self) -> None: ...


class IInferenceSlotService(ABC):
    """Serialize inference while bounding and observing queued requests."""

    @property
    @abstractmethod
    def waiting(self) -> int: ...

    @property
    @abstractmethod
    def active(self) -> bool: ...

    @abstractmethod
    def reserve(self) -> IInferenceAdmission: ...

    @abstractmethod
    async def acquire(self, disconnected: asyncio.Event) -> IInferenceLease: ...
