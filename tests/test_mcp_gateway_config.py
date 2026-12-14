"""Keep both shipped MCP connections in sync with the stack Caddy gate."""

import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
MCP_PATHS = {"alka": "/api/v1/mcp", "alka-web-search": "/api/v1/mcp/search"}


def test_stack_requires_homelab_header_for_both_mcp_routes() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8-sig")
    assert "HOMELAB_HEADER_VALUE: ${HOMELAB_HEADER_VALUE:?" in compose

    caddy = (ROOT / "caddy/Caddyfile.stack").read_text(encoding="utf-8")
    authorized = caddy.split("@mcp_authorized {", 1)[1].split("\n\t}", 1)[0]
    directives = [line.strip() for line in authorized.splitlines()]
    headers = [line for line in directives if line.startswith("header ")]
    assert headers == ['header X-Homelab "{$HOMELAB_HEADER_VALUE}"']
    for path in MCP_PATHS.values():
        assert f"path {path}" in directives


@pytest.mark.parametrize(
    "profile",
    ["lan", "prod", "openai", "openai.playwright"],
)
def test_opencode_profiles_send_both_mcp_credentials(profile: str) -> None:
    config = ROOT / "opencode" / f"opencode.{profile}.json"
    servers = json.loads(config.read_text(encoding="utf-8-sig"))["mcp"]["servers"]

    for name, path in MCP_PATHS.items():
        server = servers[name]
        assert urlsplit(server["url"]).path == path
        assert server["headers"] == {
            "Authorization": "Bearer {env:ALKA_API_KEY}",
            "X-Homelab": "{env:HOMELAB_HEADER_VALUE}",
        }
