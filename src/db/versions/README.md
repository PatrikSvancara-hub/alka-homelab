# src/db/versions — Alembic Migration History

See the [project README](../../../README.md#database-migrations-alembic)
for the stack's migration commands.

## Table ownership

Open WebUI and the Alka-Homelab FastAPI backend share a PostgreSQL database.
Each uses its own Alembic chain and version table:

| Version table | Owner | Default? |
|---|---|---|
| `alembic_version` | Open WebUI | yes (Alembic default) |
| `alka_alembic_version` | FastAPI | no — pinned via `version_table = ...` in `src/db/alembic.ini` |

| Table | Owner | Created by |
|---|---|---|
| `chat_sessions`, `messages`, `knowledge`, `document_chunk`, ... | Open WebUI | Open WebUI startup migrations |
| `users` | FastAPI | Alembic migration `q9r0s1t2u3v4` (no longer `Base.metadata.create_all`) |
| `cli_conversation_summaries`, `owu_conversation_summaries`, `prompt_translations`, `session_languages`, ... | FastAPI | Alembic migrations in this directory |
| `projects`, `tasks`, `notifications`, `integration_audit_log` | Alka-Homelab (legacy tables) | SQL migrations in [`src/db/versions/alka/`](alka/) |

FastAPI **never** creates or drops tables it does not own.

### Retired local PGVector table

Before PR-3, FastAPI owned the PGVector table created by the
former `setup_collection()`. The metadata and index revisions use
`alka_homelab_docs` for the updated name and prefer the historical table
if both tables exist. Revision `s1t2u3v4w5x6` drops only
the original table; it leaves a separate table under the updated name alone.
Downgrades of these revisions also avoid destructive changes to
`alka_homelab_docs`: once the original table is dropped, its absence does not
establish which table a previous upgrade modified.
RAG now flows through OWU's REST API
(`POST /api/v1/retrieval/query/collection`) and shares OWU's own
`document_chunk` vector store. See the [retrieval adapter](../repositories/pgvector_queries.py).

## Ownership rules for new migrations

1. **Adding a FastAPI-owned table?**
   - Create an Alembic migration in `src/db/versions/`.
   - Use `op.create_table()` for new FastAPI tables.

2. Keep Open WebUI and legacy table definitions in their own migration sets.
   Each system manages its own schema in its own version table.

3. **Need to add a query-only RAG path?**
   - Wire a new method on `IOwuRetrievalService` (or extend
     `OwuKnowledgeService`). Do NOT introduce a new PGVector table
     in this database.

## Migration chain (FastAPI)

```
b5c6d7e8f9a0  add metadata columns to alka_homelab_docs   (no-op on fresh DB)
  └── c6d7e8f9a0b1  add indexes to alka_homelab_docs       (no-op on fresh DB)
        └── i1j2k3l4m5n6  add conversation_summaries   (superseded by t2u3v4w5x6y7 — split per-world)
              └── j2k3l4m5n6o7  add prompt_translations
                    └── k3l4m5n6o7p8  extend prompt_translations
                          └── l4m5n6o7p8q9  add session_languages
                                └── m5n6o7p8q9r0  add reset_recommended_at
                                      └── n6o7p8q9r0s1  add mcp_summaries   (superseded by t2u3v4w5x6y7, table dropped)
                                            └── o7p8q9r0s1t2  drop orphan skill table
                                                  └── p8q9r0s1t2u3  add cli_session_projects + tasks
                                                        └── q9r0s1t2u3v4  create users table
                                                              └── r0s1t2u3v4w5  replace is_superuser with role
                                                                     └── s1t2u3v4w5x6  drop the original PGVector table
                                                                           └── t2u3v4w5x6y7  split conversation_summaries into cli_/owu_ tables, drop mcp_summaries
                                                                                 └── u3v4w5x6y7z8  drop legacy conversation_summaries
                                                                                        └── v4w5x6y7z8a9  add user_id to legacy tasks (guarded when absent)
                                                                                             └── w5x6y7z8a9b0  add user_id to cli_/owu_ session tables
                                                                                                   └── x6y7z8a9b0c1  add user_id to legacy generated_images (guarded when absent)
                                                                                                         └── y7z8a9b0c1d2  add cli_session_prefs
                                                                                                               └── z8a9b0c1d2e3  add engine to prompt_translations
                                                                                                                     └── a1b2c3d4e5f6  drop cli_conversation_summaries
                                                                                                                            └── f6g7h8i9j0k1  add description to cli_session_tasks
                                                                                                                                   └── g7h8i9j0k1l2  add registry versions + events
                                                                                                                                          └── h8i9j0k1l2m3  add idempotent command receipts
                                                                                                                                                └── i9j0k1l2m3n4  add generic registry events
                                                                                                                                                      └── j0k1l2m3n4o5  add task dependencies   ← HEAD
```

The `b5...` / `c6...` migrations are kept for history integrity. They
no-op if neither name for the documents table exists.

The `v4...` and `x6...` revisions preserve historical DDL for legacy
`public.tasks` and `public.generated_images` when those tables exist. Neither
table belongs to the current FastAPI migration chain, so the revisions no-op
on a fresh FastAPI database. In offline `--sql` mode they retain their DDL,
because no target database is available for schema inspection.

## Running migrations

```bash
# Inside the running fastapi container:
bash src/scripts/db_migrate.sh

# Alembic chain only (requires DATABASE_URL pointing to a reachable Postgres):
uv run alembic -c src/db/alembic.ini upgrade head
```

`db_migrate.sh` automatically stamps already-applied revisions on
`DuplicateColumn` / `DuplicateObject` errors so it is safe to run on a
database that was previously migrated by an older Alembic setup.
The FastAPI container runs `db_migrate.sh` at startup. The script runs the SQL
migrations in `alka/` before running Alembic.

When editing files under `src/db/`, use
`docker compose up -d --force-recreate fastapi` rather than `docker restart`;
lima's virtiofs cache can otherwise serve a stale copy at the next boot.
