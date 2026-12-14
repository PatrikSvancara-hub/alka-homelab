# =============================================================================
# mlx/mlx_gateway/dependencies.py
#
# Central dependency construction for the native gateway service graph.
# =============================================================================

from typing import cast

import httpx
from fastapi import Request

from .config import Config
from .interfaces.i_gateway_service import IGatewayService
from .services.backend_process_service import BackendProcessService
from .services.gateway_service import GatewayService
from .services.inference_proxy_service import InferenceProxyService
from .services.inference_slot_service import InferenceSlotService
from .services.model_residency_service import ModelResidencyService


def create_gateway_service(
    config: Config,
    *,
    client: httpx.AsyncClient | None = None,
    manage_backend: bool = True,
) -> IGatewayService:
    """Build the gateway with interface-oriented service dependencies."""

    owns_client = client is None
    backend_client = client or httpx.AsyncClient(
        base_url=config.backend_url,
        timeout=httpx.Timeout(config.request_timeout_s, connect=10.0),
        follow_redirects=False,
    )
    backend = BackendProcessService(
        config,
        backend_client,
        manage_backend=manage_backend,
    )
    residency = ModelResidencyService(config, backend_client, backend)
    slots = InferenceSlotService(
        max_waiting=config.max_waiting,
        queue_timeout_s=config.queue_timeout_s,
    )
    proxy = InferenceProxyService(config, backend_client)

    return GatewayService(
        config,
        backend_client,
        backend,
        residency,
        slots,
        proxy,
        owns_client=owns_client,
    )


async def get_gateway_service(request: Request) -> IGatewayService:
    """Resolve the gateway from the app state assigned during construction.

    Per-request resolution (not a module singleton) keeps the service graph
    that ``create_app`` injects — including a test-supplied ``client`` — the
    single source of truth that controllers depend on. Declared ``async`` so
    FastAPI awaits it inline instead of dispatching a synchronous dependency
    through a threadpool: the extra event-loop yield a threadpool hop would
    introduce reorders concurrent inference requests and breaks the FIFO
    admission ordering this gateway guarantees.
    """

    return cast(IGatewayService, request.app.state.gateway)


async def get_gateway_config(request: Request) -> Config:
    """Resolve the gateway configuration from the app state.

    Supplies the HTTP adapter with the request-body limits without widening
    ``IGatewayService`` or exposing ``GatewayService._config``. Async for the
    same event-loop-scheduling reason as :func:`get_gateway_service`.
    """

    return cast(Config, request.app.state.gateway_config)


async def require_api_key(request: Request) -> None:
    """Admission gate for the authenticated OpenAI surface.

    Runs as a router dependency so it completes before any controller body:
    a rejected request never reserves queue admission, never reads the body
    and never reaches the backend. When the feature is disabled the
    authenticator is absent from app state and the gate is a no-op.

    On success the header names that carried the credential (the matched
    record's header plus any generated-shaped header) are recorded on
    ``request.state`` so the proxy filter strips them unconditionally.
    """

    authenticator = getattr(request.app.state, "api_key_authenticator", None)

    if authenticator is None:
        return

    result = authenticator.authenticate(request.headers)
    request.state.auth_strip_header_names = result.strip_header_names
