"""Read-only health endpoint.

Lives as its own controller (rather than inline in ``src/main.py``)
so the app factory can mount it via the same router-registration
loop as every other route — no special-case ``@app.get`` lying at
the module top level.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from src.common.models.health import HealthResponse

router = APIRouter()


@router.get("/health", tags=["health"], response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    """Return the app's title + version. Used by Docker / oncall
    liveness probes — no auth, no DB hit, no upstream calls."""
    app = request.app
    return HealthResponse(version=app.version, system=app.title)
