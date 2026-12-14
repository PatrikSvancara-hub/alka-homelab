from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from src.core.config import settings
from src.interfaces.web.i_searxng_proxy_service import ISearXngProxyService
from src.services.api.auth import _is_trusted_internal_peer
from src.services.api.dependencies import get_searxng_proxy_service
from src.utils.web_search_rate import sliding_window_ok

logger = logging.getLogger(__name__)

router = APIRouter()


def _internal_network_only(request: Request) -> None:
    """Block external callers — proxy is for OWU container only.

    Reuses the same trust check the auth layer applies for the
    ``X-OpenWebUI-User-Id`` header path so the gate stays consistent
    with the rest of the trust boundary (RFC-1918 OR explicit
    ``ALKA_TRUSTED_INTERNAL_HOSTS`` list per ``alka_strict_peer_check``).
    """
    if not _is_trusted_internal_peer(request):
        peer = request.client.host if request.client else "?"
        logger.warning(
            "searxng_proxy: external peer rejected (%s) on %s",
            peer,
            request.url.path,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="SearXNG proxy is for internal Docker network callers only",
        )


def _rate_limit_by_client_ip(request: Request) -> None:
    """Sliding-window frequency cap per calling container IP (P6/B6).

    Runs after the peer check, so only trusted internal callers consume the
    window. Identity is the source IP — the route cannot see the end user
    (OWU does not forward one), which in practice bounds all OWU
    web-search traffic together. ``WEB_SEARXNG_PROXY_RATE_LIMIT_PER_MIN<=0``
    disables the cap.
    """
    limit = settings.web_searxng_proxy_rate_limit_per_min
    if limit <= 0:
        return
    peer = request.client.host if request.client else "unknown"
    if not sliding_window_ok("searxng_proxy", peer, limit):
        logger.warning(
            "searxng_proxy: rate limit (%d/min) exceeded by peer %s",
            limit,
            peer,
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"SearXNG proxy rate limit ({limit}/min per client) exceeded",
        )


@router.get("/search")
async def searxng_proxy_search(
    request: Request,
    q: str = Query(..., min_length=1, max_length=400, description="Search query"),
    format: str = Query("json", description="Response format — only 'json' supported"),
    language: str | None = Query(None, description="ISO language code or 'auto'"),
    categories: str | None = Query(None, description="Comma-separated SearXNG categories"),
    pageno: int | None = Query(None, ge=1, description="Pagination — page number (default 1)"),
    time_range: str | None = Query(None, description="Optional: day / week / month / year"),
    safesearch: int | None = Query(None, ge=0, le=2, description="0=off, 1=moderate, 2=strict"),
    _peer_check: None = Depends(_internal_network_only),
    _rate_check: None = Depends(_rate_limit_by_client_ip),
    service: ISearXngProxyService = Depends(get_searxng_proxy_service),
) -> dict:
    """SearXNG-compatible search with Alka URL guard.

    All validation, the enabled/disabled gate, and upstream-error
    mapping live in the service — it raises ``AppException`` subclasses,
    caught by the global handler (``src/exceptions/handlers.py``).
    """
    return await service.search_from_query(
        q=q,
        format=format,
        language=language,
        categories=categories,
        pageno=pageno,
        time_range=time_range,
        safesearch=safesearch,
    )
