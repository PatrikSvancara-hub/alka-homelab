# =============================================================================
# mlx/mlx_gateway/interfaces/i_gateway_service.py
#
# Public service contract consumed by the FastAPI adapter.
# =============================================================================

import asyncio
from abc import ABC, abstractmethod

from ..models import (
    HealthResponse,
    InferenceRequest,
    InferenceResult,
    ModelResponse,
    ModelsResponse,
)
from .i_inference_slot_service import IInferenceAdmission


class IGatewayService(ABC):
    """Serve gateway metadata and coordinate one transparent inference."""

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    def health(self) -> HealthResponse: ...

    @abstractmethod
    async def ready(self) -> HealthResponse: ...

    @abstractmethod
    def listing(self) -> ModelsResponse: ...

    @abstractmethod
    def get_model(self, alias: str) -> ModelResponse: ...

    @abstractmethod
    def reserve_inference(self) -> IInferenceAdmission: ...

    @abstractmethod
    async def infer(
        self,
        request: InferenceRequest,
        disconnected: asyncio.Event,
        admission: IInferenceAdmission,
    ) -> InferenceResult: ...
