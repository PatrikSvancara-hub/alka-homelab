from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status

from src.interfaces.admin.i_cache_status_service import ICacheStatusService
from src.interfaces.mcp.i_mcp_service import IMcpService
from src.interfaces.owu.i_owu_api_key_resolver import IOwuApiKeyResolver
from src.interfaces.owu.i_owu_knowledge_service import IOwuKnowledgeService
from src.interfaces.web.i_searxng_proxy_service import ISearXngProxyService
from src.services.api.api_key_auth import OWU_BEARER_STATE_KEY, require_api_key
from src.services.api.cache_status_service import CacheStatusService
from src.services.api.mcp_service import McpService
from src.services.api.mcp_web_search_service import McpWebSearchService
from src.services.owu.owu_api_key_resolver import (
    OwuApiKeyResolver,
    StaticOwuApiKeyResolver,
)
from src.services.owu.owu_knowledge_service import OwuKnowledgeService
from src.services.web.searxng_proxy import SearXngProxyService


def get_cache_status_service() -> ICacheStatusService:
    return CacheStatusService()


def get_searxng_proxy_service() -> ISearXngProxyService:
    return SearXngProxyService()


def get_owu_api_key_resolver() -> IOwuApiKeyResolver:
    """Default resolver — looks up the workspace **admin's** key.

    Used for any internal / background outbound OWU call where there
    is no inbound HTTP request to attribute the call to. The MCP path
    does NOT use this; it uses :func:`get_caller_owu_knowledge_service`
    instead so the outbound key is the caller's own (pass-through).
    """
    return OwuApiKeyResolver()


def get_owu_knowledge_service(
    api_key_resolver: IOwuApiKeyResolver = Depends(get_owu_api_key_resolver),
) -> IOwuKnowledgeService:
    """Admin-scoped OWU bridge. Reserved for callers that genuinely
    need workspace-wide visibility (none today). MCP uses the
    caller-scoped factory below so each user only sees what OWU's own
    ACL grants them."""
    return OwuKnowledgeService(api_key_resolver=api_key_resolver)


def get_caller_owu_knowledge_service(
    http_request: Request,
    _identity: str = Depends(require_api_key),
) -> IOwuKnowledgeService:
    """Per-request OWU bridge wired with the caller's own Bearer.

    ``require_api_key`` already validated the token against OWU's
    ``api_key`` table and stashed it on ``request.state.owu_bearer``
    (it returns the ``user_id`` as identity, never the token — F-T1-02).
    Here we wrap the stashed token in a :class:`StaticOwuApiKeyResolver`
    so the knowledge service sends that same token on outbound calls.
    Result: Lucinka calling MCP sees only what OWU permits *her* to see;
    Patrik sees the whole workspace because his role is admin.

    A missing stash after a passed gate is a contract violation →
    closed 401. This factory must never fall back to the admin resolver.
    """
    caller_token = getattr(http_request.state, OWU_BEARER_STATE_KEY, None)
    if not caller_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer token",
        )
    return OwuKnowledgeService(
        api_key_resolver=StaticOwuApiKeyResolver(caller_token),
    )


def get_mcp_service(
    owu_knowledge_service: IOwuKnowledgeService = Depends(
        get_caller_owu_knowledge_service,
    ),
) -> IMcpService:
    return McpService(owu_knowledge_service=owu_knowledge_service)


def get_mcp_web_search_service(
    searxng_proxy_service: ISearXngProxyService = Depends(get_searxng_proxy_service),
) -> IMcpService:
    return McpWebSearchService(searxng_proxy_service=searxng_proxy_service)
