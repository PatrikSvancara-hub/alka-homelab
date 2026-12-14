# =============================================================================
# mlx/mlx_gateway/interfaces/i_inference_proxy_service.py
#
# Contract for one transparent and non-retried backend inference call.
# =============================================================================

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

from ..config import Model
from ..models import InferenceRequest, InferenceResult
from .i_inference_slot_service import IInferenceLease


class IInferenceProxyService(ABC):
    """Forward one inference while preserving body and SSE compatibility."""

    @abstractmethod
    async def infer(
        self,
        request: InferenceRequest,
        target: Model,
        lease: IInferenceLease,
        disconnected: asyncio.Event,
        *,
        request_id: str,
        started: float,
        queue_wait_s: float,
        deadline: float,
        on_transport_uncertain: Callable[[], None],
        on_inference_complete: Callable[[], Awaitable[None]],
    ) -> InferenceResult: ...
