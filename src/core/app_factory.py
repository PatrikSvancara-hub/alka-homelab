"""FastAPI app factory — assembles the application without any inline
logic at the entry point.

Async because :func:`get_router_configurations` is async; the entry
point (:mod:`src.main`) bridges with a single ``asyncio.run`` call.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI

from src.core.api.routers import get_router_configurations
from src.core.lifespan import lifespan
from src.core.logging_config import setup_logging
from src.core.middleware import setup_middleware
from src.exceptions.handlers import register_exception_handlers

APP_TITLE = "Alka-Homelab AI Platform"
APP_VERSION = "0.3.0"
APP_DESCRIPTION = "Self-hosted AI platform — FastAPI + MLX gateway + PGVector + Open WebUI"


async def create_app() -> FastAPI:
    """Build a fully-wired FastAPI app.

    Sequence:
      0. Apply ``LOG_LEVEL`` from settings to Python logging — must
         happen before any other startup step so diagnostics from
         router registration / middleware setup land at the configured
         level. Without this, every ``logger.info`` is filtered by the
         default root level (WARNING).
      1. Instantiate FastAPI with the lifespan handler.
      2. Register middleware (CORS + request logging — order
         documented in :func:`src.core.middleware.setup_middleware`).
      3. Register every exception handler.
      4. Mount every router returned by
         :func:`get_router_configurations`.
    """
    effective_level = setup_logging()
    logging.getLogger(__name__).info(
        "logging configured at level=%s",
        effective_level,
    )

    app = FastAPI(
        title=APP_TITLE,
        version=APP_VERSION,
        description=APP_DESCRIPTION,
        lifespan=lifespan,
    )
    setup_middleware(app)
    register_exception_handlers(app)

    for cfg in await get_router_configurations():
        app.include_router(cfg.router, prefix=cfg.prefix, tags=cfg.tags)

    return app
