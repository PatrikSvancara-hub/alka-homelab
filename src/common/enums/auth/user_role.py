"""Application user role — coarse-grained authorisation bucket.

Stored as the ``users.role`` column. Replaces the previous boolean
``is_superuser`` field so the surface scales beyond two states
without a schema migration every time we add a new bucket
(``moderator``, ``viewer``, …).

Values are lowercase strings so the column maps 1:1 to what's on the
wire — no encode/decode glue in the repository layer.
"""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    """Coarse-grained authorisation bucket for an Alka-Homelab user."""

    ADMIN = "admin"
    """Full access — manage other users, read every audit row, hit the
    admin observability surface (``/admin/...``)."""

    USER = "user"
    """Default bucket — own data only, no privileged routes."""
