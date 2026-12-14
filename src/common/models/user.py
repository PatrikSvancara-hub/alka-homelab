from __future__ import annotations

from pydantic import BaseModel, EmailStr

from src.common.enums.auth.user_role import UserRole


class UserUpdate(BaseModel):
    """Partial update schema — only fields explicitly set are applied.

    Every field is optional so callers can update ``email`` alone,
    ``is_active`` alone, ``role`` alone, or any subset in one request.
    """

    email: EmailStr | None = None

    is_active: bool | None = None

    role: UserRole | None = None
