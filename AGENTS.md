# Alka-Homelab development instructions

## Code style

Before writing or changing code, read and follow the project's
[`CODE_STYLE.md`](CODE_STYLE.md). Apply its formatting, naming, and commenting
rules to the code you add or modify.

## Template map

Open the linked file for each applicable row before writing code. For example,
an HTTP endpoint with a new request and response model calls for the controller
template and both model templates. Code locations are relative to the repository root.

| If you are adding or changing…                         | Open this template                                                                                         | Where the code belongs                                               |
| ------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| An HTTP endpoint or controller                         | [`controller.template.py`](templates/controller.template.py)                                               | `src/api/controllers/`                                               |
| A service interface or method contract                 | [`service_interface_template.py`](templates/service_interface_template.py)                                 | `src/interfaces/<domain>/`                                           |
| Application logic in a service                         | [`service_template.py`](templates/service_template.py)                                                     | `src/services/` under the relevant domain                            |
| A SQLAlchemy model for a database table                | [`entity_template.py`](templates/entity_template.py)                                                       | `src/common/db/entity/`                                              |
| A database query or persistence operation              | [`repository_template.py`](templates/repository_template.py)                                               | `src/db/repositories/`                                               |
| Several writes that must succeed or roll back together | [`transaction_template.py`](templates/transaction_template.py)                                             | The owning service                                                   |
| A model for data received by the API                   | [`models/request_template.py`](templates/models/request_template.py)                                       | `src/common/api/request/`                                            |
| A model for data returned by the API                   | [`models/response_template.py`](templates/models/response_template.py)                                     | `src/common/api/response/`                                           |
| A model reused across API requests or responses        | [`models/shared_model_template.py`](templates/models/shared_model_template.py)                             | `src/common/api/shared/`                                             |
| How an application model is serialized                 | [`serialization/serializer_provider_template.py`](templates/serialization/serializer_provider_template.py) | Reuse the existing `SerializerProvider`; the template is a reference |

### Current examples

- HTTP and service wiring: [cache-status controller](src/api/controllers/admin_controller.py),
  [service contract](src/interfaces/admin/i_cache_status_service.py),
  [service](src/services/api/cache_status_service.py), and
  [response model](src/common/api/response/cache_status_response.py).
- Persistence and atomic updates:
  [session task repository](src/db/repositories/session_task_repository.py)
  and [task lifecycle service](src/services/api/mcp/task_lifecycle_service.py).

## graphify — dependency graph (READ THIS BEFORE GREPPING FOR DEPENDENCIES)

This repo has a prebuilt knowledge graph in `graphify-out/graph.json` (scan root: repo root
with `.graphifyignore` exclusions; output dir git-ignored). It maps classes/functions and
their edges — use it INSTEAD of grep when answering "what depends on X", "what breaks if I
change Y", "how does A reach B".

### Answering dependency questions

```bash
graphify explain "<Symbol>"          # all neighbors of a class/method (callers, imports, usages)
graphify path "test_model_chat_env_override" "Settings"   # shortest dependency path between two symbols
graphify query "<question>"          # BFS over the graph; add --budget <tokens> to cap output
```

Prefer these first; fall back to grep only for string literals, config keys, or reflection
edges the AST cannot see.

### Keeping the graph fresh

- Git hooks are installed (`graphify hook install`): post-commit, post-checkout,
  post-merge, post-rewrite auto-rebuild code edges (AST only, no LLM, no tokens).
- After `git pull` the post-merge hook already updated the graph; if it did not run
  (e.g. hooks skipped), run: `graphify update` (no args — it reuses the saved scan root,
  the repo root; always run it from the repo root).
- **Branch switching (epic ↔ master):** rely on the post-checkout hook. If the graph looks
  stale after a big switch, run `graphify update` — it is incremental (re-extracts only
  changed/new files, prunes deleted). NEVER use `--cluster-only` after a branch switch:
  branch diffs change EDGES, and `--cluster-only` only re-clusters existing edges.
- Workflow: keep the graph live on `master` (hooks do this automatically). On an epic
  branch it may lag; refresh it once before review/merge with `graphify update`.
- We only need `graph.json` for query/explain/path. The CLI/hooks may still regenerate
  `graph.html` — it is git-ignored and safe to delete; use `--no-viz` on full builds.
- After large refactors that DELETE many classes, `graphify update --force` may be needed
  (the shrink guard refuses to write a smaller graph without it).

### Exclusions

`.graphifyignore` (repo root, gitignore syntax) keeps rebuilds cheap: `dist/`,
`node_modules/`, `__pycache__/`, `.venv/`, `.mypy_cache/`, `.pytest_cache/`, `.ruff_cache/`,
`.coverage`, `logs/`, `.github/`, `package-lock.json`, `uv.lock`, and secret/credential
material (`.env`, `.env.prod`, `.env.*`, `*.pem` — banned from the graph).
`tests/` IS included on purpose — finding dependent tests is the primary use case.

### Output hygiene

- Exactly ONE output dir: `<repo-root>/graphify-out/` (git-ignored via `graphify-out/`).
- Never commit anything from it; never let a run create `src/graphify-out/` — run graphify
  commands from the repo root.
- `graphify update` keeps a dated snapshot dir (`graphify-out/YYYY-MM-DD/`) as a
  rollback backup — also git-ignored, safe to prune manually.
