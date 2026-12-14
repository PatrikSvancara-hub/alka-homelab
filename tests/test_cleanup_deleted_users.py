"""Unit coverage for the deleted-user reconciliation tool.

Runs against a SQLite temp file with hand-made OWU ``"user"`` / ``api_key``
tables (the real OWU schema lives in the shared production DB only). The
Postgres paths — advisory lock, ``current_database()``, real FK cascades —
are covered by ``tests/functional_pg/test_cleanup_deleted_users_pg.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.scripts.cleanup_deleted_users import (
    CLEANED_TABLES,
    EXIT_NO_GO,
    EXIT_OK,
    NoGoError,
    OwuState,
    apply_purge,
    build_report,
    classify_owner,
    main,
    mask_owner,
    verify_purge,
)
from src.services.api.mcp import user_purge
from src.services.api.mcp.user_purge import UUID4_PATTERN

ALICE = "11111111-1111-4111-a111-111111111111"
GHOST = "22222222-2222-4222-8222-222222222222"
GHOST2 = "33333333-3333-4333-9333-333333333333"
TOKEN_ALIVE = "sk-alive-token-aaaa"
TOKEN_GHOST = "sk-ghost-token-bbbb"
TOKEN_GHOST_UNUSED = "sk-ghost-token-cccc"
TOKEN_UNRESOLVABLE = "sk-rotated-token-dddd"


def _state() -> OwuState:
    return OwuState(
        users={ALICE},
        keys={TOKEN_ALIVE: ALICE, TOKEN_GHOST: GHOST, TOKEN_GHOST_UNUSED: GHOST},
    )


def test_classify_kinds() -> None:
    state = _state()
    assert classify_owner(ALICE, state) == ("alive", None)
    assert classify_owner(GHOST, state) == ("ghost", GHOST)
    assert classify_owner(TOKEN_ALIVE, state) == ("token_alive", None)
    assert classify_owner(TOKEN_GHOST, state) == ("token_ghost", GHOST)
    assert classify_owner(TOKEN_UNRESOLVABLE, state) == ("ambiguous", None)


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("11111111-1111-1111-1111-111111111111", "uuidv1"),
        ("22222222-2222-2222-2222-222222222222", "uuidv2-style version nibble"),
        ("44444444-4444-4444-f444-444444444444", "non-RFC4122 variant"),
        ("44444444-4444-4444-F444-444444444444", "uppercase variant"),
        ("AAAAAAAA-5555-4555-8555-555555555555", "uppercase canonical"),
        ("66666666-6666-4666-8666-666666666666\n", "trailing newline"),
        ("66666666-6666-4666-8666-66666666666", "wrong length"),
    ],
)
def test_non_canonical_uuids_are_never_ghosts(value: str, why: str) -> None:
    state = _state()
    kind, target = classify_owner(value, state)
    assert kind == "ambiguous", why
    assert target is None, why
    if not value.startswith("sk-"):
        assert mask_owner(value) != value
        assert UUID4_PATTERN.fullmatch(value) is None
        if value != value.lower() and UUID4_PATTERN.fullmatch(value.lower()):
            assert classify_owner(value.lower(), state) == ("ghost", value.lower())
    assert classify_owner("cli:sess-9", state) == ("ambiguous", None)
    assert classify_owner("   ", state) == ("ambiguous", None)
    assert classify_owner("legacy-owner-string", state) == ("ambiguous", None)


def test_classify_no_identity_chaining() -> None:
    """A key whose user_id is ANOTHER token must never chain that token's
    rows into the purge set (they could be token_alive for a live user)."""
    state = OwuState(
        users={ALICE},
        keys={
            TOKEN_ALIVE: ALICE,
            "sk-dead-key": TOKEN_ALIVE,
        },
    )
    assert classify_owner("sk-dead-key", state) == ("ambiguous", None)
    assert classify_owner(TOKEN_ALIVE, state) == ("token_alive", None)


def test_mask_owner_never_leaks_tokens() -> None:
    masked = mask_owner(TOKEN_GHOST)
    assert masked.startswith("sk-***")
    assert TOKEN_GHOST not in masked
    assert mask_owner("") == "<empty>"
    assert mask_owner(GHOST) == GHOST
    legacy = mask_owner("legacy-owner-string")
    assert "legacy-owner-string" not in legacy
    assert legacy.startswith("unattributed:")


@pytest.fixture
async def registry(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    from src.common.db.entity import Base

    url = f"sqlite+aiosqlite:///{tmp_path / 'reg.db'}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text('CREATE TABLE "user" (id TEXT PRIMARY KEY)'))
        await conn.execute(
            text(
                'CREATE TABLE api_key (id TEXT PRIMARY KEY, "key" TEXT UNIQUE, '
                "user_id TEXT, expires_at INTEGER)"
            )
        )
        await conn.execute(text('INSERT INTO "user" (id) VALUES (:u)'), {"u": ALICE})
        for key, uid, num in (
            (TOKEN_ALIVE, ALICE, 1),
            (TOKEN_GHOST, GHOST, 2),
            (TOKEN_GHOST_UNUSED, GHOST, 3),
        ):
            await conn.execute(
                text('INSERT INTO api_key (id, "key", user_id) VALUES (:i, :k, :u)'),
                {"i": f"k{num}", "k": key, "u": uid},
            )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


async def _seed(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's1', 'alive', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": ALICE},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's1', 'ghost proj', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": GHOST},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, project_id, seq, title, status, version, created_at) "
                    "VALUES (:o, 's1', 2, 1, 'ghost task', 'open', 1, '2026-01-01')"
                ),
                {"o": GHOST},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, project_id, seq, title, status, version, created_at) "
                    "VALUES (:o, 's1', 2, 2, 'ghost task2', 'open', 1, '2026-01-01')"
                ),
                {"o": GHOST},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_task_dependencies "
                    "(task_id, depends_on_task_id, project_id, user_id, created_at) "
                    "VALUES (1, 2, 2, :o, '2026-01-01')"
                ),
                {"o": GHOST},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_registry_events "
                    "(user_id, aggregate_type, aggregate_id, aggregate_version, "
                    "event_type, payload_schema_version, payload, actor_type, source, "
                    "occurred_at) "
                    "VALUES (:o, 'task', 1, 1, 'task.created', 1, '{}', 'agent', "
                    "'mcp', '2026-01-01')"
                ),
                {"o": GHOST},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_command_receipts "
                    "(user_id, operation, idempotency_key, request_fingerprint, "
                    "event_ids, created_at) "
                    "VALUES (:o, 'create_task', 'k1', 'fp1', '[]', '2026-01-01')"
                ),
                {"o": GHOST},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_prefs "
                    "(session_id, user_id, pref_key, pref_value, updated_at) "
                    "VALUES ('s1', :o, 'lang', 'sk', '2026-01-01')"
                ),
                {"o": GHOST},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's1', 'ghost via token', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": TOKEN_GHOST},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's1', 'alive via token', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": TOKEN_ALIVE},
            )
            for owner, title in (
                (TOKEN_UNRESOLVABLE, "rotated token"),
                ("cli:sess-x", "legacy cli"),
            ):
                await session.execute(
                    text(
                        "INSERT INTO cli_session_projects "
                        "(user_id, session_id, title, status, created_at, updated_at) "
                        "VALUES (:o, 's1', :t, 'open', '2026-01-01', '2026-01-01')"
                    ),
                    {"o": owner, "t": title},
                )


async def _count(session: AsyncSession, query: str, **params: object) -> int:
    return int((await session.execute(text(query), params)).scalar() or 0)


async def test_report_buckets_counts_and_keys(registry) -> None:
    await _seed(registry)
    report = await build_report(registry)
    assert set(report.ghosts) == {GHOST}
    bucket = report.ghosts[GHOST]
    assert TOKEN_GHOST in bucket.tokens
    assert bucket.per_table["cli_session_projects"] == 2
    assert bucket.per_table["cli_session_tasks"] == 2
    assert bucket.per_table["cli_session_registry_events"] == 1
    assert bucket.per_table["cli_session_command_receipts"] == 1
    assert bucket.per_table["cli_session_prefs"] == 1
    assert bucket.api_key_rows == 2
    assert report.api_key_only_orphans == {}
    assert report.purge_ids == {GHOST}
    assert sum(report.ambiguous_rows.values()) == 2
    assert report.alive_rows == 2
    assert report.go


async def test_apply_purges_ghosts_and_keys_keeps_alive_and_ambiguous(registry) -> None:
    await _seed(registry)
    report = await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST}))
    assert report.ghosts[GHOST].api_key_rows == 2
    async with registry() as session:
        for table in CLEANED_TABLES:
            assert (
                await _count(
                    session,
                    f"SELECT COUNT(*) FROM {table} WHERE user_id IN (:g, :t)",
                    g=GHOST,
                    t=TOKEN_GHOST,
                )
                == 0
            ), table
        assert (
            await _count(session, "SELECT COUNT(*) FROM api_key WHERE user_id = :g", g=GHOST) == 0
        )
        assert (
            await _count(
                session, "SELECT COUNT(*) FROM cli_session_projects WHERE user_id = :a", a=ALICE
            )
            == 1
        )
        assert (
            await _count(
                session,
                "SELECT COUNT(*) FROM cli_session_projects WHERE user_id = :t",
                t=TOKEN_ALIVE,
            )
            == 1
        )
        assert (
            await _count(
                session,
                "SELECT COUNT(*) FROM cli_session_projects WHERE user_id = :t",
                t=TOKEN_UNRESOLVABLE,
            )
            == 1
        )
        assert (
            await _count(
                session, "SELECT COUNT(*) FROM cli_session_projects WHERE user_id LIKE 'cli:%'"
            )
            == 1
        )
        assert (
            await _count(session, "SELECT COUNT(*) FROM api_key WHERE user_id = :a", a=ALICE) == 1
        )


async def test_apply_requires_approval(registry) -> None:
    await _seed(registry)
    with pytest.raises(NoGoError, match="confirm-ghosts"):
        await apply_purge(registry, is_postgres=False, approved=frozenset())
    async with registry() as session:
        assert (
            await _count(
                session, "SELECT COUNT(*) FROM cli_session_projects WHERE user_id = :g", g=GHOST
            )
            == 1
        )


async def test_apply_plan_drift_blocks_execution(registry) -> None:
    """Approving only GHOST while a second ghost exists must abort — the
    executed plan is bound to the reviewed list."""
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's9', 'second ghost', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": GHOST2},
            )
    with pytest.raises(NoGoError, match="plan drift"):
        await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST}))
    async with registry() as session:
        assert (
            await _count(
                session, "SELECT COUNT(*) FROM cli_session_projects WHERE user_id = :g", g=GHOST
            )
            == 1
        )


async def test_apply_deletes_in_owner_chunks(registry, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(user_purge, "DELETE_BATCH_OWNERS", 1)
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's11', 'chunk ghost', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": GHOST2},
            )
    report = await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST, GHOST2}))
    assert sum(report.deleted_per_table.values()) > 0
    async with registry() as session:
        for ghost in (GHOST, GHOST2):
            assert (
                await _count(
                    session,
                    "SELECT COUNT(*) FROM cli_session_projects WHERE user_id = :g",
                    g=ghost,
                )
                == 0
            )
    assert report.deleted_api_key_rows >= 2


async def test_dispose_failure_does_not_mask_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import src.scripts.cleanup_deleted_users as cleanup_module

    url = f"sqlite+aiosqlite:///{tmp_path / 'z.db'}"
    real_make = cleanup_module._make_engine

    class _BadDispose:
        def __init__(self, real: object) -> None:
            self._real = real

        def __getattr__(self, name: str) -> object:
            return getattr(self._real, name)

        async def dispose(self) -> None:
            raise RuntimeError("synthetic dispose failure")

    monkeypatch.setattr(
        cleanup_module,
        "_make_engine",
        lambda u: _BadDispose(real_make(u)),
    )
    code = await main(["--registry-url", url, "--confirm-db", "homelab", "--report"])
    assert code == EXIT_NO_GO
    assert "dispose failed" in capsys.readouterr().out


async def test_apply_rejects_approving_unknown_id(registry) -> None:
    """Approving an id that is NOT a found ghost (e.g. a live user) aborts —
    live ids can never sneak into the executed delete set."""
    await _seed(registry)
    with pytest.raises(NoGoError, match="plan drift"):
        await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST, ALICE}))


async def test_plan_drift_message_never_leaks_raw_approved_values(registry) -> None:
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's10', 'other ghost', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": GHOST2},
            )
    uppercase_twin = ALICE.upper()
    token_input = "sk-mistakenly-pasted-token"
    with pytest.raises(NoGoError) as excinfo:
        await apply_purge(
            registry,
            is_postgres=False,
            approved=frozenset({GHOST, uppercase_twin, token_input}),
        )
    message = str(excinfo.value)
    assert "plan drift" in message
    assert uppercase_twin not in message
    assert token_input not in message
    assert "sk-***" in message
    assert "unattributed:" in message
    assert GHOST2 in message


async def test_verify_before_and_after_apply(registry) -> None:
    await _seed(registry)
    before = await verify_purge(registry)
    assert before.ghosts
    await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST}))
    after = await verify_purge(registry)
    assert not after.ghosts
    assert not after.api_key_only_orphans
    assert sum(after.ambiguous_rows.values()) == 2


async def test_cross_owner_anomaly_blocks_apply(registry) -> None:
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, seq, title, status, version, created_at) "
                    "VALUES (:o, 's2', 9, 'alive task', 'open', 1, '2026-01-01')"
                ),
                {"o": ALICE},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_projects "
                    "(user_id, session_id, title, status, created_at, updated_at) "
                    "VALUES (:o, 's2', 'alive proj', 'open', '2026-01-01', '2026-01-01')"
                ),
                {"o": ALICE},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_task_dependencies "
                    "(task_id, depends_on_task_id, project_id, user_id, created_at) "
                    "VALUES (3, 2, 7, :o, '2026-01-01')"
                ),
                {"o": ALICE},
            )
    report = await build_report(registry)
    assert not report.go
    assert report.anomalies["dependencies_foreign_rows"] == 1

    with pytest.raises(NoGoError, match="anomalies"):
        await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST}))
    async with registry() as session:
        assert (
            await _count(
                session, "SELECT COUNT(*) FROM cli_session_projects WHERE user_id = :g", g=GHOST
            )
            == 1
        )


async def test_survivor_task_on_ghost_project_blocks_apply(registry) -> None:
    """The tasks_foreign_rows anomaly branch: a LIVE user's task linked to a
    ghost project (SET NULL FK) must abort the apply."""
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, project_id, seq, title, status, version, created_at) "
                    "VALUES (:o, 's2', 2, 1, 'alive task on ghost proj', 'open', 1, "
                    "'2026-01-01')"
                ),
                {"o": ALICE},
            )
    report = await build_report(registry)
    assert report.anomalies.get("tasks_foreign_rows") == 1
    with pytest.raises(NoGoError, match="anomalies"):
        await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST}))


async def test_anomaly_check_scales_beyond_bind_parameter_limits(registry) -> None:
    """#132 review (BLOCKING 1): the anomaly check must survive ARBITRARILY
    many ghost owners. The expanding ``IN :scope`` binds multiplied the owner
    list across four references, so a large but perfectly valid
    reconciliation died on the driver parameter limit (SQLite positional
    variables, asyncpg 32767) — here 4×9001 exceeds SQLite's 32766 default
    and would raise. The temp-table materialization has no per-statement
    parameter budget, and whole-set semantics must survive: the survivor
    reference is still detected no matter how many synthetic owners
    surround the real ghost in the sorted list."""
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, project_id, seq, title, status, version, created_at) "
                    "VALUES (:o, 's2', 2, 1, 'alive task among ghosts', 'open', 1, "
                    "'2026-01-01')"
                ),
                {"o": ALICE},
            )
        synthetic = sorted(str(uuid.uuid4()) for _ in range(9000))
        anomalies = await user_purge._check_cross_owner_anomalies(
            session, sorted([*synthetic, GHOST])
        )

    assert anomalies.get("tasks_foreign_rows") == 1
    assert "dependencies_foreign_rows" not in anomalies


async def test_survivor_dep_on_ghost_project_blocks_apply(registry) -> None:
    """The deps->project CASCADE edge: a LIVE user's dependency row whose
    project_id points at a ghost project must abort the apply."""
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, seq, title, status, version, created_at) "
                    "VALUES (:o, 's2', 1, 'alive a', 'open', 1, '2026-01-01')"
                ),
                {"o": ALICE},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, seq, title, status, version, created_at) "
                    "VALUES (:o, 's2', 2, 'alive b', 'open', 1, '2026-01-01')"
                ),
                {"o": ALICE},
            )
            await session.execute(
                text(
                    "INSERT INTO cli_session_task_dependencies "
                    "(task_id, depends_on_task_id, project_id, user_id, created_at) "
                    "VALUES (3, 4, 2, :o, '2026-01-01')"
                ),
                {"o": ALICE},
            )
    report = await build_report(registry)
    assert report.anomalies.get("dependencies_foreign_rows") == 1
    with pytest.raises(NoGoError, match="anomalies"):
        await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST}))


async def test_api_key_only_orphans_purged(registry) -> None:
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text('INSERT INTO api_key (id, "key", user_id) VALUES (:i, :k, :u)'),
                {"i": "k9", "k": "sk-no-rows-eeee", "u": GHOST2},
            )
    report = await build_report(registry)
    assert GHOST2 in report.api_key_only_orphans
    await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST, GHOST2}))
    async with registry() as session:
        assert (
            await _count(session, "SELECT COUNT(*) FROM api_key WHERE user_id = :u", u=GHOST2) == 0
        )


async def test_null_owner_api_key_is_ambiguous_never_purged(registry) -> None:
    """An api_key row with NULL user_id cannot be attributed to a dead user —
    it must be reported as ambiguous and survive the apply."""
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text('INSERT INTO api_key (id, "key", user_id) VALUES (:i, :k, NULL)'),
                {"i": "k-null", "k": "sk-null-owner-ffff"},
            )
    report = await build_report(registry)
    assert report.ambiguous_rows.get("api_key(null_owner)") == 1
    await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST}))
    async with registry() as session:
        assert await _count(session, "SELECT COUNT(*) FROM api_key WHERE id = 'k-null'") == 1


async def test_token_shaped_key_owner_never_purged_or_printed(
    registry, capsys: pytest.CaptureFixture[str]
) -> None:
    """A key whose user_id is itself an sk- value is unattributable: it must
    survive AND never appear raw in report output."""
    await _seed(registry)
    leaky = "sk-leaky-owner-gg"
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text('INSERT INTO api_key (id, "key", user_id) VALUES (:i, :k, :u)'),
                {"i": "k-leaky", "k": "sk-holder-pp", "u": leaky},
            )
    report = await build_report(registry)
    assert leaky not in report.api_key_only_orphans
    assert report.ambiguous_rows.get("api_key(unattributed_owner)") == 1
    assert leaky not in report.ambiguous_samples
    await apply_purge(registry, is_postgres=False, approved=frozenset({GHOST}))
    async with registry() as session:
        assert await _count(session, "SELECT COUNT(*) FROM api_key WHERE id = 'k-leaky'") == 1


async def test_cli_confirm_db_mismatch_is_no_go(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'x.db'}"
    code = await main(["--registry-url", url, "--confirm-db", "homelab", "--report"])
    assert code == EXIT_NO_GO


async def test_cli_unrecognized_args_never_echo_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'y.db'}"
    base = ["--registry-url", url, "--confirm-db", "sqlite"]
    cases = [
        [*base, "--report", "sk-pasted-token-abc123", "550e8400-e29b-41d4-a716-446655440000"],
        [*base, "--report=sk-leak-explicit-999"],
        [*base, "--confirm=sk-leak-ambiguous-888"],
        [*base, "--report", "--unexpected=prefix,sk-leak-mid-777"],
    ]
    for argv in cases:
        with pytest.raises(SystemExit) as excinfo:
            await main(argv)
        assert excinfo.value.code == 2
        err = capsys.readouterr().err
        assert "sk-leak" not in err and "sk-pasted" not in err, argv
        assert "550e8400-e29b-41d4-a716-446655440000" not in err, argv
        assert "<masked:" in err, argv
    with pytest.raises(SystemExit):
        await main([*base, "--report", "--confrim-ghosts"])
    assert "--confrim-ghosts" in capsys.readouterr().err


async def test_cli_report_output_masks_tokens(registry, capsys: pytest.CaptureFixture[str]) -> None:
    await _seed(registry)
    engine_url = str(registry.kw["bind"].url)
    code = await main(["--registry-url", engine_url, "--confirm-db", "sqlite", "--report"])
    assert code == EXIT_OK
    out = capsys.readouterr().out
    assert TOKEN_GHOST not in out
    assert TOKEN_ALIVE not in out
    assert GHOST in out
    payload = json.loads(out[: out.index("FOUND")])
    assert payload["ghosts"][0]["user_id"] == GHOST


async def test_cli_report_fails_on_anomalies(registry) -> None:
    await _seed(registry)
    async with registry() as session:
        async with session.begin():
            await session.execute(
                text(
                    "INSERT INTO cli_session_tasks "
                    "(user_id, session_id, project_id, seq, title, status, version, created_at) "
                    "VALUES (:o, 's2', 2, 1, 'alive task on ghost proj', 'open', 1, "
                    "'2026-01-01')"
                ),
                {"o": ALICE},
            )
    engine_url = str(registry.kw["bind"].url)
    assert (
        await main(["--registry-url", engine_url, "--confirm-db", "sqlite", "--report"])
        == EXIT_NO_GO
    )


async def test_cli_apply_requires_confirm_ghosts(registry) -> None:
    await _seed(registry)
    engine_url = str(registry.kw["bind"].url)
    assert (
        await main(["--registry-url", engine_url, "--confirm-db", "sqlite", "--apply"])
        == EXIT_NO_GO
    )


async def test_cli_apply_then_verify(registry) -> None:
    await _seed(registry)
    engine_url = str(registry.kw["bind"].url)
    assert (
        await main(
            [
                "--registry-url",
                engine_url,
                "--confirm-db",
                "sqlite",
                "--apply",
                "--confirm-ghosts",
                GHOST,
            ]
        )
        == EXIT_OK
    )
    assert (
        await main(["--registry-url", engine_url, "--confirm-db", "sqlite", "--verify"]) == EXIT_OK
    )
