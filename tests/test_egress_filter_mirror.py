"""Mirror test for the kernel egress filter (P12/C, #457).

Guards ``src/scripts/egress_filter.sh`` against drift, in the same spirit as
``test_searxng_engine_mirror.py`` guards the SearXNG engine list:

(a) the script's BLOCK sets must cover every address category the
    application-level SSRF gate (``url_guard._ip_is_public``) blocks — the
    kernel layer must never be narrower than the app layer,
(b) the allow-listed internal service ports must equal the service ports the
    stack templates configure (parsed from Compose and ``.env.example`` URLs),
(c) no allow entry may cover loopback/metadata/CGNAT, and the bridge gateway
    must stay rejected on every allow-listed port.

Purely static — no network, no nft execution.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path

import pytest

from src.core.url_guard import _EXTRA_BLOCKED_NETS

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "src" / "scripts" / "egress_filter.sh"
ENV_EXAMPLE = ROOT / ".env.example"
COMPOSE = ROOT / "docker-compose.yml"


def _var(name: str) -> str:
    match = re.search(rf"^{name}=\"([^\"]*)\"", SCRIPT.read_text(), re.MULTILINE)
    assert match, f"egress_filter.sh must define {name}= as a quoted string"
    return match.group(1)


def _v4nets() -> list[ipaddress.IPv4Network]:
    return [ipaddress.ip_network(x) for x in _var("BLOCK_V4").split()]


def _v6nets() -> list[ipaddress.IPv6Network]:
    return [ipaddress.ip_network(x) for x in _var("BLOCK_V6").split()]


def _allow_pairs() -> list[tuple[ipaddress.IPv4Network, int]]:
    pairs = []
    for raw in _var("ALLOW_PAIRS").split():
        subnet, port = raw.rsplit("/", 1)
        pairs.append((ipaddress.ip_network(subnet), int(port)))
    return pairs


def _env_url_port(key: str) -> int:
    match = re.search(
        rf"^{key}=.*?://[^/\s]*?:(\d+)",
        ENV_EXAMPLE.read_text(),
        re.MULTILINE,
    )
    assert match, f".env.example must define {key} with an explicit port"
    return int(match.group(1))


def _compose_postgres_port() -> int:
    """Read the internal PostgreSQL port from the Open WebUI connection URL."""
    match = re.search(
        r"^\s*- DATABASE_URL=postgresql://[^@\n]+@postgres:(\d+)/",
        COMPOSE.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert match, "Compose must define the internal PostgreSQL port in Open WebUI's URL"
    return int(match.group(1))


def test_script_is_valid_bash() -> None:
    assert SCRIPT.exists()
    import os
    import subprocess

    if os.name == "nt":
        pytest.skip("bash -n runs on Linux hosts/CI only")
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "address",
    [
        "10.1.2.3",
        "172.16.0.9",
        "192.168.1.1",
        "127.0.0.1",
        "0.0.0.0",
        "169.254.169.254",
        "100.64.0.1",
        "192.0.0.1",
        "198.18.0.1",
        "192.0.2.1",
        "198.51.100.1",
        "203.0.113.5",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "fc00::1",
        "fe80::1",
        "ff02::1",
        "100::1",
        "2001:db8::1",
        "2001:10::1",
        "2002:0601::1",
        "::ffff:7f00:1",
    ],
)
def test_kernel_blocks_every_app_category(address: str) -> None:
    ip = ipaddress.ip_address(address)
    nets = _v4nets() if ip.version == 4 else _v6nets()
    assert any(ip in net for net in nets), (
        f"egress_filter.sh must block {address} — url_guard._ip_is_public rejects it"
    )


def test_extra_blocked_nets_are_covered() -> None:
    nets = _v4nets()
    for net in _EXTRA_BLOCKED_NETS:
        assert any(net.subnet_of(outer) for outer in nets), (
            f"_EXTRA_BLOCKED_NETS entry {net} missing from kernel BLOCK_V4"
        )


def test_allow_pairs_match_service_ports() -> None:
    expected = {
        _compose_postgres_port(),
        _env_url_port("REDIS_URL"),
        _env_url_port("SEARXNG_URL"),
        _env_url_port("OPENWEBUI_URL"),
    }
    pairs = _allow_pairs()
    assert {port for _, port in pairs} == expected
    bridge = ipaddress.ip_network("172.20.0.0/16")
    assert all(net == bridge for net, _ in pairs), (
        "allow pairs must stay on the project bridge subnet"
    )


def test_allow_pairs_do_not_cover_internal_targets() -> None:
    forbidden = [
        ipaddress.ip_address("127.0.0.1"),
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("100.64.0.1"),
        ipaddress.ip_address("::1"),
    ]
    for net, _ in _allow_pairs():
        for ip in forbidden:
            if ip.version == net.version:
                assert ip not in net, f"allow pair {net} covers {ip}"


def test_gateway_is_rejected_on_allow_port_set_derivation() -> None:
    text = SCRIPT.read_text()
    assert f'GATEWAY="{_var("GATEWAY")}"' in text
    assert re.search(r'"ip daddr \$\{GATEWAY\} tcp dport \{ \$\{PAIR_PORTS\} \}', text), (
        "gateway reject must derive its port set from ALLOW_PAIRS"
    )
    assert re.search(
        r"ct original ip daddr 127\.0\.0\.11 oifname lo meta l4proto udp "
        r"ct original proto-dst 53 counter accept",
        text,
    ), "DNS allow must match the ORIGINAL conntrack tuple, not the DNATed dst"
    assert "ct original ip daddr 127.0.0.11 oifname lo meta l4proto tcp" in text
    assert "127\\.0\\.0\\.11" in text, "resolv.conf DNS stub must be preflighted"
    assert "EGRESS_FILTER_SIMULATE_FAILURE" in text
    assert "set -eu" in text
    assert _var("GATEWAY") == str(next(_allow_pairs()[0][0].hosts())), (
        "GATEWAY drifted away from the bridge network"
    )


def test_docker_dns_exception_is_exact_and_dnat_compatible() -> None:
    """Docker DNATs 127.0.0.11:53 (measured: port-only rewrite here, but
    other libnetwork versions rewrite the IP too) — only an ORIGINAL-tuple
    match keeps the exception narrow enough to still reject self-probing of
    uvicorn via 127.0.0.11:8000."""
    text = SCRIPT.read_text()
    assert "ip daddr 127.0.0.11 meta l4proto udp counter accept" not in text, (
        "IP-only allow forbidden: re-opens self-probe of 127.0.0.11:8000"
    )
    assert "ip daddr 127.0.0.11 meta l4proto tcp counter accept" not in text
    assert not re.search(r"oifname lo (udp|tcp) dport 53", text), (
        "blanket loopback DNS allow forbidden — original-tuple match required"
    )
    assert (
        " 127.0.0.0/8 "
        in " ".join(line for line in text.splitlines() if line.startswith("BLOCK_V4")) + " "
    ), "BLOCK_V4 must still cover loopback for non-DNS traffic"
