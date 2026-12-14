from __future__ import annotations

import re
from pathlib import Path

import pytest

from .conftest import requires_owu

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_alka_alembic_ini_pins_version_table():
    """`src/db/alembic.ini` must declare `version_table = alka_alembic_version`.

    Without it, every `alembic` CLI call (stamp, upgrade, history) writes
    to the default `alembic_version` table, colliding with OWU.
    """
    ini = (_REPO_ROOT / "src" / "db" / "alembic.ini").read_text()
    match = re.search(r"^\s*version_table\s*=\s*(\S+)\s*$", ini, flags=re.MULTILINE)
    assert match is not None, (
        "src/db/alembic.ini does not declare `version_table`. "
        "Without it Alka migrations write to OWU's `alembic_version` table "
        "and the next OWU restart aborts. Add `version_table = alka_alembic_version`."
    )
    assert match.group(1) == "alka_alembic_version", (
        f"Unexpected version_table='{match.group(1)}'. Expected 'alka_alembic_version'. "
        f"Sharing 'alembic_version' with Open WebUI breaks both stacks."
    )


def test_alka_env_py_passes_version_table_explicitly():
    """`src/db/env.py` must pass `version_table=...` to every
    `context.configure(...)` call. The async configure path does not pick up
    the .ini value implicitly — without the explicit kwarg, alembic silently
    falls back to the default name."""
    env = (_REPO_ROOT / "src" / "db" / "env.py").read_text()
    assert "version_table=" in env, (
        "src/db/env.py must pass version_table=... to context.configure(). "
        "Otherwise alembic silently uses 'alembic_version' regardless of "
        "what's in alembic.ini."
    )
    configure_calls = re.findall(r"^\s+context\.configure\(", env, flags=re.MULTILINE)
    version_table_kwargs = re.findall(r"version_table\s*=\s*\w", env)
    assert len(version_table_kwargs) >= len(configure_calls), (
        f"Found {len(configure_calls)} context.configure() calls but only "
        f"{len(version_table_kwargs)} version_table= kwargs. Every call must "
        f"pass it explicitly."
    )


def test_db_migrate_sh_does_not_truncate_owu_alembic_version():
    """`src/scripts/db_migrate.sh` Strategy 1 used to do
    `DELETE FROM alembic_version` on the shared table, wiping OWU's state.
    It must now target `alka_alembic_version`."""
    sh = (_REPO_ROOT / "src" / "scripts" / "db_migrate.sh").read_text()
    bad = re.findall(r"DELETE\s+FROM\s+alembic_version\b", sh, flags=re.IGNORECASE)
    assert not bad, (
        "db_migrate.sh contains `DELETE FROM alembic_version` — that wipes "
        "Open WebUI's migration state. Change it to "
        "`DELETE FROM alka_alembic_version` (Alka's own table)."
    )
    good = re.search(r"DELETE\s+FROM\s+alka_alembic_version\b", sh, flags=re.IGNORECASE)
    assert good is not None, (
        "Recovery strategy missing — db_migrate.sh should `DELETE FROM "
        "alka_alembic_version` when Alka hits a 'Can't locate revision' error."
    )


@requires_owu
async def test_alka_alembic_version_table_exists(db_conn, owu_logs):
    """The dedicated `alka_alembic_version` table must exist in the shared DB."""
    exists = await db_conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
        "WHERE table_schema='public' AND table_name='alka_alembic_version')"
    )
    assert exists, (
        "Table `alka_alembic_version` is missing. Create it with:\n"
        "  CREATE TABLE alka_alembic_version (version_num VARCHAR(32) NOT NULL "
        "PRIMARY KEY);\n"
        "  INSERT INTO alka_alembic_version VALUES ('<current-alka-head>');\n"
        "Without it Alka migrations silently fall back to OWU's table."
    )


@requires_owu
async def test_alka_and_owu_versions_are_independent(db_conn, owu_logs):
    """The two alembic state tables must hold DIFFERENT version ids — if
    they ever match, it means one chain accidentally wrote into the other's
    table.

    Skipped if alka_alembic_version is empty (fresh DB before first deploy).
    """
    alka = await db_conn.fetchval("SELECT version_num FROM alka_alembic_version LIMIT 1")
    if alka is None:
        pytest.skip("alka_alembic_version empty — fresh DB before first deploy.")
    owu = await db_conn.fetchval("SELECT version_num FROM alembic_version LIMIT 1")
    assert owu is not None, "alembic_version is empty — OWU never bootstrapped."
    assert alka != owu, (
        f"Alka and OWU alembic state both hold '{alka}' — they collided. "
        f"This is the symptom that caused the 2026-06-14 KB outage."
    )


@requires_owu
async def test_owu_alembic_version_still_owu_head(db_conn, owu_logs):
    """OWU's alembic_version must remain a vanilla OWU revision id even
    after Alka migrations have run. If Alka's migration runner ever
    overwrites it again, this test fails."""
    owu = await db_conn.fetchval("SELECT version_num FROM alembic_version LIMIT 1")
    assert owu is not None
    assert re.fullmatch(r"[0-9a-f]{12}", owu), (
        f"alembic_version='{owu}' is not a vanilla OWU revision. "
        f"Alka migrations may have written into the wrong table."
    )
