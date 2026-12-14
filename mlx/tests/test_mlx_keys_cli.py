# =============================================================================
# mlx/tests/test_mlx_keys_cli.py
#
# mlx-keys.py operator CLI contracts: one-shot plaintext, hash-only store,
# admin upsert, expiry parsing, masked listing, revoke/extend/prune rules,
# generated-name denylist and cross-process mutation safety.
# =============================================================================

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

CLI_PATH = Path(__file__).resolve().parents[1] / "mlx-keys.py"

_spec = importlib.util.spec_from_file_location("mlx_keys", CLI_PATH)
assert _spec is not None and _spec.loader is not None
mlx_keys = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mlx_keys)


def run_cli(*argv: str, store: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI_PATH), "--store", str(store), *argv],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def store(tmp_path: Path) -> Path:
    return tmp_path / "keys.json"


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    env = tmp_path / ".env"
    env.write_text('MLX_API_KEY="admin-bearer-value"\nALKA_MLX_HEADER_VALUE=admin-header-value\n')
    return env


def records_of(store: Path) -> list[dict]:
    return json.loads(store.read_text())["keys"]


def test_import_admin_upserts_hashed_admin_record(store: Path, env_file: Path) -> None:
    result = run_cli("import-admin", "--env-file", str(env_file), store=store)

    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(os.stat(store).st_mode) == 0o600

    (admin,) = records_of(store)
    assert admin["id"] == "admin"
    assert admin["admin"] is True
    assert admin["require_both"] is True
    assert admin["expires_at"] is None
    assert admin["bearer_sha256"] == mlx_keys.hash_secret("admin-bearer-value")
    assert "admin-bearer-value" not in store.read_text()

    env_file.write_text("MLX_API_KEY=rotated\nALKA_MLX_HEADER_VALUE=rotated-2\n")
    assert run_cli("import-admin", "--env-file", str(env_file), store=store).returncode == 0

    (admin,) = records_of(store)
    assert admin["bearer_sha256"] == mlx_keys.hash_secret("rotated")


def test_import_admin_requires_both_values(store: Path, tmp_path: Path) -> None:
    partial = tmp_path / ".env"
    partial.write_text("MLX_API_KEY=only-bearer\n")
    result = run_cli("import-admin", "--env-file", str(partial), store=store)

    assert result.returncode == 1
    assert "error:" in result.stderr
    assert not store.exists()


def test_add_prints_plaintext_once_and_stores_hashes(store: Path) -> None:
    result = run_cli("add", "--label", "jano-mbp", store=store)

    assert result.returncode == 0, result.stderr
    assert "Bearer mlx-" in result.stdout
    assert re.search(r"X-K-[0-9a-f]{8}: \S+", result.stdout)

    (record,) = records_of(store)
    assert record["label"] == "jano-mbp"
    assert record["admin"] is False

    expiry = datetime.fromisoformat(record["expires_at"].replace("Z", "+00:00")).astimezone()
    assert expiry.hour == 8 and expiry.minute == 0 and expiry.second == 0
    assert timedelta(0) < expiry - datetime.now(UTC).astimezone() <= timedelta(days=1)
    assert "mlx-" not in store.read_text()


def test_add_expiry_shorthand_and_iso(store: Path) -> None:
    assert run_cli("add", "--label", "rel", "--expires", "30d", store=store).returncode == 0
    (relative,) = records_of(store)
    deadline = datetime.fromisoformat(relative["expires_at"].replace("Z", "+00:00"))

    assert timedelta(days=29) < deadline - datetime.now(UTC) <= timedelta(days=30)

    assert (
        run_cli(
            "add", "--label", "iso", "--expires", "2027-01-01T00:00:00Z", store=store
        ).returncode
        == 0
    )
    iso = next(r for r in records_of(store) if r["label"] == "iso")
    assert iso["expires_at"] == "2027-01-01T00:00:00Z"


def test_add_rejects_invalid_expiry(store: Path) -> None:
    result = run_cli("add", "--label", "bad", "--expires", "soon", store=store)
    assert result.returncode == 1
    assert "error:" in result.stderr
    assert not store.exists()


def test_add_rejects_blank_label_without_touching_store(store: Path) -> None:
    # Blocking finding #129 (BATR3): an empty label used to pass the CLI,
    # mutate the store and then fail validation AFTER the write, leaving a
    # document the reader rejects. Blank labels are refused up front and an
    # existing healthy store must keep its exact bytes.
    assert run_cli("add", "--label", "keeper", store=store).returncode == 0
    before = store.read_bytes()
    for blank in ("", "   "):
        result = run_cli("add", "--label", blank, store=store)
        assert result.returncode == 1, repr(blank)
        assert "label" in result.stderr, repr(blank)
        assert store.read_bytes() == before, repr(blank)
    assert len(records_of(store)) == 1


def test_default_daily_expiry_crosses_dst_exactly(monkeypatch: pytest.MonkeyPatch) -> None:
    # M1 (#129): same contract case as the gate store suite. 2026-03-08 is a
    # US spring-forward day: at 01:30 EST the next 08:00 wall clock lands
    # AFTER the 02:00->03:00 jump, so it is EDT (UTC-4) => 12:00Z. The old
    # fixed-offset arithmetic kept EST and returned 13:00Z (one hour late).
    ny = ZoneInfo("America/New_York")
    monkeypatch.setattr(mlx_keys, "_local_now", lambda: datetime(2026, 3, 8, 1, 30, tzinfo=ny))
    assert mlx_keys.next_daily_expiry() == "2026-03-08T12:00:00Z"


def test_is_expired_never_raises_on_naive_or_junk() -> None:
    # M1: a naive timestamp cannot be compared against aware now — it must
    # count as expired (conservative), never crash the CLI with TypeError.
    assert mlx_keys.is_expired("2099-01-01T00:00:00")
    assert mlx_keys.is_expired("total-junk")
    assert not mlx_keys.is_expired(None)
    assert not mlx_keys.is_expired("2099-01-01T00:00:00Z")
    assert mlx_keys.is_expired("2020-01-01T00:00:00Z")


def test_list_is_masked(store: Path, env_file: Path) -> None:
    run_cli("import-admin", "--env-file", str(env_file), store=store)
    run_cli("add", "--label", "user1", store=store)
    result = run_cli("list", store=store)

    assert result.returncode == 0
    assert "admin" in result.stdout
    assert "bearer=" in result.stdout and "…" in result.stdout

    for record in records_of(store):
        assert record["bearer_sha256"] not in result.stdout
        assert record["header_value_sha256"] not in result.stdout


def test_revoke_extend_prune_lifecycle(store: Path, env_file: Path) -> None:
    run_cli("import-admin", "--env-file", str(env_file), store=store)
    added = run_cli("add", "--label", "temp", store=store)
    key_id = re.search(r"id:\s+(\S+)", added.stdout)
    assert key_id is not None
    key_id = key_id.group(1)

    assert run_cli("revoke", "--id", key_id, store=store).returncode == 0
    assert next(r for r in records_of(store) if r["id"] == key_id)["revoked"] is True

    assert run_cli("extend", "--id", key_id, "--expires", "30d", store=store).returncode == 1

    assert run_cli("prune", store=store).returncode == 0
    assert [r["id"] for r in records_of(store)] == ["admin"]

    assert run_cli("revoke", "--id", "admin", store=store).returncode == 1
    assert run_cli("extend", "--id", "admin", "--expires", "30d", store=store).returncode == 1
    assert run_cli("revoke", "--id", "ghost", store=store).returncode == 1


def test_prune_drops_expired_keeps_active(store: Path) -> None:
    run_cli("add", "--label", "gone", store=store)
    run_cli("add", "--label", "alive", store=store)
    records = records_of(store)
    gone = next(r for r in records if r["label"] == "gone")
    document = json.loads(store.read_text())

    for item in document["keys"]:
        if item["id"] == gone["id"]:
            item["expires_at"] = "2020-01-01T00:00:00Z"

    store.write_text(json.dumps(document))
    store.chmod(0o600)

    assert run_cli("prune", store=store).returncode == 0
    assert [r["label"] for r in records_of(store)] == ["alive"]


def test_parallel_adds_from_separate_processes(store: Path) -> None:
    processes = [
        subprocess.Popen(
            [sys.executable, str(CLI_PATH), "--store", str(store), "add", "--label", f"p{i}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for i in range(4)
    ]

    assert all(process.wait() == 0 for process in processes)
    assert len(records_of(store)) == 4


def test_add_is_strict_by_default(store: Path) -> None:
    result = run_cli("add", "--label", "marek", store=store)

    assert result.returncode == 0, result.stderr
    assert "BOTH channels" in result.stdout

    (rec,) = records_of(store)
    assert rec["require_both"] is True
    assert rec["admin"] is False


def test_add_either_channel_relaxes_service_key(store: Path) -> None:
    result = run_cli("add", "--label", "owu-rag", "--either-channel", store=store)

    assert result.returncode == 0, result.stderr
    assert "BOTH channels" not in result.stdout

    (rec,) = records_of(store)
    assert rec["require_both"] is False


def test_strict_command_flips_existing_record(store: Path) -> None:
    run_cli("add", "--label", "legacy", "--either-channel", store=store)
    key_id = records_of(store)[0]["id"]

    on = run_cli("strict", "--id", key_id, store=store)
    assert on.returncode == 0, on.stderr
    assert records_of(store)[0]["require_both"] is True

    off = run_cli("strict", "--id", key_id, "--off", store=store)
    assert off.returncode == 0, off.stderr
    assert records_of(store)[0]["require_both"] is False

    again = run_cli("strict", "--id", key_id, "--off", store=store)
    assert again.returncode == 1
    assert "already require_both" in again.stderr


def test_strict_command_never_touches_admin(store: Path) -> None:
    env = store.parent / ".env"
    env.write_text("MLX_API_KEY=adminbearervaluex\nALKA_MLX_HEADER_VALUE=adminheaderval\n")
    imp = run_cli("import-admin", "--env-file", str(env), store=store)
    assert imp.returncode == 0, imp.stderr

    off = run_cli("strict", "--id", "admin", "--off", store=store)
    assert off.returncode == 1
    assert "always strict" in off.stderr
    assert records_of(store)[0]["require_both"] is True


def test_generated_names_respect_denylist_and_collisions() -> None:
    pattern = re.compile(r"^X-K-[0-9a-f]{8}$")
    seen: set[str] = set()

    for _ in range(50):
        name = mlx_keys.generate_header_name(seen)
        assert pattern.fullmatch(name)
        assert name.lower() not in mlx_keys._FORBIDDEN_NAMES
        assert not name.lower().startswith(mlx_keys._FORBIDDEN_PREFIXES)
        seen.add(name.lower())

    assert mlx_keys.generate_header_name(seen).lower() not in seen


def test_parse_expiry_normalizes_timezone() -> None:
    assert mlx_keys.parse_expiry("2027-01-01T00:00:00+02:00") == "2026-12-31T22:00:00Z"

    with pytest.raises(mlx_keys.CliError):
        mlx_keys.parse_expiry("2027-01-01T00:00:00")


def test_next_daily_expiry_is_next_future_local_0800() -> None:
    morning = datetime(2026, 10, 26, 7, 0, tzinfo=timezone(timedelta(hours=2)))
    assert mlx_keys.next_daily_expiry(morning) == "2026-10-26T06:00:00Z"

    at_anchor = datetime(2026, 10, 26, 8, 0, tzinfo=timezone(timedelta(hours=2)))
    assert mlx_keys.next_daily_expiry(at_anchor) == "2026-10-27T06:00:00Z"

    evening = datetime(2026, 10, 26, 23, 59, tzinfo=timezone(timedelta(hours=2)))
    assert mlx_keys.next_daily_expiry(evening) == "2026-10-27T06:00:00Z"


def test_daily_shorthand_in_add_and_extend(store: Path) -> None:
    assert run_cli("add", "--label", "daily", "--expires", "daily", store=store).returncode == 0
    (added,) = records_of(store)
    assert added["expires_at"] is not None

    run_cli("add", "--label", "never", "--expires", "365d", store=store)
    never = next(r for r in records_of(store) if r["label"] == "never")
    assert run_cli("extend", "--id", never["id"], "--expires", "daily", store=store).returncode == 0
    extended = next(r for r in records_of(store) if r["id"] == never["id"])

    expiry = datetime.fromisoformat(extended["expires_at"].replace("Z", "+00:00")).astimezone()
    assert expiry.hour == 8 and expiry.minute == 0
