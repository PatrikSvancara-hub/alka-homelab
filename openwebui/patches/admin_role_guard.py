"""
Alka-Homelab admin-role assignment guard for Open WebUI.

Mounted into the OWU container at:
    /app/backend/open_webui/utils/admin_role_guard.py

Blocks every API path that would set a user's ``role`` to ``"admin"``:
  - POST /api/v1/auths/add            (create user)
  - POST /api/v1/users/{user_id}/update  (update user; role is one of its fields)

The admin role is intentionally NOT settable from any HTTP surface.
New admin accounts are seeded directly in the DB by the operator
(``UPDATE public."user" SET role='admin' WHERE email='...'``).

Why: API admin-elevation widens blast radius if an admin Bearer token
leaks (token forgery, log capture, compromised admin device). With this
guard the worst case from a stolen admin token is regular-user creation
and regular-user role flips — never admin escalation.

Rejection returns HTTP 400 with a clear operator-facing detail. The
guard is request-scoped (no DB, no Redis, no I/O), so it adds zero
measurable latency.
"""

from __future__ import annotations

from enum import StrEnum

from fastapi import HTTPException, status


class OwuRole(StrEnum):
    """Mirrors the string values stored in OWU's ``user.role`` column.

    OWU persists role as a plain string, not a DB enum — this enum
    exists only on the validation boundary to keep comparisons type-safe
    and grep-able. The underlying values MUST match OWU's accepted set
    (``user``, ``admin``, ``pending``); changing them silently here
    would let admin-role payloads slip through unmatched.
    """

    USER = "user"
    ADMIN = "admin"
    PENDING = "pending"


_BLOCK_DETAIL = "Role not allowed"


def assert_not_admin(role: str | None, *, action: str) -> None:
    """Raise HTTP 400 when ``role`` would elevate a user to admin.

    Args:
        role: Role string from the inbound request body. ``None`` is
            always safe (partial updates that don't touch role) and
            passes through.
        action: Short identifier of the calling endpoint (``"add_user"``,
            ``"update_user"``, ...) — embedded in the response detail
            so the operator can tell from the toast which surface tried
            to elevate. Recipe for seeding admins is in
            ``documentations/OWU_ADMIN_SEED.md``.
    """
    if role is None:
        return
    if role.strip().lower() == OwuRole.ADMIN.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"[{action}] {_BLOCK_DETAIL}",
        )
