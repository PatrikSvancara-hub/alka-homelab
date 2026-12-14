"""
Shared authentication dependency for Alka-Homelab.

Every public FastAPI endpoint goes through ``require_auth``. The
server listens container-internal on ``:8000`` (compose publishes it
to 127.0.0.1 only) and Caddy exposes just the two MCP routes — the live
topology is pinned in ``documentations/AUTH_HEADER_TRUST.md``. Without
a valid Bearer token the request is rejected with 401 — Caddy's routing
filter is treated as defense-in-depth, not the only line of defense.

Accepted credentials (tried in order):
    1. **OWU-issued API key** (``sk-...``) — validated against OWU's
       own ``api_key`` Postgres table via :class:`OwuTokenValidator`.
       Each user creates their own key in OWU UI → Settings → Account
        → API Keys; the key is used for OpenCode (``ALKA_API_KEY``
        env) and MCP (Bearer). Replaces the legacy
       static ``CLI_API_KEY`` shared-secret that lived here pre-refactor.
    2. JWT access token signed with SECRET_KEY — issued by FastAPI
       ``/v1/auth/token`` for browser/web user sessions.

Returned identity is the OWU ``user_id`` (UUID) or the JWT subject —
both feed the rate limiter's bucket key and the audit log.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import time
import uuid

from fastapi import Depends, HTTPException, Request, status

from src.common.enums.api.header_type import HeaderType
from src.common.enums.api.header_value import HeaderValue
from src.core.config import settings
from src.services.api.api_key_auth import OWU_BEARER_STATE_KEY
from src.services.common.rate_limiter import enforce_rate_limit
from src.services.owu.owu_token_validator import OwuTokenValidator
from src.services.owu.owu_user_key_resolver import OwuUserKeyResolver

logger = logging.getLogger(__name__)

_PEER_DNS_TTL_SECONDS: float = 30.0
_PEER_DNS_CACHE: dict[str, tuple[float, frozenset[str]]] = {}


_TOKEN_VALIDATOR: OwuTokenValidator = OwuTokenValidator()
_USER_KEY_RESOLVER: OwuUserKeyResolver = OwuUserKeyResolver()


_OWU_USER_ID_HEADER: str = "X-OpenWebUI-User-Id"


def _client_signature(request: Request) -> str:
    """Compact client identifier for auth-failure log lines.

    Returns "ip=<addr> ua=<user-agent[:80]> path=<request.path>" so operators
    can trace which caller failed auth without needing trace-level logging.
    """
    ip = request.client.host if request.client else "?"
    ua = request.headers.get(HeaderType.USER_AGENT, "?")[:80]
    return f"ip={ip} ua={ua!r} path={request.url.path}"


def _resolve_trusted_peer_ips(hosts: tuple[str, ...]) -> frozenset[str]:
    """Resolve the configured Docker service hostnames to their current IPs.

    Uses Docker's embedded DNS via ``socket.getaddrinfo``. Result is cached
    per-hostname for ``_PEER_DNS_TTL_SECONDS`` so a container recreate that
    rotates the IP is picked up automatically. Failed lookups are NOT
    cached — we'd rather pay the resolution cost again than fail closed
    permanently if DNS hiccups for one request.
    """
    now = time.monotonic()
    resolved: set[str] = set()
    for host in hosts:
        cached = _PEER_DNS_CACHE.get(host)
        if cached and cached[0] > now:
            resolved.update(cached[1])
            continue
        try:
            ips = frozenset(str(info[4][0]) for info in socket.getaddrinfo(host, None))
        except socket.gaierror as exc:
            logger.warning("auth.peer_dns: failed to resolve trusted host %r: %s", host, exc)
            continue
        _PEER_DNS_CACHE[host] = (now + _PEER_DNS_TTL_SECONDS, ips)
        resolved.update(ips)
    return frozenset(resolved)


def _is_trusted_internal_peer(request: Request) -> bool:
    """Return True when the request originates from a trusted internal service.

    Trust boundary for the ``X-OpenWebUI-User-Id`` header path. Two modes,
    selected by ``settings.alka_strict_peer_check``:

    * **Strict mode (default — the deployed posture)**: peer IP must
      match the live resolved IP of a Docker service listed in
      ``settings.alka_trusted_internal_hosts``. An external attacker
      reaching us through Caddy surfaces with the Caddy container IP,
      which never matches OWU's — so the header trust gate stays closed.

    * **Legacy permissive mode** (``alka_strict_peer_check=False``,
      discouraged): any peer whose address satisfies
      ``ipaddress.ip_address(...).is_private`` is accepted — that is
      RFC-1918 *plus* loopback, link-local and IPv6 loopback. Only
      defensible on an isolated LAN; startup emits a warning while it is
      active (see :func:`peer_trust_startup_warnings`).

    ``request.client.host`` must stay the raw TCP peer: uvicorn runs with
    ``--no-proxy-headers`` (root Dockerfile — its proxy-header handling
    is ON by default since 0.46 with loopback-only proxy trust, and only
    an in-container caller could ever present as loopback). We
    deliberately do NOT honour ``X-Forwarded-For`` — an attacker who
    reached us through any routable path could spoof that header
    trivially.

    WARNING for operators: if FastAPI ``:8000`` is ever published beyond
    loopback, the strict-mode check above is the only thing standing
    between an external caller and a forged user identity — keep
    ``--no-proxy-headers`` and re-review BEFORE any topology change
    (live topology: ``documentations/AUTH_HEADER_TRUST.md``).
    """
    if request.client is None:
        return False
    peer_host = request.client.host

    if settings.alka_strict_peer_check:
        hosts = tuple(settings.alka_trusted_internal_hosts)
        if not hosts:
            logger.warning("auth.peer_check: strict mode on but no trusted hosts configured")
            return False
        trusted_ips = _resolve_trusted_peer_ips(hosts)
        return peer_host in trusted_ips

    try:
        ip = ipaddress.ip_address(peer_host)
    except ValueError:
        return False
    return ip.is_private


_is_internal_peer = _is_trusted_internal_peer


def peer_trust_startup_warnings() -> list[str]:
    """Operator-facing warnings for the header-trust boundary, computed
    ONCE at startup. Purely config-level — performs no DNS lookups (name
    resolution stays per-request in :func:`_is_trusted_internal_peer`).
    Returns an empty list when the recommended posture (strict mode with
    a non-empty allowlist) is active.
    """
    warnings: list[str] = []
    if not settings.alka_strict_peer_check:
        warnings.append(
            "alka_strict_peer_check=False: the X-OpenWebUI-User-Id header-trust "
            "path accepts ANY ipaddress.is_private peer (RFC-1918 plus loopback "
            "and link-local) — legacy LAN-only mode; enable strict mode before "
            "any wider exposure"
        )
    elif not tuple(settings.alka_trusted_internal_hosts):
        warnings.append(
            "alka_strict_peer_check=True but alka_trusted_internal_hosts is empty: "
            "the header-trust path stays fail-closed and OWU forwarded-header "
            "identity will not work (Bearer/JWT paths unaffected)"
        )
    return warnings


def _is_valid_uuid(value: str) -> bool:
    """Cheap UUID-shape check before we trust a header for a DB query."""
    try:
        uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return False
    return True


async def require_auth(request: Request) -> str:
    """Validate the caller and return their identity string.

    Accepts three credential shapes (tried in this order so the most
    specific wins):

      1. **Explicit Bearer** ``sk-...`` — OpenCode CLI / MCP / curl
         path. Validates against OWU's ``api_key`` table.
      2. **Explicit Bearer JWT** — FastAPI-issued session token. Used
         only by the browser auth flow under ``/v1/auth/token``.
      3. **``X-OpenWebUI-User-Id`` header from a trusted internal peer**
         (Plan A step 5). OWU UI forwards the header on every upstream
         call when ``ENABLE_FORWARD_USER_INFO_HEADERS=true``; the auth
         layer trusts it only when ``request.client.host`` matches the
         live-resolved strict allowlist (see :func:`_is_trusted_internal_peer`),
         then resolves the user's most recent unexpired ``sk-...`` from
         OWU's ``api_key`` table and stashes it on
         ``request.state.owu_bearer`` — PR-D2 wiring then forwards
         that key to every OWU REST call so per-user ACL filters in.

    Returns:
        OWU ``user_id`` (UUID string) or the JWT subject — both stable
        strings the rate limiter and audit log can bucket on.

    Side effect:
        On any path that resolves an OWU key the raw bearer is stashed
         on ``request.state.owu_bearer`` so downstream services can forward it.
        JWT-only paths leave it unset — a session JWT is not an OWU
        credential.

    Raises:
        HTTPException 401 if no credential matches.
        HTTPException 503 if OWU's Postgres is unreachable so the
        operator can distinguish "your token is bad" from "the
        validator can't reach the DB right now".
    """
    auth = request.headers.get(HeaderType.AUTHORIZATION, "")

    if auth.startswith("Bearer "):
        credential = auth.removeprefix("Bearer ").strip()

        try:
            identity = await _TOKEN_VALIDATOR.validate(credential)
        except HTTPException as owu_exc:
            if owu_exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                raise
        else:
            setattr(request.state, OWU_BEARER_STATE_KEY, credential)
            return identity

        try:
            from src.core.security import TOKEN_TYPE_ACCESS, decode_token

            return decode_token(credential, expected_type=TOKEN_TYPE_ACCESS)
        except HTTPException:
            pass

    header_user_id = request.headers.get(_OWU_USER_ID_HEADER, "").strip()
    if header_user_id and _is_trusted_internal_peer(request):
        if not _is_valid_uuid(header_user_id):
            logger.warning(
                "Alka-Homelab auth: malformed %s header — %s",
                _OWU_USER_ID_HEADER,
                _client_signature(request),
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=(f"Malformed {_OWU_USER_ID_HEADER} — expected a UUID."),
                headers={HeaderType.WWW_AUTHENTICATE: HeaderValue.BEARER},
            )
        key = await _USER_KEY_RESOLVER.get_for_user(header_user_id)
        if key is None:
            logger.info(
                "Alka-Homelab auth: user %s has no api_key in OWU — %s",
                header_user_id,
                _client_signature(request),
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=(
                    "Create an API key in Open WebUI → Settings → "
                    "Account → API Keys before chatting with this "
                    "model. The server uses your personal key to scope "
                    "knowledge / templates / tools to your account."
                ),
                headers={HeaderType.WWW_AUTHENTICATE: HeaderValue.BEARER},
            )
        setattr(request.state, OWU_BEARER_STATE_KEY, key)
        logger.info(
            "auth.internal_trust user_id=%s peer_ip=%s path=%s",
            header_user_id,
            request.client.host if request.client else "?",
            request.url.path,
        )
        return header_user_id

    if not auth.startswith("Bearer "):
        logger.warning(
            "Alka-Homelab auth: missing Bearer header — %s",
            _client_signature(request),
        )
    else:
        logger.warning(
            "Alka-Homelab auth: token did not match OWU api_key or JWT — %s",
            _client_signature(request),
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid API key or token",
        headers={HeaderType.WWW_AUTHENTICATE: HeaderValue.BEARER},
    )


def get_request_bearer(request: Request) -> str | None:
    """FastAPI dependency: read the OWU Bearer ``require_auth`` stashed
    on ``request.state``.

    Returns ``None`` when:
      * the request was authenticated via JWT (no OWU credential), OR
      * the request bypassed ``require_auth`` (test client without auth, etc.).

    Endpoints / orchestrators that want per-user forwarding take this
    dependency and pass the result down to ``search_similar`` or
    ``OwuKnowledgeService``. ``None`` callers fall
    back to the admin resolver — preserves behaviour for unmigrated
    code paths during the staged rollout in PR-D2.
    """
    return getattr(request.state, OWU_BEARER_STATE_KEY, None)


async def require_auth_rl(
    request: Request,
    identity: str = Depends(require_auth),
) -> str:
    """Composite dependency: authenticate THEN rate-limit.

    Use this on every public endpoint instead of ``require_auth`` directly so
    auth failures (401) take precedence over rate-limit denials (429) and the
    rate limiter has the authenticated identity to bucket on.

    Returns:
        Same identity string as ``require_auth`` for downstream use.
    """
    await enforce_rate_limit(request, identity)
    return identity


async def rate_limit_only(request: Request) -> None:
    """Rate-limit gate for anonymous endpoints.

    Buckets by peer IP (or the first hop in ``X-Forwarded-For`` when the
    request reached us through Caddy). Used on routes that intentionally
    skip ``require_auth`` — model-list discovery in particular —
    because OWU's dropdown probe must succeed before anyone has
    authenticated, but we still want a DoS gate on the public surface.
    """
    await enforce_rate_limit(request, auth_id="")
