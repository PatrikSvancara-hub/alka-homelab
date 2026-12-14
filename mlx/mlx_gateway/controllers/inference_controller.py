# =============================================================================
# mlx/mlx_gateway/controllers/inference_controller.py
#
# OpenAI-compatible inference endpoints. All paths (chat, completions,
# embeddings, responses, image and video generations) share one handler so
# the request path stays intact for downstream validation. The block below is
# the hardened inference path moved verbatim from app.py: admission is
# reserved before the body is read, the disconnect watcher starts only after a
# successful parse, and cleanup ordering on every exit is preserved.
# =============================================================================

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse

from ..config import Config
from ..dependencies import get_gateway_config, get_gateway_service
from ..interfaces.i_gateway_service import IGatewayService
from ..utils.http_protocol import monitor_disconnect, parse_inference_request

router = APIRouter()


@router.post("/v1/chat/completions")
@router.post("/v1/completions")
@router.post("/v1/embeddings")
@router.post("/v1/responses")
@router.post("/v1/images/generations")
@router.post("/v1/video/generations")
async def inference(
    request: Request,
    gateway: Annotated[IGatewayService, Depends(get_gateway_service)],
    cfg: Annotated[Config, Depends(get_gateway_config)],
) -> Response:
    admission = gateway.reserve_inference()

    try:
        inference_request = await parse_inference_request(
            request,
            max_body_bytes=cfg.max_body_bytes,
            body_timeout_s=cfg.body_timeout_s,
        )
    except BaseException:
        await admission.close()
        raise

    disconnected = asyncio.Event()
    disconnect_task = asyncio.create_task(
        monitor_disconnect(request, disconnected),
    )

    try:
        result = await gateway.infer(inference_request, disconnected, admission)
    except BaseException:
        await _cancel_task(disconnect_task)
        raise

    await _cancel_task(disconnect_task)

    if result.chunks is None:
        return Response(
            content=result.body,
            status_code=result.status_code,
            headers=result.headers,
        )

    try:
        return StreamingResponse(
            result.chunks,
            status_code=result.status_code,
            headers=result.headers,
        )
    except BaseException:
        await result.close()
        raise


async def _cancel_task(task: asyncio.Task[None]) -> None:
    """Cancel and await one local watcher without hiding unrelated failures."""

    if not task.done():
        task.cancel()

    with suppress(asyncio.CancelledError):
        await task
