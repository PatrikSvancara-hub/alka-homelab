"""
API key authentication — strict Bearer ``sk-`` gate.

Single auth boundary for headless API_KEY clients:

  * ``/api/v1/mcp``         — MCP JSON-RPC (OpenCode bridge, n8n).
  * ``/v2/cli/*``           — OpenCode CLI orchestrator surface
                              (to be wired in a follow-up patch).
  * any future "no human in the loop" surface that wants the same
    contract.

The Bearer must be an OWU-issued ``sk-...`` key validated against
OWU's own ``api_key`` Postgres table via
:class:`OwuTokenValidator`.

What this module does **not** do — by design:

  * No JWT decode. Browser-session authentication goes through
    :mod:`src.services.api.auth`.
  * No internal docker-network fallback. Container-to-container
    OWU traffic also goes through :mod:`auth`, where the
    :class:`OwuApiKeyResolver` branch resolves the admin token
    on the caller's behalf.
  * No shared-secret check. The legacy ``CLI_API_KEY`` flow was
    removed in the June 2026 OWU api_key refactor.

The token is validated once and the caller's OWU ``user_id`` is
returned as the canonical identity; the raw token lives only on
``request.state.owu_bearer`` for the duration of the request so
downstream :class:`OwuKnowledgeService` instances can reuse it as the
outbound bearer to OWU REST — pass-through ACL enforcement guarantees
the caller only sees what their own OWU permissions grant.
"""

from __future__ import annotations

import logging

from fastapi import Depends, Header, HTTPException, Request, status

from src.common.enums.api.header_type import HeaderType
from src.common.enums.api.header_value import HeaderValue
from src.interfaces.owu.i_owu_token_validator import IOwuTokenValidator
from src.services.owu.owu_token_validator import OwuTokenValidator

OWU_BEARER_STATE_KEY = "owu_bearer"

logger = logging.getLogger(__name__)


_DEFAULT_OWU_TOKEN_VALIDATOR: IOwuTokenValidator = OwuTokenValidator()


def get_owu_token_validator_dep() -> IOwuTokenValidator:
    """FastAPI Depends factory for :class:`IOwuTokenValidator`.

    Lives next to :func:`require_api_key` because that dependency is
    the only consumer and they share a lifecycle. Test fixtures swap
    the implementation through ``app.dependency_overrides`` on this
    factory; production code never touches it directly.
    """
    return _DEFAULT_OWU_TOKEN_VALIDATOR


async def require_api_key(
    request: Request,
    authorization: str | None = Header(default=None),
    validator: IOwuTokenValidator = Depends(get_owu_token_validator_dep),
) -> str:
    """Validate Bearer ``sk-`` against OWU's ``api_key`` table.

    Failure modes:

      * Missing header / wrong scheme   → 401 ``Missing Bearer token``
      * Token not in api_key table      → 401 ``Invalid or expired API key``
      * Token revoked / expires_at past → 401 (same)
      * Postgres unreachable            → 503 ``Could not verify API key``

    Returns:
        The caller's OWU ``user_id`` — the canonical identity for
        owner-scoped persistence (F-T1-02). The raw token is stashed on
        ``request.state.owu_bearer`` for the per-request outbound OWU
        pass-through (:func:`src.services.api.dependencies.get_caller_owu_knowledge_service`)
        and is never returned, logged, or persisted as an identity.
        Failed validation (401/503) leaves no Bearer in request state.
    """
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer token",
            headers={HeaderType.WWW_AUTHENTICATE: HeaderValue.BEARER},
        )

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != HeaderValue.BEARER.lower():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer token",
            headers={HeaderType.WWW_AUTHENTICATE: HeaderValue.BEARER},
        )

    token = token.strip()
    user_id = await validator.validate(token)
    setattr(request.state, OWU_BEARER_STATE_KEY, token)
    return user_id
