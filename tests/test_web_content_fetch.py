"""Web quality F2 — page content fetch: SSRF guard, extraction, cache.

Pins the security matrix from docs/plans/plan_web_search_quality.md §F2.3:
scheme allowlist, public-IP DNS check, re-validated redirects (max 2),
content-type gate, char cap, and the per-URL TTL cache.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.utils import web_content_fetch as wcf
from src.utils.web_search_cache import cache_clear


@pytest.fixture(autouse=True)
def _clean_cache():
    cache_clear()
    yield
    cache_clear()


def _resp(status=200, body=b"<p>hello world</p>", ctype="text/html", location=""):
    headers = {"content-type": ctype}
    if location:
        headers["location"] = location
    return SimpleNamespace(status_code=status, headers=headers, body=body, final_url="")


def _public_dns():
    return patch.object(wcf, "_resolve_ips", AsyncMock(return_value=["93.184.216.34"]))


def test_extract_strips_script_style_and_tags() -> None:
    html = (
        "<html><head><title>t</title></head><body>"
        "<script>evil()</script><style>.a{}</style><nav>menu</nav>"
        "<h1>Temurin 25</h1><p>Latest release is 25.0.1&nbsp;LTS.</p>"
        "</body></html>"
    )
    out = wcf.extract_main_text(html, 3000)
    assert "evil" not in out and "menu" not in out and "<" not in out
    assert "Temurin 25" in out
    assert "Latest release is 25.0.1 LTS." in out


def test_extract_caps_length_at_word_boundary() -> None:
    html = "<p>" + "word " * 2000 + "</p>"
    out = wcf.extract_main_text(html, 100)
    assert len(out) <= 102
    assert out.endswith("…")


@pytest.mark.asyncio
async def test_guard_rejects_non_http_scheme() -> None:
    assert await wcf.is_public_http_url("ftp://example.org/x") is False
    assert await wcf.is_public_http_url("file:///etc/passwd") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("ip", ["127.0.0.1", "192.168.0.104", "10.0.0.5", "169.254.1.1", "::1"])
async def test_guard_rejects_private_resolutions(ip: str) -> None:
    with patch.object(wcf, "_resolve_ips", AsyncMock(return_value=[ip])):
        assert await wcf.is_public_http_url("https://evil.example/x") is False


@pytest.mark.asyncio
async def test_guard_accepts_public_resolution() -> None:
    with _public_dns():
        assert await wcf.is_public_http_url("https://adoptium.net/releases") is True


@pytest.mark.asyncio
async def test_guard_rejects_dns_failure() -> None:
    with patch.object(wcf, "_resolve_ips", AsyncMock(side_effect=OSError("nx"))):
        assert await wcf.is_public_http_url("https://nx.example/") is False


@pytest.mark.asyncio
async def test_fetch_follows_validated_redirect() -> None:
    get = AsyncMock(
        side_effect=[
            _resp(status=301, location="https://adoptium.net/temurin/releases/"),
            _resp(body=b"<p>Temurin 25.0.1</p>"),
        ]
    )
    with _public_dns(), patch.object(wcf._client, "get", get):
        out = await wcf._fetch_one("https://adoptium.net/releases", max_chars=500, timeout=5.0)
    assert out == "Temurin 25.0.1"
    assert get.await_count == 2


@pytest.mark.asyncio
async def test_fetch_rejects_redirect_to_private_target() -> None:
    async def _resolver(host: str):
        return ["93.184.216.34"] if host == "adoptium.net" else ["127.0.0.1"]

    get = AsyncMock(return_value=_resp(status=302, location="http://internal.lan/admin"))
    with (
        patch.object(wcf, "_resolve_ips", AsyncMock(side_effect=_resolver)),
        patch.object(wcf._client, "get", get),
    ):
        out = await wcf._fetch_one("https://adoptium.net/x", max_chars=500, timeout=5.0)
    assert out is None
    assert get.await_count == 1


@pytest.mark.asyncio
async def test_fetch_gives_up_after_redirect_limit() -> None:
    get = AsyncMock(return_value=_resp(status=302, location="https://adoptium.net/loop"))
    with _public_dns(), patch.object(wcf._client, "get", get):
        out = await wcf._fetch_one("https://adoptium.net/a", max_chars=500, timeout=5.0)
    assert out is None
    assert get.await_count == wcf._MAX_REDIRECTS + 1


@pytest.mark.asyncio
async def test_fetch_skips_non_textual_content() -> None:
    get = AsyncMock(return_value=_resp(ctype="application/pdf", body=b"%PDF"))
    with _public_dns(), patch.object(wcf._client, "get", get):
        out = await wcf._fetch_one("https://adoptium.net/a.pdf", max_chars=500, timeout=5.0)
    assert out is None


@pytest.mark.asyncio
async def test_fetch_page_texts_caches_per_url() -> None:
    get = AsyncMock(return_value=_resp(body=b"<p>cached body</p>"))
    with _public_dns(), patch.object(wcf._client, "get", get):
        first = await wcf.fetch_page_texts(["https://adoptium.net/r"], max_chars=500, timeout=5.0)
        second = await wcf.fetch_page_texts(["https://adoptium.net/r"], max_chars=500, timeout=5.0)
    assert first == second == [("https://adoptium.net/r", "cached body")]
    assert get.await_count == 1


@pytest.mark.asyncio
async def test_fetch_page_texts_drops_failures_keeps_successes() -> None:
    async def _get(url, **kwargs):
        if "dead" in url:
            raise RuntimeError("boom")
        return _resp(body=b"<p>alive</p>")

    with _public_dns(), patch.object(wcf._client, "get", AsyncMock(side_effect=_get)):
        pages = await wcf.fetch_page_texts(
            ["https://adoptium.net/dead", "https://adoptium.net/ok"],
            max_chars=500,
            timeout=5.0,
        )
    assert pages == [("https://adoptium.net/ok", "alive")]
