"""Coverage for URL reachability, redirect safety, and verdict caching."""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from src.core.url_guard import validate_urls


class _StubTransport(httpx.AsyncBaseTransport):
    """Routes HEAD/GET to a per-host handler so tests can simulate
    reachability, redirects, and failures without touching the network.
    Records every request so SSRF tests can prove a blocked hop is never
    actually connected to."""

    def __init__(self, routes: dict[str, httpx.Response]) -> None:
        self._routes = routes
        self.requests: list[httpx.Request] = []

    async def handle_async_request(
        self,
        request: httpx.Request,
    ) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host.lower()
        if host in self._routes:
            value = self._routes[host]
            if isinstance(value, Exception):
                raise value
            return value
        raise httpx.ConnectError("no route", request=request)


@pytest.fixture
def patch_client(monkeypatch: pytest.MonkeyPatch):
    """Replace ``httpx.AsyncClient`` so ``validate_urls`` uses a stub
    transport, and stub the resolver so no test touches real DNS.
    The fixture returns a setter the test can call with the
    desired host → response routes (and optionally host → DNS answers;
    default is one public address for every host).

    The module-level ``_url_probe`` (in ``src/core/url_guard.py``)
    caches its underlying ``httpx.AsyncClient`` lazily on first
    request. To make each test see a fresh client built under THIS
    test's patched ``__init__`` (instead of a stale instance created
    in an earlier test), the fixture drops the cached client up
    front.
    """

    routes: dict[str, httpx.Response] = {}
    dns: dict[str, list[str]] = {}
    last_transport: list[_StubTransport] = []

    real_init = httpx.AsyncClient.__init__

    def _patched_init(self: httpx.AsyncClient, **kwargs):
        transport = _StubTransport(routes)
        kwargs["transport"] = transport
        last_transport.append(transport)
        real_init(self, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", _patched_init)

    async def _fake_resolve(host: str, port: int = 80):
        import ipaddress

        return [ipaddress.ip_address(ip) for ip in dns.get(host, ["93.184.216.34"])]

    monkeypatch.setattr("src.core.url_guard._resolve_ips", _fake_resolve)

    from src.core.url_guard import _url_probe, _verdict_cache

    _url_probe._client = None
    _verdict_cache.clear()

    def _set(
        new_routes: dict[str, httpx.Response],
        new_dns: dict[str, list[str]] | None = None,
    ) -> None:
        routes.clear()
        routes.update(new_routes)
        dns.clear()
        dns.update(new_dns or {})

    _set.transport_requests = lambda: last_transport[-1].requests if last_transport else []
    return _set


@pytest.mark.asyncio
async def test_validate_urls_accepts_reachable_same_host(patch_client) -> None:
    patch_client(
        {
            "example.com": httpx.Response(200),
        }
    )
    survivors = await validate_urls(["https://example.com/path"])
    assert "https://example.com/path" in survivors


@pytest.mark.asyncio
async def test_validate_urls_rejects_unreachable(patch_client) -> None:
    patch_client({})
    survivors = await validate_urls(["https://gybeam.cz"])
    assert survivors == set()


@pytest.mark.asyncio
async def test_validate_urls_rejects_cross_domain_redirect(
    patch_client,
) -> None:
    """A typo-squat redirect (``gybeam.cz → parkingcrew.net``) must fail
    validation — the final host does not match the claimed source."""
    patch_client(
        {
            "gybeam.cz": httpx.Response(
                301,
                headers={"Location": "https://parkingcrew.net/whatever"},
            ),
            "parkingcrew.net": httpx.Response(200),
        }
    )
    survivors = await validate_urls(["https://gybeam.cz"])
    assert survivors == set()


@pytest.mark.asyncio
async def test_validate_urls_accepts_subdomain_redirect(patch_client) -> None:
    """``gymbeam.cz`` redirecting to ``www.gymbeam.cz`` is the same site."""
    patch_client(
        {
            "gymbeam.cz": httpx.Response(
                301,
                headers={"Location": "https://www.gymbeam.cz/"},
            ),
            "www.gymbeam.cz": httpx.Response(200),
        }
    )
    survivors = await validate_urls(["https://gymbeam.cz"])
    assert "https://gymbeam.cz" in survivors


@pytest.mark.asyncio
async def test_validate_urls_empty_input() -> None:
    assert await validate_urls([]) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1:8000/health",
        "http://10.1.2.3/",
        "http://172.16.0.9/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[fc00::1]/",
    ],
)
async def test_internal_ip_literals_rejected_before_any_connection(
    patch_client, target: str
) -> None:
    patch_client({})
    survivors = await validate_urls([target])

    assert survivors == set()
    assert patch_client.transport_requests() == []


@pytest.mark.asyncio
async def test_domain_resolving_to_metadata_ip_rejected(patch_client) -> None:
    patch_client({}, {"evil.example.com": ["169.254.169.254"]})

    survivors = await validate_urls(["http://evil.example.com/"])

    assert survivors == set()
    assert patch_client.transport_requests() == []


@pytest.mark.asyncio
async def test_redirect_to_loopback_never_connected(patch_client) -> None:
    patch_client(
        {
            "attacker.example.com": httpx.Response(
                302, headers={"Location": "http://127.0.0.1:8000/admin"}
            ),
            "127.0.0.1": httpx.Response(200),
        }
    )

    survivors = await validate_urls(["http://attacker.example.com/"])

    assert survivors == set()
    hosts = [r.url.host for r in patch_client.transport_requests()]
    assert hosts == ["attacker.example.com"]


@pytest.mark.asyncio
async def test_dns_rebind_flip_after_response_rejected(
    patch_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ipaddress

    responses = [
        [ipaddress.ip_address("93.184.216.34")],
        [ipaddress.ip_address("127.0.0.1")],
    ]

    async def flipping_resolve(host: str, port: int = 80):
        return responses.pop(0) if responses else [ipaddress.ip_address("127.0.0.1")]

    patch_client({"evil.test": httpx.Response(200)})
    monkeypatch.setattr("src.core.url_guard._resolve_ips", flipping_resolve)

    survivors = await validate_urls(["http://evil.test/"])

    assert survivors == set()


@pytest.mark.asyncio
async def test_oversized_terminal_response_rejected(patch_client) -> None:
    patch_client({"big.test": httpx.Response(200, headers={"Content-Length": "999000000"})})

    survivors = await validate_urls(["http://big.test/"])

    assert survivors == set()


@pytest.mark.asyncio
async def test_redirect_chain_beyond_cap_rejected(patch_client) -> None:
    patch_client({"loop.test": httpx.Response(301, headers={"Location": "https://loop.test"})})

    survivors = await validate_urls(["http://loop.test"])

    assert survivors == set()
    assert len(patch_client.transport_requests()) == 6


@pytest.mark.asyncio
async def test_public_ip_literal_host_accepted(patch_client) -> None:
    patch_client({"8.8.8.8": httpx.Response(200)})

    survivors = await validate_urls(["http://8.8.8.8/page"])

    assert survivors == {"http://8.8.8.8/page"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malformed",
    ["http://bad.test:99999/", "http://bad.test:abc/", "http://127.0.0.1:99999/"],
)
async def test_malformed_port_rejected_without_raising(patch_client, malformed) -> None:
    patch_client({})

    survivors = await validate_urls([malformed])

    assert survivors == set()
    assert patch_client.transport_requests() == []


@pytest.mark.asyncio
async def test_mixed_batch_malformed_url_does_not_poison_batch(patch_client) -> None:
    patch_client({"ok.test": httpx.Response(200)})

    survivors = await validate_urls(["http://bad.test:99999/", "http://ok.test/"])

    assert survivors == {"http://ok.test"}


@pytest.mark.asyncio
async def test_guard_never_break_not_triggered_by_malformed_url(patch_client) -> None:
    """P5-f1 invariant: raw passthrough is reserved for real guard-system
    failures — a malformed URL must yield an authoritative verdict."""
    from src.services.web.searxng_proxy import _apply_url_guard

    patch_client({"ok.test": httpx.Response(200)})
    snippets = [
        {"url": "http://bad.test:99999/", "title": "poison"},
        {"url": "http://ok.test/page", "title": "fine"},
    ]

    accepted, guard_failed = await _apply_url_guard(snippets, timeout=3.0)

    assert guard_failed is False
    assert [s["url"] for s in accepted] == ["http://ok.test/page"]


@pytest.mark.asyncio
async def test_glibc_short_form_loopback_rejected(patch_client) -> None:
    """glibc getaddrinfo('127.1') resolves to 127.0.0.1 — the SSRF gate
    must reject it before any connection, like any other loopback answer."""
    patch_client({}, {"127.1": ["127.0.0.1"]})

    survivors = await validate_urls(["http://127.1/"])

    assert survivors == set()
    assert patch_client.transport_requests() == []


def _cache():
    from src.core.url_guard import _verdict_cache

    return _verdict_cache


@pytest.mark.asyncio
async def test_positive_verdict_cached_zero_io(patch_client, monkeypatch) -> None:
    monkeypatch.setattr(
        "src.core.config.settings.web_searxng_proxy_url_guard_cache_ttl_positive_s",
        600.0,
    )
    patch_client({"ok.test": httpx.Response(200)})

    first = await validate_urls(["http://ok.test/page"])
    requests_after_first = len(patch_client.transport_requests())
    second = await validate_urls(["http://ok.test/page"])

    assert first == second == {"http://ok.test/page"}
    assert len(patch_client.transport_requests()) == requests_after_first
    assert _cache().hits_positive == 1
    assert _cache().hits_negative == 0


@pytest.mark.asyncio
async def test_negative_verdict_cached_zero_io(patch_client) -> None:
    patch_client({})

    await validate_urls(["http://10.1.2.3/"])
    await validate_urls(["http://10.1.2.3/"])

    assert patch_client.transport_requests() == []
    assert _cache().hits_negative == 1


@pytest.mark.asyncio
async def test_expired_entry_reprobes(patch_client, monkeypatch) -> None:
    monkeypatch.setattr(
        "src.core.config.settings.web_searxng_proxy_url_guard_cache_ttl_positive_s",
        0.01,
    )
    patch_client({"ok.test": httpx.Response(200)})

    await validate_urls(["http://ok.test/"])
    first_count = len(patch_client.transport_requests())
    await asyncio.sleep(0.05)
    await validate_urls(["http://ok.test/"])

    assert len(patch_client.transport_requests()) > first_count
    assert _cache().expired == 1


@pytest.mark.asyncio
async def test_ttl_zero_disables_that_polarity(patch_client, monkeypatch) -> None:
    monkeypatch.setattr(
        "src.core.config.settings.web_searxng_proxy_url_guard_cache_ttl_negative_s",
        0.0,
    )
    patch_client({})

    await validate_urls(["http://10.1.2.3/"])
    await validate_urls(["http://10.1.2.3/"])

    assert _cache().hits_negative == 0
    assert _cache().misses >= 2


@pytest.mark.asyncio
async def test_lru_eviction_bounds_cache(patch_client, monkeypatch) -> None:
    monkeypatch.setattr(
        "src.core.config.settings.web_searxng_proxy_url_guard_cache_max_entries",
        2,
    )
    patch_client({f"h{i}.test": httpx.Response(200) for i in range(3)})

    await validate_urls([f"http://h{i}.test/" for i in range(3)])

    assert len(_cache()._entries) <= 2
    assert "http://h0.test" not in _cache()._entries


@pytest.mark.asyncio
async def test_concurrent_same_url_consistent(patch_client) -> None:
    patch_client({"ok.test": httpx.Response(200)})

    results = await asyncio.gather(
        validate_urls(["http://ok.test/"]),
        validate_urls(["http://ok.test/"]),
    )

    assert all(r == {"http://ok.test"} for r in results)
    assert len(_cache()._entries) == 1


@pytest.mark.asyncio
async def test_crash_verdict_not_cached(patch_client) -> None:
    patch_client({})

    await validate_urls(["http://bad.test:99999/"])
    await validate_urls(["http://bad.test:99999/"])

    assert _cache()._entries == {}


@pytest.mark.asyncio
async def test_polarity_disabled_midlife_evicts_entry(patch_client, monkeypatch) -> None:
    """Entry cached while TTL>0 must not survive flipping that TTL to 0."""
    pos_ttl = "src.core.config.settings.web_searxng_proxy_url_guard_cache_ttl_positive_s"
    monkeypatch.setattr(pos_ttl, 600.0)
    patch_client({"ok.test": httpx.Response(200)})

    await validate_urls(["http://ok.test/"])
    assert len(_cache()._entries) == 1

    monkeypatch.setattr(pos_ttl, 0.0)
    await validate_urls(["http://ok.test/"])

    assert _cache()._entries == {}
    assert _cache().hits_positive == 0


def _info_log(caplog) -> str:
    return "\n".join(
        r.getMessage()
        for r in caplog.records
        if r.name == "src.core.url_guard" and r.levelno == logging.INFO
    )


@pytest.mark.asyncio
async def test_spent_budget_rejects_before_any_request(patch_client, caplog) -> None:
    patch_client({"ok.test": httpx.Response(200)})
    with caplog.at_level(logging.INFO, logger="src.core.url_guard"):
        survivors = await validate_urls(["http://ok.test/"], budget=0.0)

    assert survivors == set()
    assert patch_client.transport_requests() == []
    assert "'budget'" in _info_log(caplog)


@pytest.mark.asyncio
async def test_timeout_reason_counted_in_batch_metrics(patch_client, caplog) -> None:
    patch_client({"slow.test": httpx.ConnectTimeout("stub slow")})
    with caplog.at_level(logging.INFO, logger="src.core.url_guard"):
        survivors = await validate_urls(["http://slow.test/"])

    assert survivors == set()
    assert "'timeout'" in _info_log(caplog)


@pytest.mark.asyncio
async def test_fetch_reason_counted_in_batch_metrics(patch_client, caplog) -> None:
    patch_client({})
    with caplog.at_level(logging.INFO, logger="src.core.url_guard"):
        await validate_urls(["http://gone.test/"])

    assert "'fetch'" in _info_log(caplog)


@pytest.mark.asyncio
async def test_oversized_body_without_honest_header_rejected(patch_client, caplog) -> None:
    big = httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 1))
    patch_client({"big.test": big})
    with caplog.at_level(logging.INFO, logger="src.core.url_guard"):
        survivors = await validate_urls(["http://big.test/"])

    assert survivors == set()
    assert "response too large" in _info_log(caplog)
    assert "'size'" in _info_log(caplog)


@pytest.mark.asyncio
async def test_batch_metrics_line_reports_all_counters(patch_client, caplog) -> None:
    patch_client({"ok.test": httpx.Response(200), "10.1.2.3": httpx.Response(200)})
    with caplog.at_level(logging.INFO, logger="src.core.url_guard"):
        survivors = await validate_urls(["http://ok.test/", "http://10.1.2.3/"])

    assert survivors == {"http://ok.test"}
    log = _info_log(caplog)
    assert "url_guard: batch urls=2 probed=2 survivors=1" in log
    assert "'ssrf'" in log
    assert "elapsed=" in log


@pytest.mark.asyncio
async def test_budget_reject_is_not_cached(patch_client) -> None:
    patch_client({"ok.test": httpx.Response(200)})

    assert await validate_urls(["http://ok.test/"], budget=0.0) == set()
    assert _cache()._entries == {}

    assert await validate_urls(["http://ok.test/"]) == {"http://ok.test"}


@pytest.mark.asyncio
async def test_near_spent_budget_not_clamped_into_timeout(patch_client) -> None:
    """< 250 ms left = budget verdict before send — a doomed request must
    not produce a cacheable network 'timeout' verdict (P11 audit Z2)."""
    patch_client({"ok.test": httpx.Response(200)})

    assert await validate_urls(["http://ok.test/"], budget=0.1) == set()
    assert patch_client.transport_requests() == []
    assert _cache()._entries == {}
