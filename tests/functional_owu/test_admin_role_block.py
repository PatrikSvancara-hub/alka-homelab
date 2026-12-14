from __future__ import annotations

import uuid

import httpx
import pytest

from tests.functional_owu.conftest import requires_owu

pytestmark = [pytest.mark.asyncio, requires_owu]


def _disposable_email() -> str:
    """Per-test email so reruns don't collide on OWU's UNIQUE(email)."""
    return f"role-guard-{uuid.uuid4().hex[:12]}@alka-homelab.test"


async def _delete_user(client: httpx.AsyncClient, user_id: str) -> None:
    """Best-effort teardown — log but don't fail the test on a 4xx
    delete (e.g. user never created because guard fired earlier)."""
    try:
        await client.delete(f"/api/v1/users/{user_id}")
    except httpx.RequestError:
        pass


async def test_add_user_with_admin_role_returns_400(
    owu_client: httpx.AsyncClient,
):
    """POST /auths/add role=admin must be rejected by the guard with 400
    and a detail string mentioning the seed-in-DB workaround."""
    resp = await owu_client.post(
        "/api/v1/auths/add",
        json={
            "name": "Role Guard Test",
            "email": _disposable_email(),
            "password": "RoleGuard!2026",
            "role": "admin",
        },
    )
    assert resp.status_code == 400, (
        f"Expected 400 for role=admin, got {resp.status_code}: {resp.text[:300]}"
    )
    body = resp.json()
    detail = str(body.get("detail", ""))
    assert "Role not allowed" in detail, f"detail should be the guard rejection: {detail!r}"
    assert "add_user" in detail, f"detail should tag the action: {detail!r}"


async def test_add_user_with_user_role_returns_200(
    owu_client: httpx.AsyncClient,
):
    """Sanity: legitimate role=user creation still works — we didn't
    break the only path operators actually use."""
    email = _disposable_email()
    resp = await owu_client.post(
        "/api/v1/auths/add",
        json={
            "name": "Role Guard Sanity",
            "email": email,
            "password": "RoleGuard!2026",
            "role": "user",
        },
    )
    assert resp.status_code == 200, (
        f"Expected 200 for role=user, got {resp.status_code}: {resp.text[:300]}"
    )
    created = resp.json()
    user_id = created.get("id")
    assert user_id, f"response missing user id: {created!r}"
    assert created.get("role") == "user", f"role drift: {created!r}"

    await _delete_user(owu_client, user_id)


async def test_update_user_to_admin_returns_400(
    owu_client: httpx.AsyncClient,
):
    """POST /users/{id}/update with role=admin must be rejected with 400
    even when the target user already exists with role=user."""
    email = _disposable_email()
    create_resp = await owu_client.post(
        "/api/v1/auths/add",
        json={
            "name": "Promote Target",
            "email": email,
            "password": "RoleGuard!2026",
            "role": "user",
        },
    )
    assert create_resp.status_code == 200, create_resp.text[:300]
    user_id = create_resp.json()["id"]

    try:
        resp = await owu_client.post(
            f"/api/v1/users/{user_id}/update",
            json={"role": "admin"},
        )
        assert resp.status_code == 400, (
            f"Expected 400 promoting to admin, got {resp.status_code}: {resp.text[:300]}"
        )
        detail = str(resp.json().get("detail", ""))
        assert "Role not allowed" in detail, f"detail should be the guard rejection: {detail!r}"
        assert "update_user" in detail, f"detail should tag the action: {detail!r}"
    finally:
        await _delete_user(owu_client, user_id)


async def test_update_user_other_fields_still_works(
    owu_client: httpx.AsyncClient,
):
    """Sanity: updates that don't touch role (or set role=user) must
    still succeed — the guard only blocks the admin elevation."""
    email = _disposable_email()
    create_resp = await owu_client.post(
        "/api/v1/auths/add",
        json={
            "name": "Update Target",
            "email": email,
            "password": "RoleGuard!2026",
            "role": "user",
        },
    )
    assert create_resp.status_code == 200, create_resp.text[:300]
    user_id = create_resp.json()["id"]

    try:
        resp = await owu_client.post(
            f"/api/v1/users/{user_id}/update",
            json={"name": "Renamed Target"},
        )
        assert resp.status_code == 200, (
            f"Expected 200 renaming user, got {resp.status_code}: {resp.text[:300]}"
        )

        resp = await owu_client.post(
            f"/api/v1/users/{user_id}/update",
            json={"role": "user"},
        )
        assert resp.status_code == 200, (
            f"Expected 200 keeping role=user, got {resp.status_code}: {resp.text[:300]}"
        )
    finally:
        await _delete_user(owu_client, user_id)
