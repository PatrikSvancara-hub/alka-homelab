# =============================================================================
# mlx/mlx_gateway/models.py
#
# Typed gateway metadata, transport results and internal runtime state.
# =============================================================================

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from src.utils.serialization.serializer_provider import AppBaseModel


class BackendState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    UNHEALTHY = "unhealthy"


class ResidencyState(StrEnum):
    UNLOADED = "unloaded"
    LOADED = "loaded"
    UNKNOWN = "unknown"


class HealthResponse(AppBaseModel):
    status: str
    loaded_model: str | None = None
    backend_generation: int = 0
    backend_state: BackendState
    waiting_requests: int = 0
    active_request: bool = False


class ModelResponse(AppBaseModel):
    id: str
    object: str = "model"
    created: int = 0
    owned_by: str = "alka-homelab"
    context_length: int


class ModelsResponse(AppBaseModel):
    object: str = "list"
    data: list[ModelResponse]


class ErrorModel(AppBaseModel):
    message: str
    type: str = "gateway_error"
    code: str


class ErrorResponse(AppBaseModel):
    error: ErrorModel


@dataclass(frozen=True)
class InferenceRequest:
    """Validated OpenAI request passed from the HTTP adapter to the service.

    ``payload`` is the parsed JSON object retained verbatim: only the top-level
    ``model`` (the public alias) is later rewritten to the backend id for the
    upstream call. Unknown members and nested values are preserved untouched.
    """

    path: str
    payload: dict[str, object]
    headers: Mapping[str, str]

    @property
    def alias(self) -> str:
        value = self.payload.get("model")

        if not isinstance(value, str):
            return ""

        return value

    @property
    def streams(self) -> bool:
        return self.payload.get("stream") is True


@dataclass
class InferenceResult:
    """Transparent upstream response with deterministic asynchronous cleanup."""

    status_code: int
    headers: dict[str, str]
    body: bytes | None
    chunks: AsyncIterator[bytes] | None
    close_callback: Callable[[], Awaitable[None]]
    _closed: bool = False

    async def close(self) -> None:
        """Close the upstream response and release the inference slot once."""

        if self._closed:
            return

        self._closed = True
        await self.close_callback()
