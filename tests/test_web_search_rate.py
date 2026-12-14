"""P6 — shared sliding-window limiter + proxy route 429 (plan P6, B6).

Two layers pinned: the extracted helper (identical semantics to the MCP
F3 original) and the OWU proxy route enforcing it per client IP with a
predictable 429 — ``_internal_network_only`` gates the network but never
the frequency.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.controllers import web_proxy_controller as ctrl
from src.core.config import settings
from src.services.api.dependencies import get_searxng_proxy_service
from src.utils import web_search_rate
from src.utils.web_search_rate import reset_rate_state, sliding_window_ok


@pytest.fixture(autouse=True)
def _clean_windows():
    reset_rate_state()
    yield
    reset_rate_state()


def test_limit_enforced_and_calls_recorded_only_when_allowed() -> None:
    assert [sliding_window_ok("b", "u", 3) for _ in range(4)] == [True, True, True, False]


def test_identities_are_isolated() -> None:
    assert sliding_window_ok("b", "u1", 1) is True
    assert sliding_window_ok("b", "u2", 1) is True
    assert sliding_window_ok("b", "u1", 1) is False


def test_buckets_are_isolated() -> None:
    assert sliding_window_ok("mcp_web_search", "u", 1) is True
    assert sliding_window_ok("searxng_proxy", "u", 1) is True
    assert sliding_window_ok("mcp_web_search", "u", 1) is False


def test_limit_zero_or_negative_disables() -> None:
    assert all(sliding_window_ok("b", "u", 0) for _ in range(5))
    assert all(sliding_window_ok("b", "u", -1) for _ in range(5))


def test_window_expiry_frees_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    times = iter([100.0, 100.0, 161.0])
    monkeypatch.setattr(web_search_rate.time, "monotonic", lambda: next(times))

    assert sliding_window_ok("b", "u", 1) is True
    assert sliding_window_ok("b", "u", 1) is False
    assert sliding_window_ok("b", "u", 1) is True


class _StubService:
    async def search_from_query(self, **_kwargs: object) -> dict:
        return {
            "query": "x",
            "number_of_results": 0,
            "results": [],
            "answers": [],
            "corrections": [],
            "infoboxes": [],
            "suggestions": [],
            "unresponsive_engines": [],
        }


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(settings, "web_searxng_proxy_rate_limit_per_min", 3)
    app = FastAPI()
    app.include_router(ctrl.router)
    app.dependency_overrides[ctrl._internal_network_only] = lambda: None
    app.dependency_overrides[get_searxng_proxy_service] = _StubService
    return TestClient(app)


def test_route_returns_429_after_cap(client: TestClient) -> None:
    codes = [client.get("/search?q=x").status_code for _ in range(4)]

    assert codes == [200, 200, 200, 429]


def test_route_limit_zero_disables_cap(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "web_searxng_proxy_rate_limit_per_min", 0)

    codes = [client.get("/search?q=x").status_code for _ in range(5)]

    assert codes == [200] * 5
