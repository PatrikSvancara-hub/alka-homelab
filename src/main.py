"""FastAPI application entry point.

Intentionally tiny — the entry file just bridges sync uvicorn /
ASGI loading to the async :func:`create_app` factory. All real
wiring (lifespan, middleware, routers, exception handlers) lives in
:mod:`src.core.app_factory` and the modules it composes.

Why threaded bridge:
    :func:`create_app` is async (so :func:`get_router_configurations`
    can stay async + extensible). Calling it at module load time has
    to work both for uvicorn (no event loop yet) and for pytest-async
    fixtures (loop already running on the main thread). Running the
    coroutine on a dedicated worker thread gives it its own private
    event loop — neither caller's state is disturbed.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI

from src.core.app_factory import create_app


def _build_app() -> FastAPI:
    """Run :func:`create_app` on a single-shot worker thread and
    return the finished FastAPI instance."""
    with ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(asyncio.run, create_app()).result()


app = _build_app()
