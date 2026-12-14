# PostgreSQL Registry Tests

This opt-in suite validates FastAPI-owned project/task persistence against a
temporary PostgreSQL database. It complements, but never replaces, the normal
SQLite unit suite.

See the [project test overview](../../README.md#tests) for the other suites.

## Safety Contract

- The suite runs only when `PG_DB_URL` is set.
- `PG_DB_URL` must target exactly `alka_agentic_test`; every other target fails
  before Alembic or test DDL can run.
- Never use `homelab`, Open WebUI's `alembic_version`, or an OWU database.
- The database is provisioned and removed by the operator around a test run.
- Do not put credentials in this document, shell history, or committed files.

## Run

```bash
PG_DB_URL=postgresql+asyncpg://.../alka_agentic_test \
  uv run pytest tests/functional_pg/ -v
```

With `PG_DB_URL` unset, these tests are skipped by the normal `uv run pytest`
command. The suite runs FastAPI's Alembic chain in a child process because the
parent unit-test process is deliberately configured for SQLite.

## Coverage

- FastAPI migration chain and `alka_alembic_version` isolation.
- PostgreSQL `NOW()` paths for task completion and cancellation.
- Task status `CHECK` constraint and project foreign key `ON DELETE SET NULL`.
- Owner-scoped registry retrieval after session resumption.

The suite intentionally does not test multi-connection races yet. Those tests
need a repaired fresh-database migration baseline and a worker-exclusive target.
