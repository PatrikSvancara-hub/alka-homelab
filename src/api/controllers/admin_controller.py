"""
Admin / observability endpoints.

Currently exposes a single read-only cache-status snapshot. Gated behind
``require_auth_rl`` so the surface stays closed when Caddy's LAN-only
``@public_ip`` block is removed for public HTTPS deploy — the values are
not secret but the endpoint shouldn't be a free reconnaissance window
for anonymous internet callers.

The dependency is applied at the router level so any future admin
endpoint added here inherits the gate automatically.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from src.common.api.response.cache_status_response import CacheStatusResponse
from src.interfaces.admin.i_cache_status_service import ICacheStatusService
from src.services.api.auth import require_auth_rl
from src.services.api.dependencies import get_cache_status_service

router = APIRouter(dependencies=[Depends(require_auth_rl)])


@router.get("/cache-status", tags=["admin"], response_model=CacheStatusResponse)
async def cache_status(
    service: ICacheStatusService = Depends(get_cache_status_service),
) -> CacheStatusResponse:
    return await service.get_status()
