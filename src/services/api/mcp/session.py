"""MCP session + identity resolution — the task-namespace isolation logic.

Split out of ``mcp_service`` (MCP refactor) so the rules that decide WHICH
session/account a tool call belongs to live in one auditable place:

  * ``_require_session_id`` — priority chain (explicit X-Session-Id header >
    validated ``chat_session_id`` argument > minted transport id).
  * ``_require_user_id``    — the authenticated identity injected by the
    controller from the auth gate (never model-supplied).
  * ``_require_positive_int`` / ``_require_tasks_enabled`` — argument + flag gates.

Every task read/write filters on (session_id, user_id), so these resolvers
are the sole gate keeping one machine's projects invisible to another.
"""

from __future__ import annotations

import logging
import re
import secrets
from typing import Any

from src.common.api.mcp import McpToolCallResult
from src.core.config import settings
from src.services.api.mcp.catalog import _SCOPE_ALL, _SCOPE_SESSION
from src.services.api.mcp.results import _err

logger = logging.getLogger(__name__)

_MCP_SESSION_HEADER: str = "Mcp-Session-Id"
_LEGACY_SESSION_HEADER: str = "X-Session-Id"

_CHAT_SESSION_RE = re.compile(r"^ses_[A-Za-z0-9]+$")
_LEGACY_SESSION_ARG: str = "_legacy_session_id"


def _mint_mcp_session_id() -> str:
    """Generate a fresh ``Mcp-Session-Id`` value for one MCP session.

    The Streamable HTTP server returns this header from ``initialize``
    and the client must echo it on every subsequent request. It is the
    canonical per-session identifier for the session lifetime.

    Format ``ses_<24 hex chars>`` — same prefix as OpenCode's own chat
    session IDs for readability in database rows and logs. Trade-off:
    this transport id is no longer visually distinct from a real
    ``chat_session_id`` — if one ever got echoed back as that argument,
    ``_CHAT_SESSION_RE`` would now wrongly accept it.
    """
    return f"ses_{secrets.token_hex(12)}"


def _require_tasks_enabled() -> McpToolCallResult | None:
    """Return an error result when the feature flag is off.

    ``None`` means the caller may continue. Keeping the gate inline
    per-tool (rather than in ``_execute_tool``) gives operators a
    clear message in the tool result instead of an opaque
    ``unknown tool`` from the dispatch layer.
    """
    if not settings.cli_tasks_enabled:
        return _err(
            "CLI tasks / projects are disabled. Ask the operator to "
            "set settings.cli_tasks_enabled=True before using "
            "create_project / create_task / "
            "mark_task_done / …",
        )
    return None


def _require_session_id(args: dict[str, Any]) -> tuple[str, McpToolCallResult | None]:
    """Resolve the task-namespace session id (session-isolation F1).

    Priority, most trustworthy first:

      1. **explicit ``X-Session-Id`` header** (``_legacy_session_id``,
         injected by ``_tools_call``) — an operator-controlled
         signal used by curl / n8n / functional tests.
      2. **validated ``chat_session_id`` argument** — the OpenCode
         CHAT id the model copied from the "Alka chat session:"
         system line. Must match ``ses_<alnum>``; a malformed value
         is ignored (logged) rather than trusted.
      3. **``session_id`` argument** — the minted ``Mcp-Session-Id``
         (per-connection transport id) or a value a functional test
         supplied directly. This binds tasks to the MCP connection,
         which is shared across chats and reset on reconnect, so it
         is a warned last resort.

    OpenCode passes no chat identifier to MCP itself
    (anomalyco/opencode#6279, closed as not planned); tier 2 is the
    mechanism that lands a stable per-chat id without one.
    """
    legacy = (args.get(_LEGACY_SESSION_ARG) or "").strip()
    if legacy:
        return legacy, None

    chat_session_id = (args.get("chat_session_id") or "").strip()
    if chat_session_id:
        if _CHAT_SESSION_RE.match(chat_session_id):
            return chat_session_id, None
        logger.warning(
            "mcp: ignoring malformed chat_session_id %r — falling back",
            chat_session_id,
        )

    session_id = (args.get("session_id") or "").strip()
    if not session_id:
        return "", _err(
            "Active session id missing. The model must pass the "
            "'chat_session_id' argument (copied from the 'Alka chat "
            "session:' line); alternatively the client sets the "
            "'X-Session-Id' header. No usable session id was found.",
        )
    logger.warning(
        "mcp: task session bound to transport id (chat_session_id "
        "absent) — tasks will not survive an MCP reconnect",
    )
    return session_id, None


def _require_user_id(args: dict[str, Any]) -> tuple[str, McpToolCallResult | None]:
    """Return the OWU user id the controller injected from the auth gate.

    ``_tools_call`` reads ``request.state.mcp_identity`` (set by
    ``require_api_key`` upstream) and writes it into args here. A
    missing value means the MCP request reached us without a valid
    Bearer — which should already have been rejected at the
    controller, so this is treated as a server-internal error.
    """
    user_id = (args.get("user_id") or "").strip()
    if not user_id:
        return "", _err(
            "Authenticated user id missing — auth gate did not "
            "stash identity. This is a server-side wiring bug.",
        )
    return user_id, None


def _resolve_scope(args: dict[str, Any]) -> tuple[str, McpToolCallResult | None]:
    """Validate the ``'session'|'all'`` selector shared by every F2 tool
    (``list_projects``, ``list_open_tasks``, ``get_open_task_detail``).

    ``user_id`` (``_require_user_id``) stays the trust boundary regardless
    of scope — ``'all'`` only ever means "every session this authenticated
    account owns", never another user's rows. This function only validates
    the string; callers still gate ``session_id`` on the result.
    """
    scope = args.get("scope") or _SCOPE_SESSION
    if not isinstance(scope, str) or scope.strip().lower() not in (_SCOPE_SESSION, _SCOPE_ALL):
        return "", _err(f"'scope' must be '{_SCOPE_SESSION}' or '{_SCOPE_ALL}'.")
    return scope.strip().lower(), None


def _require_positive_int(
    args: dict[str, Any],
    field: str,
) -> tuple[int, McpToolCallResult | None]:
    raw = args.get(field)
    if raw is None:
        return 0, _err(f"'{field}' is required.")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0, _err(f"'{field}' must be an integer.")
    if value <= 0:
        return 0, _err(f"'{field}' must be a positive integer.")
    return value, None
