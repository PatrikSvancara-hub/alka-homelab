# Alka-Homelab MCP

Alka-Homelab exposes two MCP servers over Streamable HTTP. Use the main
stack's Caddy at `http://<STACK_HOSTNAME>` on the LAN or
`https://<EXTERNAL_DOMAIN>` in production. The Mac MLX gateway is a
separate endpoint.

| OpenCode server | Path | Tools |
|---|---|---|
| `alka` | `/api/v1/mcp` | 8 read-only Open WebUI tools and 13 Alka project and task tools |
| `alka-web-search` | `/api/v1/mcp/search` | `web_search` through SearXNG |

Use the [Open WebUI workspace tools](#read-the-open-webui-workspace) to read
knowledge collections, prompts, tools, and skills. Manage their content in
Open WebUI. Project and task mutations affect Alka's own records.

## Authentication

Both servers require two headers when reached through Caddy:

| Header | Value |
|---|---|
| `Authorization` | `Bearer <Open WebUI API key>`: use your account's `sk-…` key from Open WebUI → Settings → Account → API Keys. |
| `X-Homelab` | The value of `HOMELAB_HEADER_VALUE` configured on stack Caddy. |

FastAPI validates the API key against Open WebUI's database and uses the
associated account ID for Alka project and task access. It forwards the same
key for Open WebUI workspace calls, so those reads are limited to what that
account can access. The Compose default for FastAPI's Open WebUI upstream
in [`.env.example`](../.env.example) is `OPENWEBUI_URL=http://open-webui:8080`.
An MLX gateway key is not an Open WebUI key.

Set `HOMELAB_HEADER_VALUE` in the stack's `.env`, then supply the same value
as `HOMELAB_HEADER_VALUE` to the MCP client alongside `ALKA_API_KEY`.
For example, `HOMELAB_HEADER_VALUE=HOME_LAB` produces `X-Homelab: HOME_LAB`
in a local test. Generate a fresh value for your deployment as described in
[Generating local secrets](../README.md#generating-local-secrets).
If [Cloudflare Access](PROD_SETUP.md#optional-require-cloudflare-access)
protects the public hostname, satisfy its policy as well.

When upgrading an existing deployment, update both MCP client entries and
recreate stack Caddy with the new `.env` setting in the same maintenance
window. Clients sending the previous header receive HTTP `401`. To roll
back, restore the previous Caddy configuration, environment, and client
profiles together.

## Connect OpenCode

The [OpenCode profiles](../opencode/README.md) include connections for both
servers. For a native OpenCode V2 configuration, merge the following servers
into `mcp.servers` in your `opencode.jsonc`. Replace the hostname; for
production, use `https://<EXTERNAL_DOMAIN>` with the same paths.

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "alka": {
        "type": "remote",
        "url": "http://<STACK_HOSTNAME>/api/v1/mcp",
        "oauth": false,
        "protocol": "legacy",
        "headers": {
          "Authorization": "Bearer {env:ALKA_API_KEY}",
          "X-Homelab": "{env:HOMELAB_HEADER_VALUE}"
        }
      },
      "alka-web-search": {
        "type": "remote",
        "url": "http://<STACK_HOSTNAME>/api/v1/mcp/search",
        "oauth": false,
        "protocol": "legacy",
        "headers": {
          "Authorization": "Bearer {env:ALKA_API_KEY}",
          "X-Homelab": "{env:HOMELAB_HEADER_VALUE}"
        }
      }
    }
  }
}
```

In V2, check the connection with `opencode mcp list` or `/mcps`. The
`protocol` setting selects the `initialize` handshake for this server.
See the [OpenCode MCP documentation](https://opencode.ai/docs/mcp-servers)
for settings and tool naming. The names below are the server's JSON-RPC
tool names; OpenCode groups or prefixes them by server.

## Read the Open WebUI workspace

| Tool | Arguments | What it returns |
|---|---|---|
| `owu_list_collections` | None | Names, IDs, and metadata for accessible knowledge collections. |
| `owu_read_knowledge` | `collection_name`; optional `file_filter`, `max_files`, `max_chars_per_file` | Extracted text, filenames, and notices for unread or truncated files. |
| `owu_list_prompts` | None | Prompt template commands, names, IDs, and active status. |
| `owu_get_prompt` | `prompt_id` from `owu_list_prompts` | Full prompt body and metadata, including structured parameters where available. |
| `owu_list_tools` | None | Tool names, IDs, and descriptions. |
| `owu_get_tool` | `tool_id` from `owu_list_tools` | Function specifications and Python source. |
| `owu_list_skills` | None | Skill names, IDs, and metadata. |
| `owu_get_skill` | `skill_id` from `owu_list_skills` | Complete skill instructions and metadata. |

Start with `owu_list_collections` if you do not know the collection's
display name. For example, ask: “Read files with `mcp` in the filename
from the `Alka-Homelab Knowledge Base` collection and summarize the setup.”
Use the collection name from your installation. `file_filter` is a
case-insensitive filename substring. `max_files` defaults to 5 and is
capped at 20; `max_chars_per_file` defaults to 150,000 and is capped at
500,000. Narrow the filter if a response is too large for the model.

MCP reads the plain text Open WebUI extracted when it ingested the file.
Open WebUI's own retrieval pipeline handles vector search. To add or
edit content, use the relevant Workspace section in Open WebUI.
For an existing deployment rerunning
[`src/scripts/migrate_pg_to_openwebui.py`](../src/scripts/migrate_pg_to_openwebui.py),
set `KNOWLEDGE_NAME` to your existing collection's name to reuse it.

## Track and resume work

| Tool | Purpose |
|---|---|
| `create_project` | Create a project and return its ID. |
| `create_task` | Create one task; set `project_id` and `seq` for an ordered project step. |
| `list_projects` | Find projects by scope, status, and optional search keywords. |
| `list_open_tasks` | List open task titles, optionally within a project. |
| `get_open_task_detail` | List open tasks with their descriptions. |
| `list_project_tasks` | List a project's tasks in all states. |
| `get_project_context` | Read project state, ordered tasks and a bounded set of recent work events. |
| `get_task_context` | Read task state, its description, dependency readiness, and recent work events. |
| `add_task_dependency` | Register a prerequisite between two open tasks in the same project. |
| `record_work_event` | Append a decision, evidence, test result, review, or handoff to a single project or task. |
| `list_related_events` | Read recent events with an optional event-type filter and limit. |
| `mark_task_done` | Finish an open task. Finishing the last open task can close its project. |
| `close_project` | Mark a project done explicitly; any open tasks remain open. |

Rows are scoped to the authenticated Open WebUI account. Session-scoped
tools accept `chat_session_id` where advertised. Use the `ses_…` value from
the “Alka chat session:” context line when available. Without a chat
identifier, the tool can fall back to the transport session, which can change
on reconnect. Scripts can set the legacy `X-Session-Id` header deliberately
to select a namespace. Session identifiers do not authenticate the caller.

After `/compact` or a restart, find the project with
`list_projects(scope="all")` when the default session view does not show
it. `list_open_tasks` and `get_open_task_detail` also accept `scope="all"`.
Then use the returned project or task ID with `get_project_context` or
`get_task_context`; use `list_related_events` if the context block is
truncated. Write a new task if the specification changes, since task
descriptions cannot be edited in place.

For mutations that advertise `idempotency_key`, reuse a key only when
retrying the same request after an uncertain result. Verify and record
the outcome before marking a task done. Completed tasks and closed
projects cannot be reopened through MCP. `CLI_TASKS_ENABLED` controls
session work operations that use the feature flag; use `tools/list` for
the advertised schemas.

## Search the web

Call `web_search` on `/api/v1/mcp/search`. Provide `query`, with optional
`language`, `time_range` (`day`, `week`, `month`, `year`), `categories`,
`max_results`, `filter`, and `include_content`. Results include titles,
URLs, and snippets, with dates when available. `filter: false` disables
the snippet-selection step; `include_content: true` requests page text
from top hits. The service defaults to up to 7 results and applies the
per-account `MCP_WEB_SEARCH_RATE_LIMIT_PER_MIN` limit (150 by default).

The current Compose stack configures Open WebUI's own Web Search to use
SearXNG. The `alka-web-search` MCP server is a separate integration for
OpenCode and other configured MCP clients. Open WebUI does not need an
MCP connection to use its built-in Web Search.

## Check the wire protocol

Run the examples from a shell with `ALKA_API_KEY` and
`HOMELAB_HEADER_VALUE` set. Set `STACK_HOSTNAME` for LAN or set `MCP_URL`
to the full production URL. For the search server, set `MCP_URL` to a URL
ending in `/api/v1/mcp/search` and repeat the handshake.

```bash
MCP_URL="${MCP_URL:-http://${STACK_HOSTNAME:?Set the main stack hostname}/api/v1/mcp}"
: "${ALKA_API_KEY:?Set an Open WebUI API key}"
: "${HOMELAB_HEADER_VALUE:?Set the X-Homelab header value}"

mcp_post() {
  curl --silent --show-error --no-buffer --fail-with-body --max-time 30 "$MCP_URL" \
    -H "Authorization: Bearer ${ALKA_API_KEY}" \
    -H "X-Homelab: ${HOMELAB_HEADER_VALUE}" \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    "$@"
}

session_id="$(
  set -o pipefail
  mcp_post -D - -o /dev/null --data-binary \
    '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke-test","version":"1.0"}}}' \
    | awk 'tolower($1) == "mcp-session-id:" { sub(/\r$/, "", $2); print $2 }'
)"
: "${session_id:?No Mcp-Session-Id received; check the URL and both headers}"

mcp_session_post() {
  mcp_post -H "Mcp-Session-Id: ${session_id}" \
    -H 'MCP-Protocol-Version: 2025-06-18' "$@"
}

mcp_session_post --data-binary \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}'
mcp_session_post --data-binary \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
```

The notification returns HTTP `202` with no body. `tools/list` returns an
SSE `data:` event with the JSON-RPC response. On `/api/v1/mcp`, try a
read-only tool using the same shell and session:

```bash
mcp_session_post --data-binary \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"owu_list_collections","arguments":{}}}'
```

## Troubleshooting

| Symptom | Check |
|---|---|
| Plain-text `401 Unauthorized` from Caddy | Verify `X-Homelab` against the deployment's `HOMELAB_HEADER_VALUE` and check for the header on both client connections. |
| FastAPI says `Missing Bearer token` or `Invalid or expired API key` | Verify that the Open WebUI key is active and that the client sends the `Authorization` header. |
| HTML, redirect, `404`, or `405` instead of SSE | Check the exact paths, the main stack hostname, and any Cloudflare Access policy. Both FastAPI endpoints support `POST` for JSON-RPC and `GET` for an authenticated SSE listen stream. |
| An Open WebUI read fails | Check the user's Open WebUI permissions and FastAPI's connectivity to `OPENWEBUI_URL`. Use the correct collection display name or tool, prompt, or skill ID. |
| A project is missing after reconnecting | Check the account and try `list_projects(scope="all")`, then use the returned ID. |
| Search returns a rate-limit error | Wait for the rate-limit window or use results already fetched. Check FastAPI and SearXNG logs if the backend is unreachable. |

On the main stack host, use `docker compose logs --tail=100 fastapi caddy`
to trace server-side failures. On OpenCode V2, check `opencode mcp list`,
then see the [OpenCode troubleshooting guide](https://opencode.ai/docs/troubleshooting)
if the client and wire tests disagree.

## Implementation reference

- [Tool schemas and catalogues](../src/services/api/mcp/catalog.py)
- [Alka tool service](../src/services/api/mcp_service.py) and
  [web-search tool service](../src/services/api/mcp_web_search_service.py)
- [JSON-RPC protocol](../src/services/api/mcp/protocol_base.py) and
  [HTTP transport](../src/services/api/mcp/transport.py)
- [Bearer validation](../src/services/api/api_key_auth.py) and
  [stack Caddy routes](../caddy/Caddyfile.stack)
