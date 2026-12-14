from __future__ import annotations

import os

import httpx
import pytest

PROD_HOSTNAME: str = os.environ.get("PROD_HOSTNAME", "")
PROD_BASE: str = f"https://{PROD_HOSTNAME}" if PROD_HOSTNAME else ""

requires_prod = pytest.mark.skipif(
    not PROD_HOSTNAME,
    reason="Set PROD_HOSTNAME to the deployment hostname to enable tunnel scope tests.",
)

BLOCKED_PATHS: list[tuple[str, str]] = [
    ("GET", "/ollama/api/tags"),
    ("GET", "/ollama/api/ps"),
    ("POST", "/ollama/api/generate"),
    ("GET", "/v1/models"),
    ("POST", "/v1/chat/completions"),
    ("GET", "/v1/embeddings"),
    ("POST", "/api/v1/translate/"),
    ("POST", "/api/v1/auths/signup"),
    ("POST", "/api/v1/auths/ldap"),
]

ALLOWED_PATHS: list[tuple[str, str, str]] = [
    ("GET", "/", "OWU root"),
    ("GET", "/api/version", "OWU version (anon)"),
    ("GET", "/api/config", "OWU config (anon)"),
    ("POST", "/api/v1/mcp", "MCP JSON-RPC"),
    ("POST", "/api/v1/auths/signin", "OWU signin (rate-limited)"),
]


@requires_prod
@pytest.mark.parametrize("method,path", BLOCKED_PATHS)
def test_blocked_path_returns_404_over_tunnel(method: str, path: str) -> None:
    """Caddy must return 404 for every path outside the operator's public
    allowlist when the request arrives over the tunnel."""
    with httpx.Client(timeout=10.0, follow_redirects=False) as client:
        response = client.request(method, f"{PROD_BASE}{path}")
    assert response.status_code == 404, (
        f"{method} {path}: expected 404 (tunnel-blocked), got "
        f"{response.status_code}. This means @blocked_on_tunnel is not "
        f"enforcing the path. Body: {response.text[:200]!r}"
    )


@requires_prod
@pytest.mark.parametrize("method,path,label", ALLOWED_PATHS)
def test_allowed_path_reaches_upstream(method: str, path: str, label: str) -> None:
    """The three public surfaces (OWU /, /v2/cli/*, /api/v1/mcp) must reach
    their upstream service. Any non-404 response proves Caddy didn't block."""
    with httpx.Client(timeout=10.0, follow_redirects=False) as client:
        response = client.request(method, f"{PROD_BASE}{path}")
    assert response.status_code != 404, (
        f"{method} {path} ({label}): unexpectedly blocked with 404. "
        f"This breaks the public surface. Body: {response.text[:200]!r}"
    )
