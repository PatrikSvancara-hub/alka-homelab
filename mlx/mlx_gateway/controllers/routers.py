# =============================================================================
# mlx/mlx_gateway/controllers/routers.py
#
# Local router-registration table for the standalone MLX gateway. Mirrors the
# shape of ``src/core/api/routers.py`` but imports nothing from ``src.core``:
# the gateway owns its own bare-path mount order.
# =============================================================================

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from fastapi import APIRouter, Depends


@dataclass(frozen=True)
class RouterConfig:
    """One row in the gateway's mount table (bare paths, untagged by design)."""

    router: APIRouter
    prefix: str
    tags: list[str | Enum]
    dependencies: list[Any] = field(default_factory=list)


def get_router_configurations() -> list[RouterConfig]:
    """Return every router the gateway app mounts, in registration order.

    Imports are local to the function so that inspecting the table does not
    pull the controller import chain at module-load time. The API-key gate is
    mounted here — health and readiness stay open on purpose.
    """

    from ..dependencies import require_api_key
    from . import health_controller, inference_controller, models_controller

    api_key_gate = [Depends(require_api_key)]

    return [
        RouterConfig(router=health_controller.router, prefix="", tags=[]),
        RouterConfig(
            router=models_controller.router,
            prefix="",
            tags=[],
            dependencies=api_key_gate,
        ),
        RouterConfig(
            router=inference_controller.router,
            prefix="",
            tags=[],
            dependencies=api_key_gate,
        ),
    ]
