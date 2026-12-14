"""Unit coverage for the F-T1-02 ownership migration tool (K4).

Runs against SQLite temp files — the production path (Postgres,
advisory lock, alembic baseline) is exercised by
``tests/functional_pg/test_mcp_ownership_migration_pg.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.scripts.migrate_mcp_ownership import (
    MIGRATED_TABLES,
    _decrypt_undo,
    _encrypt_undo,
    _undo_key,
    _validate_undo_path,
    apply_migration,
    build_inventory,
    check_collisions,
    classify,
    main,
    rollback_migration,
    verify_migration,
)

TOKEN_A = "sk-token-aaaa-1111"
TOKEN_B = "sk-token-bbbb-2222"
GHOST = "sk-ghost-3333"
USER_U = "owu-user-u"
MAPPING = {TOKEN_A: USER_U, TOKEN_B: USER_U}
VALID = {USER_U}


def test_classify_kinds() -> None:
    assert classify(TOKEN_A, MAPPING, VALID) == ("map", USER_U)
    assert classify(USER_U, MAPPING, VALID) == ("keep", None)
    assert classify("cli:sess-9", MAPPING, VALID) == ("keep", None)
    assert classify(GHOST, MAPPING, VALID) == ("unmappable", None)


@pytest.fixture
async def registry(tmp_path: Path):
    from src.common.db.entity import Base

    url = f"sqlite+aiosqlite:///{tmp_path / 'reg.db'}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


async def _seed(engine) -> None:
    factory = async_sessionmaker(engine)
    async with factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's1', 'p1', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": TOKEN_A},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's1', 'p2', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": USER_U},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's1', 'p3', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": "cli:sess-x"},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_command_receipts "
                    "(user_id, operation, idempotency_key, request_fingerprint, "
                    "event_ids, created_at) "
                    "VALUES (:o, 'create_task', 'k1', 'fp1', '[]', '2026-01-01')"
                ),
                {"o": TOKEN_A},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_prefs "
                    "(session_id, user_id, pref_key, pref_value, updated_at) "
                    "VALUES ('s1', :o, 'lang', 'sk', '2026-01-01')"
                ),
                {"o": TOKEN_B},
            )


@pytest.mark.asyncio
async def test_inventory_counts_and_prefs(registry) -> None:
    await _seed(registry)
    factory = async_sessionmaker(registry)
    inv = await build_inventory(factory, MAPPING, VALID)
    assert inv.per_table["cli_session_projects"] == {
        "total": 3,
        "keep": 2,
        "map": 1,
        "unmappable": 0,
    }
    assert inv.prefs_total == 1
    assert inv.prefs_token_rows == 1
    assert inv.go


@pytest.mark.asyncio
async def test_unmappable_blocks_go(registry) -> None:
    await _seed(registry)
    factory = async_sessionmaker(registry)
    async with factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's1', 'ghost', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": GHOST},
            )
    inv = await build_inventory(factory, MAPPING, VALID)
    assert not inv.go
    assert inv.unmappable_total == 1


@pytest.mark.asyncio
async def test_apply_verify_idempotent_rollback(registry, tmp_path: Path) -> None:
    await _seed(registry)
    factory = async_sessionmaker(registry)
    undo = tmp_path / "outside" / "undo.bin"

    changed, entries = await apply_migration(
        factory, MAPPING, VALID, "k1", undo, tmp_path / "repo", is_postgres=False
    )
    assert changed == 2
    assert undo.read_bytes() != b""
    assert await verify_migration(factory, MAPPING, VALID)

    changed2, _ = await apply_migration(
        factory, MAPPING, VALID, "k1", undo, tmp_path / "repo", is_postgres=False
    )
    assert changed2 == 0

    restored, skipped = await rollback_migration(factory, undo, "k1")
    assert (restored, skipped) == (2, 0)
    inv = await build_inventory(factory, MAPPING, VALID)
    assert inv.map_total == 2

    async with factory() as session:
        prefs_owner = (
            (await session.execute(text("SELECT user_id FROM cli_session_prefs"))).scalars().all()
        )
    assert prefs_owner == [TOKEN_B]


@pytest.mark.asyncio
async def test_collision_detection_no_deletes(registry) -> None:
    await _seed(registry)
    factory = async_sessionmaker(registry)
    async with factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_command_receipts "
                    "(user_id, operation, idempotency_key, request_fingerprint, "
                    "event_ids, created_at) "
                    "VALUES (:o, 'create_task', 'k1', 'fp2', '[]', '2026-01-01')"
                ),
                {"o": TOKEN_B},
            )
    col = await check_collisions(factory, MAPPING)
    assert not col.go
    assert col.receipts_collisions == 1
    async with factory() as session:
        n = (
            await session.execute(text("SELECT COUNT(*) FROM cli_session_command_receipts"))
        ).scalar()
    assert n == 2


def test_undo_path_inside_repo_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _validate_undo_path(tmp_path / "repo" / "undo.bin", tmp_path / "repo")


@pytest.mark.asyncio
async def test_cli_dry_run_no_tokens_in_output(
    registry, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    await _seed(registry)
    mapping_file = tmp_path / "map.json"
    mapping_file.write_text(json.dumps(MAPPING), encoding="utf-8")
    rc = await main(
        [
            "--registry-url",
            f"sqlite+aiosqlite:///{registry.url.database}",
            "--mapping-file",
            str(mapping_file),
            "--confirm-db",
            "sqlite",
            "--dry-run",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert TOKEN_A not in out and TOKEN_B not in out
    assert "prefs_non_keep_rows" in out


@pytest.mark.asyncio
async def test_cli_apply_requires_undo_outside_repo(
    registry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(registry)
    mapping_file = tmp_path / "map.json"
    mapping_file.write_text(json.dumps(MAPPING), encoding="utf-8")
    monkeypatch.setenv("MCP_MIGRATION_UNDO_KEY", "kk")
    rc = await main(
        [
            "--registry-url",
            f"sqlite+aiosqlite:///{registry.url.database}",
            "--mapping-file",
            str(mapping_file),
            "--confirm-db",
            "sqlite",
            "--apply",
            "--undo-file",
            str(tmp_path / "map.json"),
            "--repo-root",
            str(tmp_path),
        ]
    )
    assert rc == 2
    assert MIGRATED_TABLES[0] == "cli_session_projects"


async def _seed_tasks_and_deps(engine) -> None:
    factory = async_sessionmaker(engine)
    async with factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, project_id, title, status, seq, "
                    "created_at) "
                    "VALUES (:o, 's1', 1, 't1', 'open', 1, "
                    "'2026-01-01')"
                ),
                {"o": TOKEN_A},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, project_id, title, status, seq, "
                    "created_at) "
                    "VALUES (:o, 's1', 1, 't2', 'open', 2, "
                    "'2026-01-01')"
                ),
                {"o": TOKEN_A},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_task_dependencies "
                    "(task_id, depends_on_task_id, project_id, user_id, created_at) "
                    "VALUES (2, 1, 1, :o, '2026-01-01')"
                ),
                {"o": TOKEN_A},
            )


@pytest.mark.asyncio
async def test_composite_pk_dependencies_migrate(registry, tmp_path: Path) -> None:
    await _seed_tasks_and_deps(registry)
    factory = async_sessionmaker(registry)
    undo = tmp_path / "undo.bin"
    changed, entries = await apply_migration(
        factory, MAPPING, VALID, "k", undo, tmp_path / "repo", is_postgres=False
    )
    assert changed == 3
    async with factory() as session:
        deps = (
            (await session.execute(text("SELECT user_id FROM cli_session_task_dependencies")))
            .scalars()
            .all()
        )
    assert deps == [USER_U]
    restored, skipped = await rollback_migration(factory, undo, "k")
    assert (restored, skipped) == (3, 0)


@pytest.mark.asyncio
async def test_transaction_abort_leaves_db_unchanged(registry, tmp_path: Path) -> None:
    await _seed(registry)
    factory = async_sessionmaker(registry)
    undo = tmp_path / "undo.bin"
    calls = {"n": 0}
    real_execute = None

    class _Boom(Exception):
        pass

    import sqlalchemy.ext.asyncio as aex

    real_execute = aex.AsyncSession.execute

    async def _flaky(self, *args, **kwargs):
        result = await real_execute(self, *args, **kwargs)
        stmt = str(args[0]) if args else ""
        if stmt.startswith("UPDATE cli_session_projects"):
            calls["n"] += 1
            if calls["n"] >= 1:
                raise _Boom("simulated mid-transaction failure")
        return result

    from unittest.mock import patch

    with patch.object(aex.AsyncSession, "execute", _flaky):
        with pytest.raises(_Boom):
            await apply_migration(
                factory, MAPPING, VALID, "k", undo, tmp_path / "repo", is_postgres=False
            )
    async with factory() as session:
        owners = (
            (
                await session.execute(
                    text("SELECT user_id FROM cli_session_projects WHERE title='p1'")
                )
            )
            .scalars()
            .all()
        )
    assert owners == [TOKEN_A]
    inv = await build_inventory(factory, MAPPING, VALID)
    assert inv.map_total == 2


@pytest.mark.asyncio
async def test_apply_no_go_on_unmappable_changes_nothing(
    registry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(registry)
    factory = async_sessionmaker(registry)
    async with factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's1', 'ghost', 'open', "
                    "'2026-01-01', '2026-01-01')"
                ),
                {"o": GHOST},
            )
    mapping_file = tmp_path / "map.json"
    mapping_file.write_text(json.dumps(MAPPING), encoding="utf-8")
    monkeypatch.setenv("MCP_MIGRATION_UNDO_KEY", "kk")
    rc = await main(
        [
            "--registry-url",
            f"sqlite+aiosqlite:///{registry.url.database}",
            "--mapping-file",
            str(mapping_file),
            "--confirm-db",
            "sqlite",
            "--apply",
            "--undo-file",
            str(tmp_path / "undo.bin"),
            "--repo-root",
            str(tmp_path / "repo"),
        ]
    )
    assert rc == 2
    async with factory() as session:
        owners = (
            (await session.execute(text("SELECT user_id FROM cli_session_projects")))
            .scalars()
            .all()
        )
    assert TOKEN_A in owners


@pytest.mark.asyncio
async def test_non_owner_columns_preserved(registry, tmp_path: Path) -> None:
    await _seed(registry)
    factory = async_sessionmaker(registry)
    await apply_migration(
        factory,
        MAPPING,
        VALID,
        "k",
        tmp_path / "undo.bin",
        tmp_path / "repo",
        is_postgres=False,
    )
    async with factory() as session:
        row = (
            await session.execute(
                text("SELECT title, created_at FROM cli_session_projects WHERE title='p1'")
            )
        ).first()
    assert row is not None
    assert row[0] == "p1"
    assert str(row[1]).startswith("2026-01-01")


@pytest.mark.asyncio
async def test_undo_write_failure_leaves_db_unchanged(registry, tmp_path: Path) -> None:
    await _seed(registry)
    factory = async_sessionmaker(registry)
    ro_dir = tmp_path / "ro"
    ro_dir.mkdir()
    ro_dir.chmod(0o500)
    try:
        with pytest.raises(OSError):
            await apply_migration(
                factory,
                MAPPING,
                VALID,
                "k",
                ro_dir / "undo.bin",
                tmp_path / "repo",
                is_postgres=False,
            )
    finally:
        ro_dir.chmod(0o700)
    async with factory() as session:
        owners = (
            (
                await session.execute(
                    text("SELECT user_id FROM cli_session_projects WHERE title='p1'")
                )
            )
            .scalars()
            .all()
        )
    assert owners == [TOKEN_A]


@pytest.mark.asyncio
async def test_rollback_skips_drifted_rows(registry, tmp_path: Path) -> None:
    await _seed(registry)
    factory = async_sessionmaker(registry)
    undo = tmp_path / "undo.bin"
    await apply_migration(factory, MAPPING, VALID, "k", undo, tmp_path / "repo", is_postgres=False)
    async with factory() as session:
        async with session.begin():
            await session.execute(
                text("UPDATE cli_session_projects SET user_id = :third WHERE title = 'p1'"),
                {"third": "third-party-owner"},
            )
    with pytest.raises(RuntimeError, match="rollback drift"):
        await rollback_migration(factory, undo, "k")
    async with factory() as session:
        owner = (
            await session.execute(text("SELECT user_id FROM cli_session_projects WHERE title='p1'"))
        ).scalar()
        rec = (
            await session.execute(text("SELECT user_id FROM cli_session_command_receipts"))
        ).scalar()
    assert owner == "third-party-owner"
    assert rec == USER_U


def _crafted_undo(tmp_path: Path, entries: object, key: str = "k") -> Path:
    """Authenticated journal (real _encrypt_undo, known key) with crafted
    entries — the payload is a valid Fernet token, not a bad one."""
    undo = tmp_path / "crafted.bin"
    undo.write_bytes(_encrypt_undo(entries, key))
    return undo


def _valid_entry() -> dict[str, Any]:
    return {
        "table": "cli_session_projects",
        "pk": {"id": 1},
        "old_user_id": TOKEN_A,
        "new": USER_U,
    }


@pytest.mark.asyncio
async def test_rollback_rejects_decryptable_journal_with_rogue_table(
    registry, tmp_path: Path
) -> None:
    factory = async_sessionmaker(registry)
    entry = _valid_entry() | {"table": "cli_session_prefs"}
    with pytest.raises(RuntimeError, match=r"entry 0 invalid: table not in allowlist"):
        await rollback_migration(factory, _crafted_undo(tmp_path, [entry]), "k")


@pytest.mark.asyncio
async def test_rollback_rejects_decryptable_journal_with_rogue_pk_column(
    registry, tmp_path: Path
) -> None:
    factory = async_sessionmaker(registry)
    entry = _valid_entry() | {"pk": {"id": 1, "user_id) --": "x"}}
    with pytest.raises(RuntimeError, match=r"entry 0 invalid: pk columns mismatch"):
        await rollback_migration(factory, _crafted_undo(tmp_path, [entry]), "k")


@pytest.mark.asyncio
async def test_rollback_rejects_missing_or_extra_pk_columns(registry, tmp_path: Path) -> None:
    factory = async_sessionmaker(registry)
    missing = {
        "table": "cli_session_task_dependencies",
        "pk": {"task_id": 2},
        "old_user_id": "o",
        "new": "n",
    }
    extra = _valid_entry() | {"pk": {"id": 1, "bogus": 0}}
    for bad in (missing, extra):
        with pytest.raises(RuntimeError, match=r"pk columns mismatch"):
            await rollback_migration(factory, _crafted_undo(tmp_path, [bad]), "k")


@pytest.mark.asyncio
async def test_rollback_rejects_malformed_journal_structure(registry, tmp_path: Path) -> None:
    factory = async_sessionmaker(registry)
    with pytest.raises(RuntimeError, match=r"root is not a list"):
        await rollback_migration(factory, _crafted_undo(tmp_path, {"not": "a list"}), "k")
    with pytest.raises(RuntimeError, match=r"entry 0 malformed: not an object"):
        await rollback_migration(factory, _crafted_undo(tmp_path, ["just a string"]), "k")


@pytest.mark.asyncio
async def test_rollback_rejects_missing_required_owner_fields(registry, tmp_path: Path) -> None:
    factory = async_sessionmaker(registry)
    no_new = {k: v for k, v in _valid_entry().items() if k != "new"}
    no_old = {k: v for k, v in _valid_entry().items() if k != "old_user_id"}
    wrong_type = _valid_entry() | {"new": 123}
    null_new = _valid_entry() | {"new": None}
    for bad in (no_new, no_old, wrong_type, null_new):
        with pytest.raises(RuntimeError, match=r"owner field"):
            await rollback_migration(factory, _crafted_undo(tmp_path, [bad]), "k")
    empty_new = _valid_entry() | {"new": ""}
    with pytest.raises(RuntimeError, match="rollback drift"):
        await rollback_migration(factory, _crafted_undo(tmp_path, [empty_new]), "k")


@pytest.mark.asyncio
async def test_rollback_validates_all_entries_before_opening_session(
    registry, tmp_path: Path
) -> None:
    real = async_sessionmaker(registry)
    created = {"n": 0}

    def spy():
        created["n"] += 1
        return real()

    good = _valid_entry()
    bad = _valid_entry() | {"table": "sqlite_master"}
    with pytest.raises(RuntimeError, match=r"entry 1 invalid: table not in allowlist"):
        await rollback_migration(spy, _crafted_undo(tmp_path, [good, bad]), "k")
    assert created["n"] == 0


@pytest.mark.asyncio
async def test_rollback_accepts_reordered_composite_pk_keys(registry, tmp_path: Path) -> None:
    await _seed_tasks_and_deps(registry)
    factory = async_sessionmaker(registry)
    undo = tmp_path / "undo.bin"
    await apply_migration(factory, MAPPING, VALID, "k", undo, tmp_path / "repo", is_postgres=False)
    entries = _decrypt_undo(undo.read_bytes(), "k")
    reordered = []
    for e in entries:
        e2 = dict(e)
        e2["pk"] = {c: e["pk"][c] for c in reversed(list(e["pk"]))}
        reordered.append(e2)
    undo2 = tmp_path / "undo2.bin"
    undo2.write_bytes(_encrypt_undo(reordered, "k"))
    restored, skipped = await rollback_migration(factory, undo2, "k")
    assert (restored, skipped) == (3, 0)


@pytest.mark.asyncio
async def test_cli_rollback_invalid_journal_is_safe_no_go(
    registry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mapping_file = tmp_path / "map.json"
    mapping_file.write_text(json.dumps(MAPPING), encoding="utf-8")
    monkeypatch.setenv("MCP_MIGRATION_UNDO_KEY", "k")
    bad = _valid_entry() | {"table": "cli_session_prefs"}
    undo = _crafted_undo(tmp_path, [bad])
    rc = await main(
        [
            "--registry-url",
            f"sqlite+aiosqlite:///{registry.url.database}",
            "--mapping-file",
            str(mapping_file),
            "--confirm-db",
            "sqlite",
            "--rollback",
            "--undo-file",
            str(undo),
        ]
    )
    assert rc == 2
    out = capsys.readouterr().out
    assert "NO-GO" in out
    assert "UNKNOWN" not in out
    assert TOKEN_A not in out


@pytest.mark.asyncio
async def test_cli_rollback_corrupt_journal_is_safe_no_go(
    registry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Not a Fernet token at all — InvalidToken must normalize to NO-GO."""
    mapping_file = tmp_path / "map.json"
    mapping_file.write_text(json.dumps(MAPPING), encoding="utf-8")
    monkeypatch.setenv("MCP_MIGRATION_UNDO_KEY", "k")
    undo = tmp_path / "corrupt.bin"
    undo.write_bytes(b"definitely-not-a-fernet-token")
    rc = await main(
        [
            "--registry-url",
            f"sqlite+aiosqlite:///{registry.url.database}",
            "--mapping-file",
            str(mapping_file),
            "--confirm-db",
            "sqlite",
            "--rollback",
            "--undo-file",
            str(undo),
        ]
    )
    assert rc == 2
    out = capsys.readouterr().out
    assert "NO-GO" in out
    assert "Traceback" not in out
    assert "fernet" not in out.lower() or "corrupt" in out.lower()


@pytest.mark.asyncio
async def test_cli_rollback_authenticated_non_json_journal_is_safe_no_go(
    registry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Authentic Fernet payload whose plaintext is not JSON — the
    JSONDecodeError must normalize to NO-GO without echoing content."""
    from cryptography.fernet import Fernet

    mapping_file = tmp_path / "map.json"
    mapping_file.write_text(json.dumps(MAPPING), encoding="utf-8")
    monkeypatch.setenv("MCP_MIGRATION_UNDO_KEY", "k")
    undo = tmp_path / "nonjson.bin"
    undo.write_bytes(Fernet(_undo_key("k")).encrypt(b"this-is-not-json-sentinel"))
    rc = await main(
        [
            "--registry-url",
            f"sqlite+aiosqlite:///{registry.url.database}",
            "--mapping-file",
            str(mapping_file),
            "--confirm-db",
            "sqlite",
            "--rollback",
            "--undo-file",
            str(undo),
        ]
    )
    assert rc == 2
    out = capsys.readouterr().out
    assert "NO-GO" in out
    assert "Traceback" not in out
    assert "this-is-not-json-sentinel" not in out


@pytest.mark.asyncio
async def test_cli_rollback_authenticated_invalid_utf8_journal_is_safe_no_go(
    registry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Authentic Fernet envelope of non-UTF-8 bytes — UnicodeDecodeError
    must normalize to NO-GO without echoing content."""
    from cryptography.fernet import Fernet

    mapping_file = tmp_path / "map.json"
    mapping_file.write_text(json.dumps(MAPPING), encoding="utf-8")
    monkeypatch.setenv("MCP_MIGRATION_UNDO_KEY", "k")
    undo = tmp_path / "badutf8.bin"
    undo.write_bytes(Fernet(_undo_key("k")).encrypt(b"\xffPRIVATE-SENTINEL"))
    rc = await main(
        [
            "--registry-url",
            f"sqlite+aiosqlite:///{registry.url.database}",
            "--mapping-file",
            str(mapping_file),
            "--confirm-db",
            "sqlite",
            "--rollback",
            "--undo-file",
            str(undo),
        ]
    )
    assert rc == 2
    out = capsys.readouterr().out
    assert "NO-GO" in out
    assert "Traceback" not in out
    assert "PRIVATE-SENTINEL" not in out
