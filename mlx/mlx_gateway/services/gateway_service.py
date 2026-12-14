# =============================================================================
# mlx/mlx_gateway/services/gateway_service.py
#
# Request coordination for the native one-slot MLX gateway.
# =============================================================================

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid

import httpx

from ..config import Config
from ..exceptions import GatewayError
from ..interfaces.i_backend_process_service import IBackendProcessService
from ..interfaces.i_gateway_service import IGatewayService
from ..interfaces.i_inference_proxy_service import IInferenceProxyService
from ..interfaces.i_inference_slot_service import (
    IInferenceAdmission,
    IInferenceSlotService,
)
from ..interfaces.i_model_residency_service import IModelResidencyService
from ..models import (
    BackendState,
    HealthResponse,
    InferenceRequest,
    InferenceResult,
    ModelResponse,
    ModelsResponse,
)
from ..utils.async_control import wait_for_operation
from ..utils.http_protocol import INFERENCE_PATHS

log = logging.getLogger("mlx.gateway")


class GatewayService(IGatewayService):
    """
    Coordinate admission, model residency and one transparent upstream call.

    Not responsible for process internals, queue implementation, FastAPI route
    mapping or mutation of streamed OpenAI protocol bytes.
    """

    def __init__(
        self,
        config: Config,
        client: httpx.AsyncClient,
        backend: IBackendProcessService,
        residency: IModelResidencyService,
        slots: IInferenceSlotService,
        proxy: IInferenceProxyService,
        *,
        owns_client: bool,
    ) -> None:
        self._config = config
        self._client = client
        self._backend = backend
        self._residency = residency
        self._slots = slots
        self._proxy = proxy
        self._owns_client = owns_client
        self._idle_evict_task: asyncio.Task[None] | None = None
        self._activity_generation = 0

    async def close(self) -> None:
        """Stop owned runtime resources in dependency order."""

        await self._cancel_idle_evict()
        backend_failed = False

        try:
            await self._backend.close()
        except BaseException:
            backend_failed = True
            raise
        finally:
            if self._owns_client:
                try:
                    await self._client.aclose()
                except Exception:
                    if not backend_failed:
                        raise
                    log.exception(
                        "owned_client_close_failed_after_backend_error",
                    )

    def health(self) -> HealthResponse:
        backend_state = self._backend.observe_state()

        if backend_state is not BackendState.READY and self._residency.loaded_alias is not None:
            self._residency.invalidate()

        return HealthResponse(
            status="ok",
            loaded_model=self._residency.loaded_alias,
            backend_generation=self._backend.generation,
            backend_state=backend_state,
            waiting_requests=self._slots.waiting,
            active_request=self._slots.active,
        )

    async def ready(self) -> HealthResponse:
        """Report readiness only for a live backend owned by this gateway."""

        if not await self._backend.probe_owned_ready():
            raise GatewayError(
                503,
                "BACKEND_UNAVAILABLE",
                "Backend is not ready",
            )

        return HealthResponse(
            status="ready",
            loaded_model=self._residency.loaded_alias,
            backend_generation=self._backend.generation,
            backend_state=self._backend.state,
            waiting_requests=self._slots.waiting,
            active_request=self._slots.active,
        )

    def listing(self) -> ModelsResponse:
        return ModelsResponse(
            data=[
                ModelResponse(id=model.alias, context_length=model.context)
                for model in self._config.models.values()
            ]
        )

    def get_model(self, alias: str) -> ModelResponse:
        if alias not in self._config.models:
            raise GatewayError(404, "MODEL_UNKNOWN", "Unknown model alias")

        model = self._config.models[alias]
        return ModelResponse(id=model.alias, context_length=model.context)

    def reserve_inference(self) -> IInferenceAdmission:
        """Bound one body read plus queue contention before any parsing."""

        return self._slots.reserve()

    async def infer(
        self,
        request: InferenceRequest,
        disconnected: asyncio.Event,
        admission: IInferenceAdmission,
    ) -> InferenceResult:
        """Execute one non-retried inference and transfer cleanup ownership."""

        try:
            self._validate_request(request)
            request_id = uuid.uuid4().hex[:12]
            started = time.monotonic()
            lease = await admission.acquire(disconnected)
        except BaseException:
            await admission.close()
            raise

        await self._cancel_idle_evict()
        self._activity_generation += 1
        queue_wait_s = time.monotonic() - started
        proxy_started = False

        try:
            target = await wait_for_operation(
                self._residency.ensure_model(request.alias),
                disconnected,
                timeout_s=self._config.load_timeout_s,
            )

            if disconnected.is_set():
                raise GatewayError(
                    499,
                    "CLIENT_DISCONNECTED",
                    "Client disconnected",
                )

            proxy_started = True
            deadline = time.monotonic() + self._config.request_timeout_s

            return await self._proxy.infer(
                request,
                target,
                lease,
                disconnected,
                request_id=request_id,
                started=started,
                queue_wait_s=queue_wait_s,
                deadline=deadline,
                on_transport_uncertain=self._residency.invalidate,
                on_inference_complete=self._on_inference_complete,
            )
        except GatewayError as exc:
            # Only a genuine backend stall recycles the backend. A client
            # disconnect (during load or the header wait) must never evict the
            # resident model: it stays loaded for the next request.
            if exc.code == "BACKEND_TIMEOUT":
                self._residency.invalidate()

            log.info(
                "inference_failed request_id=%s alias=%s code=%s elapsed_s=%.2f",
                request_id,
                request.alias,
                exc.code,
                time.monotonic() - started,
            )
            raise
        except asyncio.CancelledError:
            self._residency.invalidate()
            log.info(
                "inference_cancelled request_id=%s alias=%s elapsed_s=%.2f",
                request_id,
                request.alias,
                time.monotonic() - started,
            )
            raise
        except httpx.TimeoutException as exc:
            self._residency.invalidate()
            raise GatewayError(
                504,
                "BACKEND_TIMEOUT",
                "Backend did not respond in time",
            ) from exc
        except httpx.HTTPError as exc:
            self._residency.invalidate()
            raise GatewayError(
                502,
                "BACKEND_CONNECTION",
                "Backend connection failed",
            ) from exc
        finally:
            if not proxy_started:
                await lease.close()

    def _validate_request(self, request: InferenceRequest) -> None:
        if request.path not in INFERENCE_PATHS:
            raise GatewayError(404, "PATH_UNKNOWN", "Unsupported inference endpoint")

        if request.alias not in self._config.models:
            raise GatewayError(404, "MODEL_UNKNOWN", "Unknown model alias")

    async def _on_inference_complete(self) -> None:
        """Schedule one idle eviction after a fully clean inference.

        A null ``idle_evict_s`` disables gateway-owned eviction entirely: the
        resident model stays loaded until an explicit switch or shutdown.
        """

        if self._config.idle_evict_s is None:
            return

        self._schedule_idle_evict(self._activity_generation)

    def _schedule_idle_evict(self, generation: int) -> None:
        if self._idle_evict_task is not None and not self._idle_evict_task.done():
            self._idle_evict_task.cancel()

        self._idle_evict_task = asyncio.create_task(self._idle_evict(generation))

    async def _idle_evict(self, generation: int) -> None:
        await asyncio.sleep(self._config.idle_evict_s)

        if generation != self._activity_generation:
            return

        try:
            lease = await self._slots.acquire(asyncio.Event())
        except GatewayError as exc:
            log.info("idle_evict_skipped code=%s", exc.code)
            return

        try:
            if generation != self._activity_generation:
                return

            await self._residency.unload_current()
            log.info("idle_model_unloaded generation=%d", generation)
        except GatewayError as exc:
            log.error("idle_evict_failed code=%s", exc.code)
        finally:
            await lease.close()

    async def _cancel_idle_evict(self) -> None:
        task = self._idle_evict_task
        self._idle_evict_task = None

        if task is None:
            return

        if not task.done():
            task.cancel()

        with contextlib.suppress(asyncio.CancelledError):
            await task
