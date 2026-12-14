# OWU functional tests

End-to-end tests that hit a **running** Open WebUI stack and
validate that the REST API matches what the shared
PostgreSQL actually holds.

See the [project test overview](../../README.md#tests) for the other suites.

These tests are intentionally **skipped by default** — they only run when
`OWU_ADMIN_TOKEN` is set. The parent `tests/conftest.py` rewires
`DATABASE_URL` to in-memory SQLite for unit tests, so this suite uses its
own `OWU_DB_URL` env var to avoid collision.

## Required environment

| Variable           | Default                                                   | What it does                                |
|--------------------|-----------------------------------------------------------|---------------------------------------------|
| `OWU_ADMIN_TOKEN`  | _(unset → tests skipped)_                                 | Bearer token for the admin user             |
| `OWU_BASE_URL`     | `http://localhost:3000`                                   | OWU base URL                                |
| `OWU_DB_URL`       | `postgresql://user:password@localhost:5432/homelab`        | asyncpg connection string                   |
| `OWU_CONTAINER`    | `open-webui`                                              | container name for log capture              |
| `OWU_LIMA_VM`      | `ALKA_LIMA_INSTANCE` or `alka-homelab`                     | Lima instance for optional log capture      |

## Get the admin token

Create an admin API key in the OWU UI under
**Settings → Account → API Keys → New Key** and export it as `OWU_ADMIN_TOKEN`.

## Run the suite

```bash
# Just the OWU functional tests, with log capture visible in stdout
uv run pytest tests/functional_owu/ -s -v

# Filter to one module
uv run pytest tests/functional_owu/test_kb_files.py -s -v
```

The `owu_logs` fixture appends the OWU container logs emitted *during* each
test to the test report — so a failed assertion does not require a second
`docker logs` call to find the root cause.

## What the suite covers

| File                       | Purpose                                                                                                  |
|----------------------------|----------------------------------------------------------------------------------------------------------|
| `test_kb_collection.py`    | List KBs / get detail / no orphans. Pins the contract that admin sees every `knowledge` row.             |
| `test_kb_files.py`         | List files inside a KB, get file detail, get extracted content. **The currently-broken path.**           |
| `test_tools.py`            | List tools, create a minimal noop tool, fail loudly on invalid Python — surfaces the real save error.    |
| `test_db_invariants.py`    | Schema sanity (alembic version, missing columns), FK integrity, pgvector presence — DB-only, no OWU API. |

## Expected current results

Before any fix is applied, running this suite should:
- **FAIL** `test_db_invariants::test_alembic_version_is_vanilla_owu_revision` — proves the migration chain is broken.
- **FAIL** `test_db_invariants::test_knowledge_file_has_directory_id_column`
- **FAIL** `test_db_invariants::test_knowledge_directory_table_exists`
- **FAIL** `test_kb_files::test_list_files_in_each_knowledge_matches_db` — proves the user-visible symptom.
- **FAIL** `test_tools::test_create_minimal_tool_persists` — surfaces the actual save error in the response body.
- **FAIL** `test_db_invariants::test_pgvector_has_embeddings_for_at_least_one_kb_file` — separate embedding-pipeline issue.

Once the alembic chain is repaired and the upload pipeline re-runs, all
tests in this directory should pass green.
