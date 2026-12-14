from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.db.entity.user import User
from src.common.models.user import UserUpdate
from src.core.security import hash_password
from src.exceptions.base import AppException


@dataclass
class OWAuthUser:
    """Lightweight user object backed by Open WebUI's auth + user tables.

    Exposes the same attributes that auth.py and security.py expect so that
    login works against Open WebUI accounts without a separate FastAPI users table.
    """

    id: str
    email: str
    hashed_password: str
    is_active: bool
    api_key: str | None = None


async def get_by_email(session: AsyncSession, email: str) -> OWAuthUser | None:
    """Return an OWAuthUser from Open WebUI's auth table, or None if not found."""
    row = (
        await session.execute(
            text("SELECT id, email, password, active FROM auth WHERE email = :email"),
            {"email": email},
        )
    ).one_or_none()
    if row is None:
        return None
    return OWAuthUser(
        id=row.id, email=row.email, hashed_password=row.password, is_active=row.active
    )


async def get_by_id(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """Return the User with the given UUID primary key, or None if not found."""
    result = await session.execute(select(User).where(User.id == user_id))
    return result.scalar_one_or_none()


async def get_by_api_key(session: AsyncSession, api_key: str) -> User | None:
    """Return the user matching a permanent key, regardless of active status."""
    result = await session.execute(select(User).where(User.api_key == api_key))
    return result.scalar_one_or_none()


async def create(session: AsyncSession, email: str, password: str) -> User:
    """Create and persist a new User.

    Hashes the plain-text password before storing.  Raises AppException(409)
    if a user with the same email already exists — callers should catch this
    and map it to an appropriate HTTP response.

    Args:
        session:  Active AsyncSession from get_db().
        email:    User's email address (must be unique).
        password: Plain-text password — hashed with bcrypt before storage.

    Returns:
        The newly created User ORM instance (flushed, not yet committed).

    Raises:
        AppException: status_code=409 when email is already registered.
    """
    existing = await get_by_email(session, email)

    if existing is not None:
        raise AppException(
            message=f"Email '{email}' is already registered.",
            status_code=409,
        )

    user = User(email=email, hashed_password=hash_password(password))
    session.add(user)

    await session.flush()

    return user


async def update(
    session: AsyncSession,
    user_id: uuid.UUID,
    data: UserUpdate,
) -> User | None:
    """Apply a partial update to an existing User.

    Only fields explicitly set in *data* (i.e. not None) are written.
    Returns None when no user with *user_id* exists.

    Args:
        session: Active AsyncSession from get_db().
        user_id: UUID of the user to update.
        data:    UserUpdate schema — only non-None fields are applied.

    Returns:
        Updated User instance, or None if not found.
    """
    user = await get_by_id(session, user_id)

    if user is None:
        return None

    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(user, field, value)

    await session.flush()

    return user


async def delete(session: AsyncSession, user_id: uuid.UUID) -> bool:
    """Delete the user with the given UUID.

    Args:
        session: Active AsyncSession from get_db().
        user_id: UUID of the user to delete.

    Returns:
        True if the user existed and was deleted, False if not found.
    """
    user = await get_by_id(session, user_id)

    if user is None:
        return False

    await session.delete(user)
    await session.flush()

    return True
