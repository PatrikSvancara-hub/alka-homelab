"""HTTP middleware wiring — CORS + request logging.

Synchronous because middleware registration is pure ASGI plumbing
(no I/O). Lives outside :mod:`src.main` so the entry point file stays
free of inline logic.
"""

from __future__ import annotations

import logging
import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from src.core.api.cors_policy import ALLOWED_HEADERS, ALLOWED_METHODS
from src.core.config import settings

logger = logging.getLogger(__name__)


def setup_middleware(app: FastAPI) -> None:
    """Register every middleware the app needs.

    Order matters in Starlette: ``add_middleware`` PREPENDS to the
    stack, so the middleware registered LAST runs FIRST. We:

      1. Register CORS first → becomes the inner layer.
      2. Register the logging middleware last → becomes the outer
         layer → sees every request (including preflight OPTIONS
         before CORS short-circuits them).
    """
    _register_cors(app)
    _register_request_logging(app)


def _register_cors(app: FastAPI) -> None:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=ALLOWED_METHODS,
        allow_headers=ALLOWED_HEADERS,
    )


def _register_request_logging(app: FastAPI) -> None:
    @app.middleware("http")
    async def _log_requests(request: Request, call_next):
        t0 = time.monotonic()
        response = await call_next(request)
        duration_ms = int((time.monotonic() - t0) * 1000)
        logger.info(
            "%s %s → %d [%dms]",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
        )
        return response
