"""F1 hardening tests — peer-trust boundary, startup posture, container flags.

Pins the trust decisions documented in ``documentations/AUTH_HEADER_TRUST.md``:
the peer check (raw TCP peer vs the resolved allowlist) decides the
``X-OpenWebUI-User-Id`` gate; ``X-Forwarded-For`` never influences it; DNS
failure and a missing client fail closed; the container pins uvicorn to
``--no-proxy-headers`` so ``client.host`` stays the transport peer.
"""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from src.services.api import auth as auth_mod
from src.services.api.api_key_auth import OWU_BEARER_STATE_KEY
from src.services.api.auth import (
    _is_trusted_internal_peer,
    peer_trust_startup_warnings,
    require_auth,
)

ROOT = Path(__file__).resolve().parents[2]

OWU_IP = "172.20.0.7"
CADDY_IP = "172.20.0.3"
GATEWAY_IP = "172.20.0.1"
FAKE_UUID = "11111111-2222-3333-4444-555555555555"


def _request(client_host: str | None, headers: dict[str, str] | None = None) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope: dict[str, Any] = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "path": "/admin/cache-status",
        "raw_path": b"/admin/cache-status",
        "root_path": "",
        "scheme": "http",
        "query_string": b"",
        "server": ("test", 8000),
        "client": (client_host, 55_555) if client_host is not None else None,
        "headers": raw,
        "state": {},
    }
    return Request(scope)


def _fake_dns(mapping: dict[str, list[str]]):
    def fake(host: str, port: object, *args: object, **kwargs: object):
        try:
            ips = mapping[host]
        except KeyError:
            raise socket.gaierror(f"no such host: {host}") from None
        return [(2, 1, 6, "", (ip, 0)) for ip in ips]

    return fake


@pytest.fixture(autouse=True)
def _clean_dns_cache():
    auth_mod._PEER_DNS_CACHE.clear()
    yield
    auth_mod._PEER_DNS_CACHE.clear()


def _strict_mode(monkeypatch: pytest.MonkeyPatch, hosts: list[str] | None = None) -> None:
    monkeypatch.setattr(auth_mod.settings, "alka_strict_peer_check", True)
    monkeypatch.setattr(
        auth_mod.settings, "alka_trusted_internal_hosts", ["open-webui"] if hosts is None else hosts
    )
    monkeypatch.setattr(auth_mod.socket, "getaddrinfo", _fake_dns({"open-webui": [OWU_IP]}))


def test_strict_peer_accepts_only_resolved_trusted_host(monkeypatch: pytest.MonkeyPatch) -> None:
    _strict_mode(monkeypatch)
    assert _is_trusted_internal_peer(_request(OWU_IP)) is True
    assert _is_trusted_internal_peer(_request("172.20.0.99")) is False


def test_strict_peer_rejects_caddy_and_unrelated_private_peer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _strict_mode(monkeypatch)
    assert _is_trusted_internal_peer(_request(CADDY_IP)) is False
    assert _is_trusted_internal_peer(_request("192.168.1.50")) is False
    assert _is_trusted_internal_peer(_request("127.0.0.1")) is False


def test_peer_check_ignores_forwarded_for_header(monkeypatch: pytest.MonkeyPatch) -> None:
    _strict_mode(monkeypatch)
    assert (
        _is_trusted_internal_peer(
            _request(GATEWAY_IP, {"X-Forwarded-For": OWU_IP}),
        )
        is False
    )
    assert (
        _is_trusted_internal_peer(
            _request(OWU_IP, {"X-Forwarded-For": CADDY_IP}),
        )
        is True
    )


def test_dns_failure_and_missing_client_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_mod.settings, "alka_strict_peer_check", True)
    monkeypatch.setattr(auth_mod.settings, "alka_trusted_internal_hosts", ["open-webui"])

    def _dead_dns(host: str, port: object, *args: object, **kwargs: object):
        raise socket.gaierror("DNS down")

    monkeypatch.setattr(auth_mod.socket, "getaddrinfo", _dead_dns)
    assert _is_trusted_internal_peer(_request(OWU_IP)) is False
    assert _request(None).client is None
    assert _is_trusted_internal_peer(_request(None)) is False
    monkeypatch.setattr(auth_mod.settings, "alka_trusted_internal_hosts", [])
    assert _is_trusted_internal_peer(_request(OWU_IP)) is False


async def test_trusted_header_path_stashes_personal_bearer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _strict_mode(monkeypatch)
    seen: dict[str, str] = {}

    async def fake_get_for_user(user_id: str) -> str:
        seen["user_id"] = user_id
        return "sk-fake-personal-key"

    monkeypatch.setattr(auth_mod._USER_KEY_RESOLVER, "get_for_user", fake_get_for_user)

    req = _request(OWU_IP, {"X-OpenWebUI-User-Id": FAKE_UUID})
    identity = await require_auth(req)

    assert identity == FAKE_UUID
    assert seen["user_id"] == FAKE_UUID
    assert getattr(req.state, OWU_BEARER_STATE_KEY) == "sk-fake-personal-key"


async def test_untrusted_header_does_not_call_user_key_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _strict_mode(monkeypatch)

    async def _forbidden(user_id: str) -> str:
        raise AssertionError("resolver must not run for an untrusted peer")

    monkeypatch.setattr(auth_mod._USER_KEY_RESOLVER, "get_for_user", _forbidden)

    req = _request(GATEWAY_IP, {"X-OpenWebUI-User-Id": FAKE_UUID})
    with pytest.raises(HTTPException) as exc_info:
        await require_auth(req)
    assert exc_info.value.status_code == 401

    async def _forbidden2(user_id: str) -> str:
        raise AssertionError("resolver must not run for a malformed UUID")

    monkeypatch.setattr(auth_mod._USER_KEY_RESOLVER, "get_for_user", _forbidden2)
    req_bad = _request(OWU_IP, {"X-OpenWebUI-User-Id": "not-a-uuid"})
    with pytest.raises(HTTPException) as exc_info2:
        await require_auth(req_bad)
    assert exc_info2.value.status_code == 401


def test_permissive_peer_mode_emits_startup_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_dns(*args: object, **kwargs: object):
        raise AssertionError("startup posture must not perform DNS lookups")

    monkeypatch.setattr(auth_mod.socket, "getaddrinfo", _no_dns)

    monkeypatch.setattr(auth_mod.settings, "alka_strict_peer_check", False)
    warnings = peer_trust_startup_warnings()
    assert len(warnings) == 1
    assert "strict" in warnings[0]

    monkeypatch.setattr(auth_mod.settings, "alka_strict_peer_check", True)
    monkeypatch.setattr(auth_mod.settings, "alka_trusted_internal_hosts", [])
    warnings = peer_trust_startup_warnings()
    assert len(warnings) == 1
    assert "empty" in warnings[0]

    monkeypatch.setattr(auth_mod.settings, "alka_trusted_internal_hosts", ["open-webui"])
    assert peer_trust_startup_warnings() == []


def test_container_disables_uvicorn_proxy_headers() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    command = next(line for line in dockerfile.splitlines() if line.startswith("CMD "))
    assert "--no-proxy-headers" in command
    assert command.index("uvicorn") < command.index("--no-proxy-headers")
