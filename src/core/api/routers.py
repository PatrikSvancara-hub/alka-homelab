"""Router registration table — what controllers mount where.

Single function returns every router the app should expose, in the
order they should be registered. ``src/main.py`` (via
:func:`src.core.app_factory.create_app`) iterates the list — no
``include_router`` calls elsewhere.

Why async:
    Today the function only assembles a static list, so ``async`` is
    not load-bearing. It is declared async so future configs can pull
    from settings / DB / a remote feature-flag service (e.g. enable
    the MCP surface only when an OWU key is configured) without
    changing the call site in :mod:`src.core.app_factory`.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter

from src.core.api.api_routing import ApiRouting, ApiVersion


@dataclass(frozen=True)
class RouterConfig:
    """One row in the router-mount table.

    ``prefix=""`` keeps whatever the router declared internally
    (``APIRouter(prefix="…")``) — used by ``health_controller``, which
    pins its own bare-root paths.
    """

    router: APIRouter
    prefix: str
    tags: list[str]


async def get_router_configurations() -> list[RouterConfig]:
    """Return every router config the FastAPI app should mount.

    Imports happen inside the function so that pulling the routers
    table never triggers a heavy import chain at module-load time —
    handy for tests that import :mod:`src.core.api.routers` to inspect
    the table without booting the full app.
    """
    from src.api.controllers import (
        admin_controller,
        health_controller,
        mcp_controller,
        mcp_web_search_controller,
        web_proxy_controller,
    )

    return [
        RouterConfig(
            router=health_controller.router,
            prefix="",
            tags=["health"],
        ),
        RouterConfig(
            router=mcp_controller.router,
            prefix=ApiRouting.custom(ApiVersion.V1),
            tags=["mcp"],
        ),
        RouterConfig(
            router=mcp_web_search_controller.router,
            prefix=ApiRouting.custom(ApiVersion.V1),
            tags=["mcp"],
        ),
        RouterConfig(
            router=web_proxy_controller.router,
            prefix=ApiRouting.custom(ApiVersion.V1, "web", "searxng-proxy"),
            tags=["web-proxy"],
        ),
        RouterConfig(
            router=admin_controller.router,
            prefix="/admin",
            tags=["admin"],
        ),
    ]
