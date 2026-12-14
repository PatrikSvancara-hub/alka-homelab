# =============================================================================
# mlx/mlx_gateway/controllers/models_controller.py
#
# OpenAI-compatible model catalog endpoints (collection + single-model detail).
# =============================================================================

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response

from src.utils.serialization.serializer_provider import SerializerProvider

from ..dependencies import get_gateway_service
from ..interfaces.i_gateway_service import IGatewayService
from ..models import ModelResponse, ModelsResponse

router = APIRouter()


@router.get("/v1/models", response_model=ModelsResponse)
async def models(
    gateway: Annotated[IGatewayService, Depends(get_gateway_service)],
) -> ModelsResponse:
    """List every advertised model."""

    return gateway.listing()


@router.get("/v1/models/{alias}", response_model=ModelResponse)
async def model(
    alias: str,
    gateway: Annotated[IGatewayService, Depends(get_gateway_service)],
) -> Response:
    """Return one model's metadata via the established SerializerProvider path."""

    return JSONResponse(
        SerializerProvider.to_dict(gateway.get_model(alias)),
    )
