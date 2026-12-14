# =============================================================================
# mlx/mlx_gateway/app.py
#
# Thin FastAPI app factory for the native loopback-only MLX gateway. Endpoint
# definitions live in the controllers package; this module only builds the
# service graph, wires the lifespan and the error handler, and mounts routers.
# =============================================================================

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from src.utils.serialization.serializer_provider import SerializerProvider

from .api_keys import ApiKeyAuthenticator
from .config import Config, load_config
from .controllers.routers import get_router_configurations
from .dependencies import create_gateway_service
from .exceptions import GatewayError
from .models import ErrorModel, ErrorResponse
from .request_context import (
    CLAIMED_IP_HEADERS,
    CLAIMED_IP_MARKER,
    PEER_UNKNOWN,
    REQUEST_ID_HEADER,
    get_request_id,
    reset_request_id,
    sanitize_inbound,
    set_request_id,
)


def create_app(
    config: Config | None = None,
    *,
    client: httpx.AsyncClient | None = None,
    manage_backend: bool = True,
) -> FastAPI:
    """Construct the HTTP adapter and its injected service graph."""

    cfg = config or load_config()
    gateway = create_gateway_service(
        cfg,
        client=client,
        manage_backend=manage_backend,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Run the full cleanup chain exactly once on shutdown. GatewayService
        # .close() closes the backend and the owned client independently, so a
        # backend failure still releases the client; a terminal failure here is
        # left to propagate so Uvicorn logs it rather than being swallowed.
        try:
            yield
        finally:
            await gateway.close()

    app = FastAPI(
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.gateway = gateway
    app.state.gateway_config = cfg

    if cfg.api_keys.enabled:
        app.state.api_key_authenticator = ApiKeyAuthenticator(cfg.api_keys.store)
    else:
        # Deployment-ordering signal: with the gate disabled this gateway
        # accepts everything, so the Caddy edge must still enforce the old
        # header gate until `mlx-keys.py import-admin` + enabled=true +
        # restart are done. See mlx/README.md (rollout order).
        logging.getLogger("mlx.gateway").warning(
            "api_keys disabled: gateway relies on the Caddy header gate; "
            "do not reload an API-key Caddyfile against this config"
        )

    access_logger = logging.getLogger("mlx.gateway.access")

    @app.middleware("http")
    async def request_correlation(request: Request, call_next):  # type: ignore[no-untyped-def]
        """K15: one correlation id per request; access line logs ONLY
        method/path/status/rid/peer — never header values. Client-claimed
        IP headers are flagged unverified, never resolved to identity."""
        rid = sanitize_inbound(request.headers.get(REQUEST_ID_HEADER))
        token = set_request_id(rid)
        try:
            response = await call_next(request)
        finally:
            reset_request_id(token)
        response.headers[REQUEST_ID_HEADER] = rid
        peer = request.client.host if request.client else PEER_UNKNOWN
        claimed = any(request.headers.get(name) for name in CLAIMED_IP_HEADERS)
        access_logger.info(
            "access %s %s -> %s rid=%s peer=%s%s",
            request.method,
            request.url.path,
            response.status_code,
            rid,
            peer,
            CLAIMED_IP_MARKER if claimed else "",
        )
        return response

    @app.exception_handler(GatewayError)
    async def gateway_error_handler(
        _request: Request,
        exc: GatewayError,
    ) -> JSONResponse:
        body = ErrorResponse(
            error=ErrorModel(message=exc.message, code=exc.code),
        )

        headers: dict[str, str] = {REQUEST_ID_HEADER: get_request_id() or "unknown"}

        if exc.status == 503:
            headers["Retry-After"] = "5"
        elif exc.status == 401:
            headers["WWW-Authenticate"] = "Bearer"

        return JSONResponse(
            SerializerProvider.to_dict(body),
            status_code=exc.status,
            headers=headers,
        )

    for route in get_router_configurations():
        app.include_router(
            route.router,
            prefix=route.prefix,
            tags=route.tags,
            dependencies=route.dependencies,
        )

    return app
