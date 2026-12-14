# =============================================================================
# mlx/mlx_gateway/controllers/health_controller.py
#
# Operational-status endpoints. Kept as two separate handlers because their
# semantics differ: liveness observes cached state (always 200), readiness
# actively probes the owned backend (503 until it is genuinely ready).
# =============================================================================

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from ..dependencies import get_gateway_service
from ..interfaces.i_gateway_service import IGatewayService
from ..models import HealthResponse

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
async def health(
    gateway: Annotated[IGatewayService, Depends(get_gateway_service)],
) -> HealthResponse:
    """Liveness: report observed backend state without probing upstream."""

    return gateway.health()


@router.get("/ready", response_model=HealthResponse)
async def ready(
    gateway: Annotated[IGatewayService, Depends(get_gateway_service)],
) -> HealthResponse:
    """Readiness: force a backend probe; 503 until the owned backend is ready."""

    return await gateway.ready()
