"""K15 request correlation tests — isolated app, no backend touched."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from install_helper import attest_model_dir
from mlx_gateway.app import create_app
from mlx_gateway.config import Config, Model
from mlx_gateway.request_context import (
    REQUEST_ID_HEADER,
    sanitize_inbound,
)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    path = tmp_path / "M"
    path.mkdir()
    (path / "config.json").write_text("{}")
    attest_model_dir(path, "org/M", "a" * 40)
    return Config(
        host="127.0.0.1",
        port=1235,
        backend_host="127.0.0.1",
        backend_port=11234,
        backend_binary=tmp_path / "binary",
        model_dir=tmp_path,
        backend_log=tmp_path / "backend.log",
        max_waiting=8,
        queue_timeout_s=5,
        load_timeout_s=5,
        request_timeout_s=5,
        max_body_bytes=1024 * 1024,
        models={
            "M": Model(
                alias="M",
                backend_id="org/M",
                path=path,
                hf_id="org/M",
                revision="a" * 40,
                context=8192,
            )
        },
    )


def test_sanitize_inbound() -> None:
    assert sanitize_inbound("good-id_12345678") == "good-id_12345678"
    assert sanitize_inbound("short") != "short"  # <8 chars → fresh
    assert sanitize_inbound(None) not in ("", None)
    assert sanitize_inbound("bad\nheader value!") != "bad\nheader value!"


@pytest.mark.asyncio
async def test_health_response_carries_request_id(config: Config) -> None:
    app = create_app(config, manage_backend=False)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://g") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    rid = resp.headers.get(REQUEST_ID_HEADER)
    assert rid and len(rid) >= 8


@pytest.mark.asyncio
async def test_upstream_id_is_reused(config: Config) -> None:
    app = create_app(config, manage_backend=False)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://g") as client:
        resp = await client.get("/health", headers={REQUEST_ID_HEADER: "caddy-req-000001"})
    assert resp.headers[REQUEST_ID_HEADER] == "caddy-req-000001"


@pytest.mark.asyncio
async def test_spoofed_claimed_ip_flagged_not_identity(
    config: Config, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(config, manage_backend=False)
    transport = ASGITransport(app=app)
    with caplog.at_level("INFO", logger="mlx.gateway.access"):
        async with AsyncClient(transport=transport, base_url="http://g") as client:
            await client.get(
                "/health",
                headers={"X-Forwarded-For": "1.2.3.4", "Cf-Connecting-Ip": "5.6.7.8"},
            )
    lines = [r.getMessage() for r in caplog.records if "access" in r.getMessage()]
    assert lines
    line = lines[-1]
    assert "claimed-ip-unverified" in line
    # header VALUES must never reach the log
    assert "1.2.3.4" not in line and "5.6.7.8" not in line
    assert "rid=" in line and "peer=" in line


@pytest.mark.asyncio
async def test_gateway_error_response_has_request_id_header(
    config: Config,
) -> None:
    app = create_app(config, manage_backend=False)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://g") as client:
        resp = await client.post(
            "/v1/chat/completions",
            json={"model": "M", "messages": []},
        )
    assert resp.status_code in (400, 401, 422, 503)
    assert REQUEST_ID_HEADER in resp.headers
