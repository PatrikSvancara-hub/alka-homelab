"""F5 regression tests — safe URL-derived client name + shutdown logging.

``_derive_name`` used to copy the whole netloc into the logger name, so a
base_url like ``https://user:secret@host/`` leaked userinfo into every
``http.<name>`` log record. Shutdown logging used to include ``str(exc)``,
which can carry the failing URL. Both must now stay secret-free.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from src.core.api import http_api_client as hac
from src.core.api.http_api_client import HttpApiClient, close_all_http_clients

SENTINEL = "SENTINEL-s3cr3t-8f2a"


@pytest.fixture(autouse=True)
def _isolate_registry():
    """The shutdown registry is process-global — start empty, restore after."""
    saved = set(hac._SHUTDOWN_REGISTRY)
    hac._SHUTDOWN_REGISTRY.clear()
    yield
    hac._SHUTDOWN_REGISTRY.clear()
    hac._SHUTDOWN_REGISTRY.update(saved)


def test_derive_name_omits_userinfo_path_query_and_fragment() -> None:
    name = HttpApiClient._derive_name("https://user:secret@example.com:8443/x?q=token#frag")
    assert name == "https://example.com:8443"
    for leak in ("user", "secret", "q=token", "#frag", "/x"):
        assert leak not in name


def test_derive_name_handles_schemeless_authority() -> None:
    assert HttpApiClient._derive_name("localhost:8080/api/v1") == "localhost:8080"
    name = HttpApiClient._derive_name(f"user:{SENTINEL}@internal:9/db")
    assert name == "internal:9"
    assert SENTINEL not in name


def test_derive_name_handles_ipv6_and_port() -> None:
    assert HttpApiClient._derive_name("http://[::1]:8001/v1") == "http://[::1]:8001"
    assert HttpApiClient._derive_name("http://[::1]/v1") == "http://[::1]"


def test_derive_name_invalid_url_uses_safe_fallback() -> None:
    for bad in (None, "", "http://", "https://example.com:99999/x", "not a url", "https://[bad"):
        assert HttpApiClient._derive_name(bad) == "ad-hoc"


def test_derive_name_rejects_malformed_percent_encoding() -> None:
    for bad in ("https://%/x", "https://exa%ZZmple.com/x", "https://bad%host/x", "https://%41/x"):
        assert HttpApiClient._derive_name(bad) == "ad-hoc"
    assert HttpApiClient._derive_name("http://[fe80::1%25eth0]/x") == "http://[fe80::1%25eth0]"


def test_derive_name_scheme_detection_is_anchored_not_substring() -> None:
    assert (
        HttpApiClient._derive_name("example.com/api?next=https://other.example/x") == "example.com"
    )
    assert HttpApiClient._derive_name("example.com/redirect//weird") == "example.com"
    assert HttpApiClient._derive_name("//example.com/x") == "example.com"
    assert HttpApiClient._derive_name("localhost:8080/api") == "localhost:8080"


def test_explicit_client_name_is_preserved() -> None:
    client = HttpApiClient(base_url=f"https://user:{SENTINEL}@example.com/", name="owu-retrieval")
    assert client._name == "owu-retrieval"
    assert client._logger.name == "http.owu-retrieval"


async def test_shutdown_logs_exception_type_without_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = HttpApiClient(base_url=f"https://user:{SENTINEL}@leak.example/", name="leaky")

    async def _boom() -> None:
        raise RuntimeError(f"socket died talking to user:{SENTINEL}@leak.example")

    client.close = _boom

    with caplog.at_level(logging.WARNING, logger="http"):
        await close_all_http_clients()

    assert "RuntimeError" in caplog.text
    assert "leaky" in caplog.text
    assert SENTINEL not in caplog.text
    for record in caplog.records:
        assert SENTINEL not in record.getMessage()
        assert record.exc_info is None


async def test_shutdown_continues_after_close_failure() -> None:
    closed: list[str] = []
    bad = HttpApiClient(name="bad")
    good = HttpApiClient(name="good")

    async def _boom() -> None:
        raise ValueError("injected close failure")

    async def _ok() -> None:
        closed.append("good")

    bad.close = _boom
    good.close = _ok

    await close_all_http_clients()

    assert closed == ["good"]
    assert not hac._SHUTDOWN_REGISTRY


async def test_shutdown_is_idempotent() -> None:
    untouched = HttpApiClient(name="never-opened")
    opened = HttpApiClient(base_url="http://localhost:1", name="opened")
    client: Any = opened._ensure_client()
    assert client is not None

    await close_all_http_clients()
    assert opened._client is None
    assert untouched not in hac._SHUTDOWN_REGISTRY
    assert not hac._SHUTDOWN_REGISTRY

    await close_all_http_clients()
    assert not hac._SHUTDOWN_REGISTRY
