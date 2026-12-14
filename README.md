<p align="center">
  <img src="assets/banner.svg" alt="Alka-Homelab AI Platform" width="100%"/>
</p>

<h1 align="center">Alka-Homelab AI Platform</h1>

<p align="center">
  Self-hosted AI platform running fully local — Apple Silicon for MLX,
  with a separate WSL2 or macOS stack host recommended.<br/>
  No cloud APIs. No telemetry. Everything on your hardware.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-%3E%3D3.14-7F77DD?style=flat-square&logo=python&logoColor=white"/>
  <img src="https://img.shields.io/badge/FastAPI-0.111-1D9E75?style=flat-square&logo=fastapi&logoColor=white"/>
  <img src="https://img.shields.io/badge/Open_WebUI-chat_UI-534AB7?style=flat-square"/>
  <img src="https://img.shields.io/badge/PGVector-vector_db-1D9E75?style=flat-square"/>
  <img src="https://img.shields.io/badge/MLX--serve-primary_LLM-1D9E75?style=flat-square"/>
</p>

> Start with the [architecture](#architecture) and
> [prerequisites](#prerequisites). The [documentation map](#documentation-map)
> links to setup and operating guides for each part of the system.

---

## Stack

| Layer | Component | Role |
|-------|-----------|------|
| Chat UI | **Open WebUI** :3000 | Multi-user chat, knowledge base, and prompt library; uses MLX for chat and embeddings |
| API | **FastAPI** :8000 | MCP bridge, admin cache status, SearXNG-shape web-search proxy for OWU |
| LLM (primary) | **MLX gateway** :1235 (native) | `mlx_gateway` → official `ddalcu-mlx-serve` on the Metal GPU, one resident model. The pinned engine path and context limits are in [`mlx/mlx.json`](mlx/mlx.json). OpenAI-compatible endpoints: Caddy `/llm/mlx/v1/*` and direct `:1235/v1`. Example chat models: `Qwen_3_8_Flash_Next`, `Qwen4_35B_A3B`, and `Inkling_2_Mini`. See [mlx/README.md](mlx/README.md). |
| Vector DB | **PGVector** (in PostgreSQL) | Stores the embeddings used by Open WebUI's retrieval pipeline |
| Reverse proxy | **Caddy** :80 | LAN access, security headers, rate limits, blocks the retired FastAPI chat surfaces |
| Tunnel | **cloudflared** | Public HTTPS via Cloudflare (PROD overlay — `docker-compose.prod.yml` only) |
| Web search | **SearXNG** :8080 | Open WebUI uses SearXNG directly; MCP clients use the `web_search` tool |
| Coding agent | **OpenCode CLI** | Uses the MLX gateway and the MCP servers. See the [OpenCode guide](opencode/README.md) and [MLX engine request options](mlx/README.md#per-request-engine-fields-suppress_cjk). |
| Image gen | **Forge** :7860 (native) | Optional standalone Stable Diffusion service on the Metal GPU |

---

## Hardware Requirements and Recommendations

For the recommended setup, use two machines: one for MLX inference and one for
the application stack. Connect them over a [private LAN or direct Ethernet](#connect-the-two-hosts).

| Role | Requirements | Recommended hardware |
|------|--------------|----------------------|
| MLX inference host | Apple Silicon Mac with enough unified memory for the selected models and their context, plus SSD space for model files and the cache | **Mac Studio with 128 GB or more of unified memory** |
| Application stack host | Docker with Compose in WSL2 on Windows or in a Linux VM on macOS; access to the inference host over the LAN | **Windows PC with WSL2** or **Apple Silicon Mac mini with Lima**, each with **16 GB or more of system memory** |

The memory figures are recommendations for the two-machine setup. If you use
Lima on the Mac mini, verify that the stack containers can reach the MLX
forwarder. The [macOS stack guide](documentations/MACOS_STACK_SETUP.md) documents
the Docker Desktop variant.

---

## Architecture

**Recommended: use two machines connected over a private LAN.**

1. **Inference host — an Apple Silicon Mac Studio or another Mac with enough
   unified memory.** Keep the AI models on this Mac and run the native
   [MLX gateway](mlx/README.md). Run [`docker-compose.ai.yml`](docker-compose.ai.yml)
   here to provide the LAN entry point through Caddy.
2. **Stack host — a separate WSL2 machine or another Mac.** Run
   [`docker-compose.yml`](docker-compose.yml) here for Open WebUI, FastAPI,
   PostgreSQL, Redis, SearXNG, and stack Caddy. Chat, embeddings, and forwarded
   MLX requests reach the inference Mac over the LAN. For a second Mac, follow
   the [macOS stack setup](documentations/MACOS_STACK_SETUP.md).

Both roles can run on **one Apple Silicon Mac**, but Docker and the rest of the
stack then share unified memory with MLX. That leaves less memory for the GPU
to use for model weights and context. If you colocate both Compose projects,
move Mac Caddy off host ports `80` and `8080`, which the main stack also uses,
and point the stack's MLX forwarder at Mac Caddy's new host port.

The diagram shows the WSL2 variant:

```text
LAN: <STACK_HOSTNAME> ────────────────┐
PROD: <EXTERNAL_DOMAIN> → Cloudflare ─┴─→ WSL2 stack Caddy
                                          ├─→ Open WebUI
                                          ├─→ FastAPI MCP
                                          └─→ WSL host MLX proxy :18080
Open WebUI chat and embeddings ─────────────→ WSL host MLX proxy :18080

WSL host MLX proxy :18080 ─────┐
LAN: <LAN_HOSTNAME> ───────────┴─→ Mac Caddy
                                   ├─→ MLX gateway → mlx-serve on Metal
                                   ├─→ WhisperKit (LAN only)
                                   └─→ Piper (LAN only)
```

- **WSL2:** The main Docker stack uses [`Caddyfile.stack`](caddy/Caddyfile.stack)
  for Open WebUI, MCP, and the MLX proxy route. PostgreSQL, Redis, and SearXNG
  run in the same stack. See the [production setup guide](documentations/PROD_SETUP.md)
  for the Cloudflare connector and the [MCP guide](documentations/MCP.md) for client access.
- **Mac:** [`Caddyfile.ai`](caddy/Caddyfile.ai) routes inference to the native
  [MLX gateway](mlx/README.md) and local traffic to the
  [voice services](documentations/VOICE_ASSISTANT.md). Open WebUI reaches this
  Caddy through the WSL host proxy at `http://host.docker.internal:18080/llm/mlx/v1`.

The stack Caddy returns 404 for the retired `/v1/*`, `/api/v1/translate/*`,
and `/v2/cli/*` routes. See [API Routes](#api-routes) for the active interfaces.

### Connect the two hosts

Use the same LAN or connect the machines directly by Ethernet. On an existing
LAN, use stable private IPv4 addresses or names that resolve to them.
For a direct cable, assign the Ethernet interfaces two addresses on the same
unused private subnet, for example `192.168.50.10/24` on the inference Mac and
`192.168.50.20/24` on the stack host. Avoid automatic `169.254.x.x` addresses
and subnets that overlap Docker or another active network.

Set `LAN_HOSTNAME` in the stack's `.env` to the **inference Mac's** hostname
or IP, and `STACK_HOSTNAME` to the **stack host's** reachable hostname or IP.
Use these same addresses in client profiles. The variables do not create DNS
records; verify that the names resolve from the hosts, clients, and containers
that use them. With WSL2 NAT, make sure Windows forwards the stack's published
port to WSL2 before using the Windows LAN address as `STACK_HOSTNAME`.

Services in the main stack reach each other by name on a private Docker network.

### Source layout (high level)

```
src/
├── api/                  controllers/ (5 routers — health, mcp, mcp_web_search, web_proxy, admin) + owu/
├── interfaces/<domain>/  ABC contracts (admin, api, mcp, owu, web — cli/, completions/, translate/,
│                         language/ are empty stub dirs left over from the deleted CLI pipeline)
├── services/
│   ├── api/                auth, mcp (protocol/session/catalog), mcp_web_search, cache_status
│   └── owu/                OwuKnowledgeService / OwuTokenValidator / OwuRetrievalService — OWU REST bridge
├── common/               DTOs, entities, repositories, models, enums
├── ai/                   SearXNG client
├── core/                 config.py (Pydantic Settings) + security.py (JWT) + api/routers.py (mount table)
├── db/                   alembic, session, pgvector, repositories
├── exceptions/           AppException hierarchy + handlers
├── utils/                context_builder (cache stats for /admin/cache-status),
│                         tiktoken/token counters, web fetch/search cache, sse_heartbeat
└── main.py               FastAPI app entrypoint (thin — real wiring in core/app_factory.py)
```

See [the development instructions](AGENTS.md) for backend rules and current
implementation examples, and [`.opencode/templates/`](.opencode/templates/) for
Python templates.

---

## Quick Start

These steps use an Apple Silicon inference Mac and a separate WSL2 stack host.
To run the stack on a second Mac, see the
[macOS stack setup](documentations/MACOS_STACK_SETUP.md).
For public access to WSL2, see the [production setup guide](documentations/PROD_SETUP.md).

**Before starting MLX:** Download the models you want to serve on the Mac.
The [download template](mlx/download-model-template.sh) is the recommended
starting point. In the `models` section of [`mlx/mlx.json`](mlx/mlx.json),
keep at least one installed model and remove entries for any models you
haven't downloaded. Follow the [model download steps](mlx/README.md#1-download-the-models)
to prepare the files and manifests.

### Prerequisites

- Install Docker with Compose on the stack host.
- Run Mac Caddy with Docker Desktop or Docker with Compose in a Lima VM on the Mac.
- [Connect the two hosts](#connect-the-two-hosts). On WSL2, configure the
  host-side MLX proxy on port `18080` to forward to the inference Mac's
  Caddy port `80`. The existing WSL2 proxy is managed outside this repository.
- Complete the setup below on the Apple Silicon Mac that will run MLX.

### MLX prerequisites on macOS

1. Install [uv](https://docs.astral.sh/uv/) (for example, `brew install uv`).
   From the repository root, run `uv sync` to create the Python >=3.14 `.venv`
   and install the gateway dependencies.
2. Download the macOS ARM64 [mlx-serve release](https://github.com/ddalcu/mlx-serve/releases)
   pinned in [`mlx/mlx.json`](mlx/mlx.json). Install the binary and its `lib/`
   directory at the configured path. If you choose a different location,
   update `backend_binary`, `engine.binary`, and `engine.manifest` in `mlx.json`.
3. Verify the release files, then create the engine manifest. With the shipped
   configuration, run:

   ```bash
   .venv/bin/python mlx/create-engine-manifest.py \
     --binary "$HOME/opt/mlx-serve/v26.12.1/mlx-serve"
   ```

   Review `gpu_wired_limit_mb`, `memory_policy`, and `backend_runtime` together
   so the configured limits suit your Mac's unified memory. For optional log
   rotation, install Homebrew `logrotate` with `brew install logrotate`.

### Start the stack

1. On a fresh checkout, copy `.env.example` to `.env` and fill in the
   [environment variables](#environment-variables).
2. On the Mac, follow the [MLX quick start](mlx/README.md) to download and attest
   the models, set up credentials, and start the gateway. Put the issued Open
   WebUI chat and embedding tokens in the stack host's `.env`. In the Mac's
   Docker environment, start Caddy using [`docker-compose.ai.yml`](docker-compose.ai.yml):

   ```bash
   docker compose -f docker-compose.ai.yml up -d caddy-mlx
   ```

   For an existing installation upgrading to `Caddyfile.ai`, update the
   checkout and Compose file together. Keep the existing Compose project name
   and `MLX_CADDY_IMAGE`, and recreate only `caddy-mlx` during a maintenance
   window by adding `--no-deps --force-recreate` after `up -d`. Then verify an
   [authenticated MLX request](mlx/API_KEYS.md#use-the-key) through Mac Caddy.

3. From the repository root on the stack host, start the stack and check FastAPI:

   ```bash
   docker compose up -d --build
   curl http://localhost:8000/health
   ```

**Open WebUI first-time setup:** See the [admin provisioning guide](documentations/OWU_ADMIN_SEED.md)
if you need to create an administrator. Configure chat and embeddings with
the aliases installed on the Mac. The Compose embedding default is `Qwembedder_3`.

**MCP access** (auth for OpenCode / n8n / smoke curls hitting `/api/v1/mcp`):
sign in to OWU → avatar → Settings → Account → API Keys → create a `sk-...`
key with JWT Expiration = -1, then:

```bash
export ALKA_API_KEY="sk-<32-hex-chars>"   # add to ~/.zshrc
```

The MCP endpoint validates this token against OWU's own `api_key` table —
one key per user, so knowledge-base access and session tasks are scoped
to that OWU account. Model completions use a separate gateway credential:
Open WebUI reaches Mac Caddy via the WSL host proxy; OpenCode uses its configured
gateway route. See [MLX API keys](mlx/API_KEYS.md) for inference credentials.

---

## Services

| Service | Port | Description |
|---------|------|-------------|
| `open-webui` | 3000 | Chat UI, knowledge base, prompt library, multi-user auth |
| `fastapi` | 8000 | MCP bridge, admin cache status, web-search proxy |
| `postgres` | 5432 | Relational store + PGVector extension |
| `caddy` | 80 | LAN + tunnel reverse proxy, rate limits |
| `searxng` | 8080 | Self-hosted web search |
| `redis` | 6379 | Rate limiter + signin lockout store |
| `cloudflared` | — | PROD tunnel only (`docker-compose.prod.yml` overlay) |

Native on the Mac host: **MLX gateway** :1235 (primary LLM inference,
`mlx/mlx-start.sh`) and **Forge** :7860 (Stable Diffusion, standalone).

### Web interfaces

| Interface | URL |
|-----------|-----|
| Open WebUI | `http://localhost:3000` (local) · `http://<STACK_HOSTNAME>` (LAN) · `https://<EXTERNAL_DOMAIN>` (PROD) |
| FastAPI Swagger / Redoc | http://localhost:8000/docs · /redoc |

---

## API Routes

| Method | Path | Auth | Status |
|--------|------|------|--------|
| `GET` | `/health` | None | Live |
| `POST`/`GET` | `/api/v1/mcp` | Bearer (OWU `sk-...`) | Live — MCP over Streamable HTTP, KB/prompts/tools/skills + session tasks |
| `POST`/`GET` | `/api/v1/mcp/search` | Bearer (OWU `sk-...`) | Live — web search only |
| `GET` | `/api/v1/web/searxng-proxy/search` | Internal network only | Live — compatibility endpoint only; OWU's `SEARXNG_QUERY_URL` points DIRECTLY at `http://searxng:8080/search` (`docker-compose.yml`), not here |
| `GET` | `/admin/cache-status` | None (LAN-only by network position) | Live |
| — | `/v1/*`, `/api/v1/translate/*`, `/v2/cli/*` | — | Not mounted; Caddy returns 404 for these retired routes |

Open WebUI chat and RAG use `http://host.docker.internal:18080/llm/mlx/v1`
through the WSL host proxy and Mac Caddy to the MLX gateway on port 1235.
OpenCode uses its separately configured gateway route. See the
[MLX client connection guide](mlx/README.md#connect-a-client).

---

## Subsystems (deep docs)

Use these references for setup and implementation details.

| Subsystem | Summary | Reference |
|---|---|---|
| **MCP endpoints** | `/api/v1/mcp` provides read-only Open WebUI tools and Alka project and task tools. `/api/v1/mcp/search` provides `web_search`. | [MCP guide](documentations/MCP.md) |
| **Context management** | OpenCode handles its own context compaction. Open WebUI uses its built-in compaction, enabled by `ENABLE_CONTEXT_COMPACTION` in Compose. | [OpenCode context compaction](opencode/README.md#context-compaction) · [Compose configuration](docker-compose.yml) |
| **RAG / shared index** | `search_similar` queries Open WebUI's collection retrieval API. Open WebUI manages the vector index. | [Retrieval adapter](src/db/repositories/pgvector_queries.py) |
| **Open WebUI prompts** | Operator reference templates; Open WebUI manages its active prompts and retrieval settings. | [`openwebui/prompts/README.md`](openwebui/prompts/README.md) |
| **OpenCode CLI** | MLX gateway through Caddy or direct host loopback + MCP bridge; agent/subagent roster, prompt/instructions wiring. | [`opencode/README.md`](opencode/README.md) |
| **MLX runtime (primary LLM)** | `mlx_gateway` :1235 → official `ddalcu-mlx-serve` pinned in [`mlx/mlx.json`](mlx/mlx.json), with engine attestation and a model registry. | [`mlx/README.md`](mlx/README.md) |

---

## LAN & PROD access

**LAN** — `<LAN_HOSTNAME>` is the Mac Caddy entry point for
`/llm/mlx/v1/*` and the LAN-only `/stt` `/tts`. The MLX gateway binds
loopback only. OWU/MCP and all other surfaces are served by the WSL2
stack's own Caddy on the WSL2 host.

OWU's internal chat/RAG connection uses the WSL host service
`alka-mlx-proxy.service` and `http://host.docker.internal:18080/llm/mlx/v1`.
This URL is for traffic from Docker to its WSL host. The proxy is installed
on WSL outside this repository. For connection checks, see
[production troubleshooting](documentations/PROD_SETUP.md#troubleshooting).

**PROD** — public HTTPS via Cloudflare Tunnel; cloudflared runs on
WSL2 (`docker-compose.prod.yml` overlay) and forwards to the WSL2
stack's `caddy:80`. Follow the [production setup guide](documentations/PROD_SETUP.md)
on the WSL2 host during an approved maintenance window. The scripts
`scripts/prod-up.sh` and `scripts/prod-down.sh` are for older Lima deployments.

On an existing Compose deployment, retain its `COMPOSE_PROJECT_NAME` if the
checkout moves so Compose continues to find its volumes. Set
`ALKA_STACK_NETWORK_NAME` in `.env.prod` to the existing Caddy bridge if it
differs from `alka-homelab_default`. For a Lima deployment, use
`ALKA_LIMA_INSTANCE` to select the installed VM and `MLX_CADDY_IMAGE` to
select an existing Mac-side image tag until you build the new tag.

Cloudflare terminates TLS. The connector forwards requests to
[stack Caddy](caddy/Caddyfile.stack), which routes Open WebUI, `/llm/mlx/v1/*`,
and both MCP endpoints. Caddy rate-limits sign-in, MCP, and MLX over the tunnel.
It returns 404 for tunnel requests to `/api/v1/auths/signup` and
`/api/v1/auths/ldap`, and blocks retired FastAPI routes on both LAN and PROD.

| Layer | Protection |
|-------|------------|
| LAN-only filter | Caddy blocks non-RFC-1918 peers (403) on LAN-restricted routes |
| Rate limits | signin 60/min/IP · `mcp_flood`/`llm_flood` 180/min/IP on tunnel · app limiter 100/min/identity on authenticated FastAPI routes |
| Auth | MCP requires an Open WebUI API key and `X-Homelab`; the MLX gateway validates [its own API keys](mlx/API_KEYS.md) |
| Security headers | HSTS, CSP, X-Frame, X-Content, Referrer, Permissions-Policy |

---

## Environment Variables

See [`src/core/config.py`](src/core/config.py) for FastAPI settings and
[`.env.example`](.env.example) for the stack's environment variables.

### Required — no default, deploy fails or degrades without these

| Variable | Used by | Notes |
|----------|---------|-------|
| `POSTGRES_PASSWORD` | PostgreSQL, Open WebUI | Required; no default password |
| `DATABASE_URL` | FastAPI, Alembic | Required; use the PostgreSQL credentials below |
| `SECRET_KEY` | JWT signing | At least 32 characters of high-entropy input; startup rejects the old placeholders |
| `WEBUI_SECRET_KEY` | Open WebUI | Open WebUI's own signing key |
| `SEARXNG_SECRET_KEY` | SearXNG | Separate secret for the search service |
| `HOMELAB_HEADER_VALUE` | Caddy header check for MCP | Set a deployment-specific value in `.env` and supply the same value to both MCP clients |

### Generating local secrets

Run this command separately for the Postgres password, each signing or search
secret in the table, and `HOMELAB_HEADER_VALUE`. Use a fresh value for each
setting in each deployment.

```bash
python -c "import secrets; print(secrets.token_urlsafe(40))"
```

Set `DATABASE_URL` in `.env` using the same user, password, and database name
as `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB`. For FastAPI in
Compose, use the `postgresql+asyncpg` scheme and the endpoint `postgres:5432`.
Compose builds both Open WebUI connection URLs from `POSTGRES_*` automatically.
Use URL-safe values for those variables: Compose inserts them into the URLs without encoding.
The password generator above produces a URL-safe value.

For the [MLX admin pair](mlx/README.md#admin-and-client-credentials), generate
two separate values for `MLX_API_KEY` and `ALKA_MLX_HEADER_VALUE` on the gateway
host, then import them with `mlx-keys.py import-admin`. For a client token, use
the key issued by Open WebUI or `mlx-keys.py add`, as appropriate. For
`CF_TUNNEL_TOKEN`, copy the token issued by Cloudflare. Keep these values in
your local environment and out of version control.

### Commonly adjusted

| Variable | Default | Description |
|----------|---------|-------------|
| `CORS_ORIGINS` | `localhost:3000,localhost:8000` | Comma-separated exact origins — `*` is rejected at startup |
| `DEBUG` | `false` | SQLAlchemy query logging |
| `LOG_LEVEL` | `INFO` | Application log level |
| `RATE_LIMIT_ENABLED` / `RATE_LIMIT_PER_MINUTE` | `true` / `60` | Per-identity sliding window |
| `ALKA_STRICT_PEER_CHECK` | `true` | `X-OpenWebUI-User-Id` header trust — restrict to resolved container IPs, not any RFC-1918 peer |

The MLX gateway runtime is configured in `mlx/mlx.json` (`backend_runtime`).

---

## Operations

### Start / stop

```bash
docker compose up -d                            # start all services
docker compose stop                             # stop, keep volumes
docker compose down                             # remove containers, keep volumes
docker compose down -v                          # full reset — destroys all data

docker compose up -d --force-recreate fastapi   # reload after code / .env change
docker compose up -d --build fastapi            # rebuild after pyproject.toml change

docker logs alka-homelab-fastapi-1 --tail 50
```

> Run the production Compose commands on the WSL2 host. The Lima VM on the Mac
> runs Mac Caddy; use `limactl shell alka-homelab -- docker ...` to inspect it.

Image rebuilds can leave unused build cache in Lima. Check disk usage with
`docker system df` inside the VM. If you need to reclaim build cache, prune it;
later builds will recreate the layers they need:

```bash
limactl shell alka-homelab -- docker builder prune -af
```

### Database migrations (Alembic)

Migrations live in [`src/db/versions/`](src/db/versions/README.md) and run **automatically on container
startup** via `src/scripts/db_migrate.sh`. FastAPI manages its own tables;
Open WebUI manages its tables independently.

New installations default to the `homelab` database. When reusing an initialized
PostgreSQL volume, configure its existing database name and credentials in
`POSTGRES_*` and `DATABASE_URL`. Changing these variables does not rename the
database or rotate the password in an initialized volume.

```bash
docker exec alka-homelab-fastapi-1 uv run alembic -c src/db/alembic.ini upgrade head
docker exec alka-homelab-fastapi-1 uv run alembic -c src/db/alembic.ini current
```

For local migration generation, set `DATABASE_URL` to a host-reachable
connection (use `localhost` for the published Compose port) and set `SECRET_KEY`.
Then run:

```bash
uv run alembic -c src/db/alembic.ini revision --autogenerate -m "describe_change"
```

### Development (local, without Docker)

```bash
uv sync
uv run uvicorn src.main:app --reload --port 8000
uv run pytest tests/ -v
uv run ruff check src/ tests/ --fix
uv run mypy src/
```

### Tests

| Surface | Where | Hits real services? |
|---|---|---|
| **Default test suites** | `tests/` and `mlx/tests/` (`uv run pytest`) | No external stack required |
| **PostgreSQL registry** | [PostgreSQL functional tests](tests/functional_pg/README.md) | Opt-in test database |
| **Open WebUI** | [Open WebUI functional tests](tests/functional_owu/README.md) | Opt-in running stack |

See the functional test guides for the environment variables that enable each
suite. For static security scanning, see the [Bearer guide](bearer/README.md).

### Troubleshooting

| Symptom | Fix |
|---|---|
| MLX gateway unreachable from Docker | `./mlx/mlx-start.sh start`; check `curl http://127.0.0.1:1235/health` and `~/Library/Logs/alka-homelab/mlx-serve.log` |
| MCP returns 401 | Verify `ALKA_API_KEY` matches an active row in OWU `api_key` table |
| PGVector dimension mismatch | Check OWU's collection config — the stack uses OWU's vector store |
| Production site is unavailable | Check the Cloudflare connector and stack Caddy on WSL2. See [production troubleshooting](documentations/PROD_SETUP.md#troubleshooting). |
| Hitting `/v1/*`, `/v2/cli/*`, or `/api/v1/translate` returns 404 | Expected — deliberately blocked at Caddy, see Architecture above |

---

## Documentation map

| Doc | Topic |
|---|---|
| [`AGENTS.md`](AGENTS.md) | Development rules and current backend examples |
| [`.opencode/AGENTS.md`](.opencode/AGENTS.md) | Graphify workflow for tracing dependencies |
| [`.opencode/CODE_STYLE.md`](.opencode/CODE_STYLE.md) | Code style conventions |
| [`.opencode/templates/`](.opencode/templates/) | Python templates for backend layers |
| [`documentations/MCP.md`](documentations/MCP.md) | MCP tools, authentication, and client configuration |
| [`documentations/OWU_ADMIN_SEED.md`](documentations/OWU_ADMIN_SEED.md) | Create or promote Open WebUI administrators |
| [`documentations/PROD_SETUP.md`](documentations/PROD_SETUP.md) | Configure, verify, and troubleshoot Cloudflare Tunnel on WSL2 |
| [`documentations/MACOS_STACK_SETUP.md`](documentations/MACOS_STACK_SETUP.md) | Run the main Docker stack on a second Mac instead of WSL2 |
| [`documentations/VOICE_ASSISTANT.md`](documentations/VOICE_ASSISTANT.md) | Set up WhisperKit speech recognition and Piper text-to-speech |
| [`opencode/README.md`](opencode/README.md) | Configure OpenCode, model providers, and MCP clients |
| [`mlx/README.md`](mlx/README.md) · [`mlx/API_KEYS.md`](mlx/API_KEYS.md) | Run the MLX gateway and manage client keys |
| [`openwebui/prompts/README.md`](openwebui/prompts/README.md) | Open WebUI prompt references |
| [`src/db/versions/README.md`](src/db/versions/README.md) | Database ownership and migration history |
| [`tests/functional_pg/README.md`](tests/functional_pg/README.md) · [`tests/functional_owu/README.md`](tests/functional_owu/README.md) | Run opt-in PostgreSQL and Open WebUI test suites |
| [`bearer/README.md`](bearer/README.md) | Run static security scans |

## License

Copyright 2026 Patrik Švančara.

Alka-Homelab's original code and documentation are licensed under the
[Apache License, Version 2.0](LICENSE).

Alka-Homelab is a self-hosted AI system with its own FastAPI backend and
[MLX inference gateway](mlx/README.md). It integrates inference engines and
tools such as `mlx-serve` and SearXNG. [Open WebUI](https://github.com/open-webui/open-webui)
provides the browser interface for chat, knowledge bases, and prompts.
[OpenCode](opencode/README.md) is a terminal interface that can use the gateway
and Alka-Homelab's MCP services.

Third-party components retain their own licenses. The default stack pulls the
official Open WebUI v0.11.4 Docker image, keeps its original branding, and
applies integration patches inside the container at startup.
Alka-Homelab is not affiliated with or endorsed by Open WebUI.
See [Third-Party Notices](THIRD_PARTY_NOTICES.md) for details.
