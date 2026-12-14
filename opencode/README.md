# OpenCode — Alka-Homelab Integration

OpenCode is a coding agent that supports multiple model providers. This folder
contains profiles for the local MLX gateway over LAN or the production tunnel,
and hybrid examples that keep the primary model local while assigning selected
subagents to a separate provider. OpenAI is one example; the local profiles
do not require an OpenAI account. The MCP servers provide the Open WebUI
bridge, session task tracking and self-hosted web search.

See the [project README](../README.md) for the architecture and prerequisites,
and the [MCP guide](../documentations/MCP.md) for server configuration.

## OpenCode version and configuration compatibility

The OpenCode CLI on the Mac where these profiles are maintained reports
**v2.5.0**. Check the installed version on each client before using a profile:

```bash
opencode --version
```

All profiles in this directory use the native V2 configuration format:
`agents` with `system` / `permissions`, top-level `permissions` and
`policies`, `mcp.servers`, `providers`, `compaction.keep` / `compaction.buffer`,
and model references with `#variant`. The `$schema` URL provides editor
validation; it does not pin the installed OpenCode version.

If you maintain a V1 configuration elsewhere, see the
[V2 migration guide](https://opencode.ai/docs/migrate-v1) before converting it.

The active global configuration and project configurations are merged.
Project settings normally override conflicting global settings, while system
and managed configuration can take precedence. Permission rules and policies
have their own ordering rules; check the linked guides before relying on an
override.

## Config file

| File | Model endpoint | Purpose |
|---|---|---|
| [`opencode.lan.json`](opencode.lan.json) | `http://<LAN_HOSTNAME>/llm/mlx/v1` | Local MLX gateway through LAN Caddy |
| [`opencode.prod.json`](opencode.prod.json) | `https://<EXTERNAL_DOMAIN>/llm/mlx/v1` | Local MLX gateway through the production tunnel |
| [`opencode.openai.json`](opencode.openai.json) | LAN MLX + OpenAI | Example hybrid profile with provider-backed subagents; see [Optional model providers](#4-optional-model-providers) |
| [`opencode.openai.playwright.json`](opencode.openai.playwright.json) | LAN MLX + OpenAI | Same hybrid example, with local browser testing for the `playwright-tests` agent |
| `cli.json` | — | TUI keybind template (global only, not a model profile) |

The `.json` profiles are strict JSON. Keep comments and operational detail in
this README rather than adding commentary to generated/runtime profiles.

OpenCode reads the active global profile from
`~/.config/opencode/opencode.json` (project configs are merged on top of it).
Use one active global profile. Back up or set aside a conflicting `.jsonc`
profile before copying the example you want. Run these commands from the
repository root and choose only one `opencode.json` source:

```bash
mkdir -p ~/.config/opencode
cp opencode/opencode.lan.json     ~/.config/opencode/opencode.json   # LAN
# cp opencode/opencode.prod.json              ~/.config/opencode/opencode.json   # tunnel
# cp opencode/opencode.openai.json            ~/.config/opencode/opencode.json   # hybrid example
# cp opencode/opencode.openai.playwright.json ~/.config/opencode/opencode.json   # hybrid + browser testing
# cp opencode/cli.json                        ~/.config/opencode/cli.json        # optional TUI keybinds
```

`opencode/cli.json` is the terminal-only companion: it binds
`Ctrl+Alt+V` to `session.verbosity.cycle` (transcript detail for every model,
independent of request options) and `Ctrl+Alt+J` to
`session.toggle.exploration_grouping` (unfold grouped tool calls). CLI
settings exist only globally — there is no project-local variant, and they
reload while the TUI runs.

After replacing the global profile, OpenCode reloads it automatically; a model
request already in flight keeps the settings it started with. Use `/reload` to
force a full reload.

The examples set `textVerbosity: "medium"` for `alka-mlx` and, in the hybrid
examples, for `openai`. Its effect depends on the provider and model.
The MLX adapter can send it as a `verbosity` body field, which the tested
`mlx-serve` runtime ignored. How much of the transcript the TUI shows is a
separate, model-independent control: `session.verbosity.cycle`,
`session.toggle.exploration_grouping`, and `session.toggle.thinking` are all
unbound by default — run them from the Ctrl+P palette or bind them in
`~/.config/opencode/cli.json`.

## Architecture

```
OpenCode (TUI on Mac host or LAN PC)
  │
  ├── primary + local subagents
  │     alka-mlx → Caddy /llm/mlx/v1 → native MLX gateway
  │
  ├── optional subagents → chosen model provider
  │
  ├── MCP alka → main stack /api/v1/mcp → FastAPI / Open WebUI
  │
  └── MCP alka-web-search → main stack /api/v1/mcp/search → SearXNG
```

Entry points:

- **Local model completions** — Caddy proxies `/llm/mlx/v1/*` to the
  native MLX gateway. OpenCode shapes the prompt through its built-in
  instructions, `AGENTS.md`, each agent's `system` and local compaction.
- **Optional subagent completions** — OpenCode calls the configured provider
  endpoint using that provider's credentials. The Alka-Homelab Caddy routes
  are only needed for the MLX gateway and MCP services.
- **`mcp.alka`** (`/api/v1/mcp`) — JSON-RPC 2.0 over Streamable HTTP,
  served by FastAPI's `mcp_controller`. Read-only OWU bridge
  (knowledge / prompts / skills) + session task/project tracking.
- **`mcp.alka-web-search`** (`/api/v1/mcp/search`) — one tool,
  `web_search` (self-hosted SearXNG). Its own server so it can be
  toggled / rate-limited independently of the OWU bridge.
- **`mcp.playwright-ui`** — local `@playwright/mcp` process, only in the
  `opencode.openai.playwright.json` profile. That profile also wires the
  `browser_*` permissions (allowed globally, denied for every agent except
  `playwright-tests`) and the `playwright-tests` agent — all three belong
  together.

## Prerequisites

1. The Alka-Homelab main stack is running and reachable for the MCP servers.
2. The Mac Caddy endpoint is reachable from the client when using LAN MLX.
3. The native MLX gateway is running; `/health` on `127.0.0.1:1235` reports
   its state on the Mac.

## 1. Install OpenCode

Use the [official OpenCode V2 installer](https://opencode.ai/v2/install)
or choose an installation method for your platform in the
[OpenCode CLI documentation](https://opencode.ai/docs/#cli).

If `EACCES: permission denied, mkdir '~/.cache/opencode'`:

```bash
sudo chown $(whoami):staff ~/.cache
```

## 2. Place the config

OpenCode merges global and discovered project configuration. For ordinary
settings, project configuration overrides matching global settings; see the
version and compatibility note above for system configuration and
permissions.

Copy the chosen profile as shown in [Config file](#config-file). Update
`providers.alka-mlx.settings.baseURL` and the URLs for `mcp.servers.alka`
and `mcp.servers.alka-web-search` to match your deployment. For LAN access,
`<LAN_HOSTNAME>` is the Mac gateway and `<STACK_HOSTNAME>` is the main stack.
For production, use your own public hostname in place of `<EXTERNAL_DOMAIN>`.

The supplied `{file:./prompts/...}` references are relative to the active
config file. Copy `opencode/prompts/` next to it, or update those paths to
point to your prompt files. `prompts/PENETRATION.md` is not shipped; if you
do not have that prompt, remove the `pentest` entry from your profile copy.

`AGENTS.md` loads by naming convention — the global
`~/.config/opencode/AGENTS.md` and any ambient `AGENTS.md` found from the
current directory up to the project root — regardless of whether the active
profile is `.json` or `.jsonc`. Keep `opencode/AGENTS.md` and
`~/.config/opencode/AGENTS.md` as two identical copies.

## 3. Authenticate

```bash
# MCP — both servers (alka, alka-web-search) use the same two values.
export ALKA_API_KEY="sk-..."     # OWU UI → Settings → Account → API Keys
export HOMELAB_HEADER_VALUE="..." # Same value as the main stack's .env

# MLX gateway profiles; use a dedicated per-user key for each computer.
export MLX_API_KEY="..."
```

- `{env:VAR}` is substituted inside any JSON string in the config; keep keys
  in `headers` rather than hardcoding them in the profile.
- Per-user MLX profiles send only `Authorization: Bearer {env:MLX_API_KEY}`.
  Never copy the gateway's admin `X-Alka-Mlx` credential to a client.
- Both MCP server entries send `X-Homelab` using
  `{env:HOMELAB_HEADER_VALUE}`. Supply this variable to the OpenCode server
  process so it matches the stack Caddy setting.

## 4. Optional model providers

Use a local profile for MLX-only inference. To keep the primary model on MLX
and assign selected subagents to another provider, start with a copy of a hybrid
example and adapt it:

1. Choose a provider from the [OpenCode provider catalog](https://opencode.ai/docs/providers),
   such as Anthropic or Google. For a custom endpoint, define it under
   `providers` with the appropriate runtime package, endpoint, credentials
   and model IDs.
2. In `policies`, keep the wildcard `provider.use` denial and the `alka-mlx`
   allow rule. Replace `openai` in the example's `provider.use` allow rule
   with the new provider ID. Remove the `providers.openai` block if you no
   longer use it. Higher-precedence policies still apply; see the
   [policy guide](https://opencode.ai/docs/policies).
3. Update each selected subagent's `agents.<name>.model` using the exact
   `provider-id/model-id` reference. Append `#variant` only if the new
   model offers that variant. Update `agents.<name>.description` to match
   the new model and provider. Keep the primary model and local subagents
   on `alka-mlx`, and keep the existing tool permissions. If you rename a
   subagent, update the corresponding `subagent` allow rules too.
4. Validate and save the profile. Use `/reload` if you need to force a
   configuration reload. Set up authentication using the provider's
   supported method: for example, `/connect` for a saved account or a
   credential in the OpenCode server environment. See
   [provider accounts](https://opencode.ai/docs/cli/providers).
5. Check in `/models` that the replacement model is available, then run a
   small delegation to confirm that the subagent starts and can use its tools.

The model must support the tools the subagent needs. A remote provider can
receive the brief, project instructions, tool output and any repository
content included in the model request.

### Shipped example: OpenAI

The two `opencode.openai*.json` examples keep `Inkling 2 Mini` as the
primary model and use `openai/gpt-6.1-terra#high-low` and
`openai/gpt-6.2-sol#high-low` for the two optional review subagents. If
using those models with a ChatGPT subscription, select
**OpenAI → Sign in with ChatGPT** from `/connect`. OpenAI API-key billing
is separate. Check model availability in `/models` for your account.

### Using the subagents

The primary agent delegates through the subagent tool. Use the local
Qwen/Inkling subagents when model inference must stay on the Mac. Choose the
optional models according to the analysis or review role you assign them.

## 5. Verify

In the TUI, `/models` includes `Qwen 4 35B` and `Inkling 2 Mini`. If you
enabled another provider, verify that the exact models assigned to your
subagents also appear. `/mcps` should show `alka` and `alka-web-search`
connected independently of which model provider you use.

```
> Write a Python function that returns the current date. Then tell me which model you are.
```

## Running OpenCode without the TUI (V2.5.0)

From the project directory, run an existing agent with automatic permission
approval for this invocation:

```bash
opencode run --agent build --auto --title "Overnight verification" \
  "Run the existing local tests and report failures. Leave source files unchanged."
```

`--auto` auto-approves requests that would normally `ask`, including requests
for `external_directory` access. Explicit `deny` rules and the shell bans in
`policies` still apply. No agent named `auto` is needed. If you want to review
permission requests as they come up, use the TUI without `--auto`.

### Long runs and resuming

The CLI uses the shared OpenCode service by default. Keep the command running
and make sure the model provider (the MLX gateway for local models) remains
available. On macOS, prefix the command with `caffeinate -i` to prevent idle
system sleep while it runs:

```bash
caffeinate -i opencode run --agent build --auto --title "Overnight verification" \
  "Run the existing local tests, report results by stage, and stop when finished."
```

`--auto` controls permission approval, not run duration or recovery. Give long
tasks concrete stages and a stopping condition. If a run stops, find its ID
with `opencode session list` and send the next instruction to that session:

```bash
opencode run --session '<session-id>' --auto "Continue from the last verified step."
```

### Useful flags

| Flag | Use |
|---|---|
| `--auto` | Auto-approve permission requests that are not explicitly denied. |
| `--agent build` | Choose the primary agent for the run. |
| `--model 'alka-mlx/Inkling 2 Mini#xHigh'` | Choose a model and reasoning variant. Quote model names that contain spaces. |
| `--title "Overnight verification"` | Give the session a recognizable title. |
| `--session <id>` / `-s <id>` | Continue a specific session. |
| `--continue` / `-c` | Continue the most recent session. Prefer `--session` when several sessions are active. |
| `--fork` | Fork the session before continuing it. |
| `--worktree=overnight-check` | Start a new session in a named Git worktree to keep its changes separate from the main checkout. |
| `--file <path>` / `-f <path>` | Attach a file to the prompt, such as a task brief. |
| `--format json` | Emit structured events for scripts or CI. |
| `--archived` | Create the session archived so it stays out of normal session lists. |
| `--thinking` | Show thinking blocks in the output. |
| `--standalone` / `--server <url>` | Use a private server or connect to a specific server instead of the shared local service. |

See the official [OpenCode V2 CLI guide](https://opencode.ai/docs/cli)
for `opencode run` and the [permissions guide](https://opencode.ai/docs/permissions)
for approval behavior. For the complete command and flag lists supported by the
installed version, use:

```bash
opencode --help
opencode run --help
opencode session --help
```

## Model — provider `alka-mlx`

| Name | Gateway id | Context | Input budget | Output budget | Tools |
|---|---|---:|---:|---:|---|
| `Qwen 4 35B` | `Qwen4_35B_A3B` | 716800 | 585728 | 131072 | ✅ |
| `Inkling 2 Mini` | `Inkling_2_Mini` | 716800 | 585728 | 131072 | ✅ |
| `Qwen 3.8 Flash Next` (optional) | `Qwen_3_8_Flash_Next` | 262144 | 194560 | 67584 | ✅ |
| `Muse Glimmer 30B` (optional) | `Muse_Glimmer_30B` | 131072 | 98304 | 32768 | ✅ |

Optional MLX models require their own entries in `providers.alka-mlx.models`
and must be available on the gateway.

The top-level default model and the `build`, `plan` and `Coding` primary
agents use Inkling 2 Mini; `pentest` and the playwright profile's
`playwright-tests` agent use Qwen 4 35B. Dedicated Qwen agents retain their
configured model.

### Variants and sampling

`agents.<name>.model` selects a reasoning policy through the `#variant` suffix.
Sampling is model-level and identical across variants; the tiers differ only by
reasoning effort and, for the low/medium tiers, its enforced budget. The
table describes the shipped profiles and the optional MLX model presets.
The shipped profiles explicitly send `min_p: 0`.

| Model | Default | Variants |
|---|---|---|
| `Qwen 4 35B` | `none` | `low` (budget 3072) · `high` (budget 12288) · `xHigh` (backend default) |
| `Inkling 2 Mini` | `xhigh` | `xHigh` only (backend default) |
| `Qwen 3.8 Flash Next` | `none` | `low` (budget 3072) · `medium` (budget 12288) · `xHigh` (backend default) |
| `Muse Glimmer 30B` | `high` | `high` only (backend default) |

| Variant | Thinking | reasoning budget | temperature | top_p | top_k | min_p | presence | repetition |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| default (`none`) | off | — | 1 | 0.95 | 20 | 0 | 0 | 1 |
| `low` | `low` | 3072 | 1 | 0.95 | 20 | 0 | 0 | 1 |
| `medium` | `medium` | 12288 | 1 | 0.95 | 20 | 0 | 0 | 1 |
| `high` | `high` | 12288 | 1 | 0.95 | 20 | 0 | 0 | 1 |
| `xHigh` | `xhigh` | backend default | 1 | 0.95 | 20 | 0 | 0 | 1 |

Per-model `max_tokens`: 131072 (Qwen 4 35B, Inkling 2 Mini), 67584 (Flash Next),
and 32768 (Muse Glimmer 30B).

**Current sampling policy.** The OpenCode MLX model profiles use
`temperature: 1`, `top_p: 0.95`, `top_k: 20`, `min_p: 0`,
`presence_penalty: 0`, `repetition_penalty: 1`, and a per-model `max_tokens`
(131072 for Qwen 4 35B and Inkling 2 Mini, 67584 for Flash Next,
32768 for Muse Glimmer 30B). Changing a reasoning tier must not change
these values. Reasoning depth is controlled by `reasoning_effort` and the
low/medium request budgets, not by variant-specific sampling. This is the
owner-selected operational baseline; it is not yet evidence that the setting
eliminates xHigh explanation errors.

**Inkling 2 Mini uses the same sampling as Flash Next** (`temperature 1`,
`top_p 0.95`, `top_k 20`, `min_p 0`, `presence_penalty 0`,
`repetition_penalty 1`). This is an operational choice rather than the base
model's official sampling (`top_p 1`, `top_k 0`). Its model-specific output
limit remains `max_tokens: 131072`. The profile pins `reasoningEffort: xhigh`
on the model entry: its chat template defaults to effort `0.9` (high) when
`reasoning_effort` is absent, so the profile never relies on an omitted
parameter. The template has no `reasoning_budget_tokens` support — effort maps
to a single number in a system message rendered before the first non-system
message (`Thinking effort level: …`), so the entry deliberately exposes only
the `xHigh` variant, which — like the pinned default — sends just
`reasoning_effort`; no low/medium selector exists for this model. Because the
effort number renders near the front of the prompt, any request that carries a
different effort value invalidates the prefix cache from that message onward —
tool declarations and system messages preceding it still match, everything
after it reprefills. Inkling also inherits
the provider-level `suppress_cjk: true`: CJK-writing tokens are generally
suppressed in its output like for every other `alka-mlx` model, while CJK
input keeps working normally; a task that must emit Chinese, Japanese
or Korean needs `"body": { "suppress_cjk": false }` on the model or variant
(the model/variant body wins over the provider default). The mask is not a
guarantee — exceptions and engine requirements are in `mlx/README.md`
(§ Per-request engine fields: `suppress_cjk`).

**`min_p` is explicitly `0`.** The Flash Next `generation_config.json` omits
`min_p` and the `mlx-serve` v26.11.2 sampler default is `0.0`; explicitly
sending `0` also avoids inheriting a nonzero model-pack default. Historically,
the earlier `0.05` guard existed because
stray CJK and Czech tokens leaked at
temperature 1.0 on the mixed 4/8-bit quantization. Re-verification retracted
the old claim that escalating back to `0.02/0.05` is a proven remedy: `min_p`
is a relative filter (`p_i ≥ min_p × p_max`), so a CJK candidate ranked inside
`top_k=20` with a relative score above the threshold survives it, and a flat
distribution (long context, YaRN extrapolation, quantization noise) makes the
threshold nearly inert. The earlier `0.05` setting (commits
`7e2335d3`/`823e14be`) did not demonstrably stop leaks. A later test
reapplied `0.05`. Flash Next produced no CJK across 20 short fresh-session
prompts (medium variant), but the test had no paired baseline. It did not
establish an improvement over `0.0`, so `min_p` was reverted
to `0.0` per the standing rule (keep only what measurably helps). The
strongest evidence-backed lever remains a targeted CJK token mask — upstream
`ddalcu/mlx-serve` PR #981 (`suppress_cjk`), available in every pinned runtime
since the 26.11.x line and exposed by the gateway (provider default
`suppress_cjk: true`; see `mlx/README.md` § Per-request engine fields).

`max_tokens` is a ceiling for the combined generated reasoning and final
answer. The low and medium budgets are deliberate local overrides; xHigh uses
the backend default reasoning budget. Lower effort is not guaranteed to finish
an agentic task faster because retries can cost more than the saved reasoning.

## Context window — OpenCode budget vs MLX runtime

Flash Next uses its native 262144-token context with default RoPE and
without YaRN. Inkling 2 Mini has a native window of 1048576 tokens.
The engine-wide hard limit in `mlx/mlx.json` is `--ctx-size 716800`; each
OpenCode model block stays inside its registry context — Flash Next
`limit.context: 262144` with `limit.input: 194560` and 67584 reserved output,
Qwen 4 and Inkling `716800` with `585728` input and `131072` output,
and Muse Glimmer 30B
`131072` with `98304` input and `32768` output. The gateway registry
and engine use the same configured ceiling for these models after restart.
OpenCode compacts before the backend hard limit. The SSD prefix
cache accelerates reuse of an unchanged prefix but does not extend the active
context window.

Each profile's `limit.context` must not exceed the gateway registry
budget for that model (`262144` for Qwen 3.8 Flash Next,
`716800` for Qwen 4 and Inkling 2 Mini, `131072` for
Muse Glimmer 30B), and `limit.input` plus the reserved output must fit inside
it — the gateway exposes `/v1/models` with the
live values.

## Agents

### Primary (Tab-selectable) — you drive these

| Agent | Model | `system` | edit / shell | `alka_*` cut |
|---|---|---|---|---|
| `build` | `Inkling 2 Mini` (default) | — (AGENTS.md + OpenCode built-in) | ask / ask | none |
| `plan` | `Inkling 2 Mini` (default) | — (AGENTS.md + OpenCode built-in) | **deny** / ask | none |
| `Coding` | `Inkling 2 Mini` (default) | — (AGENTS.md + OpenCode built-in) | ask / ask | restricted |
| `pentest` | `Qwen 4 35B` (`xHigh`) | `prompts/PENETRATION.md` | ask / ask | none |
| `playwright-tests` (playwright profile only) | `Qwen 4 35B` (`high`) | `prompts/PLAYWRIGHT_TESTS.md` | ask / ask | restricted (no web search) |

The hybrid examples add two provider-backed subagents with their own
permission rules. Primary `permissions` starts with
`{ "action": "subagent", "resource": "*", "effect": "deny" }` and then allows
only the named subagents for that primary.

`build` is the main implementer: it holds project state, applies every
change, and tracks tasks (`alka_create_task` etc.) — full `alka_*` access,
nothing denied.

Use `plan` to investigate and produce a plan, then switch to `build` to
implement it. `plan` denies native file changes with `edit: deny`.
Its `shell` permission is checked separately and defaults to `ask`.

`Coding` is `build` with every `alka_*` tool explicitly `deny`
**except** `alka_list_open_tasks` / `alka_get_open_task_detail` (left
allowed for read-only "what am I
resuming?" visibility, not worth the extra tool-schema cost of the full
OWU bridge + project CRUD + web search). Also `alka-web-search_web_search:
deny`. That still removes the bulk of the MCP tool-schema cost from every
request's `tools` array, at the cost of not being able to touch OWU
knowledge/prompts/skills, create/close projects/tasks, or web-search from
inside the session. Pick `Coding` for a pure implementation session; pick
`build` the moment you need any of those.

### Subagents (invoked via the `subagent` tool)

The two `gpt-*` rows show the models in the shipped hybrid examples.
Other providers can serve those review roles using the setup above.

| Agent | Model | Use for |
|---|---|---|
| `qwen-high-sub` | `Qwen 4 35B` (`high`) | bounded analysis, planning, code review, debugging, revision, or implementation-ready advice |
| `qwen-xhigh-sub` | `Qwen 4 35B` (`xHigh`) | deep root-cause analysis, cross-cutting architecture, large-refactor design, concurrency/security review, or expensive-to-reverse decisions |
| `inkling-xhigh-sub` | `Inkling 2 Mini` (`xHigh`) | bounded independent analysis, difficult diagnosis, architecture review, verification, or delegated implementation |
| `gpt-terra-middle-sub` | `GPT-6.1 Terra` (`high`, variant `high-low`) | independent cloud analysis and repository review |
| `gpt-sol-xhigh-sub` | `GPT-6.2 Sol` (`high`, variant `high-low`) | hardest bounded architecture, security and root-cause reasoning |

All five share `prompts/SUB_AGENT.md`. Subagents remain read-only for
analysis, review and architecture. When the primary explicitly
delegates a concrete file change with clear scope and acceptance criteria,
they may use the edit tool after OpenCode approval. Bash remains limited to
read-only repository inspection and diagnostics. They can also use the
self-hosted web search and fetch authoritative documentation. Before
escalating incomplete context they inspect the repository, instructions,
history and logs available locally. Task/OWU tools and browser automation
remain disabled. External research must not disclose repository
content, internal identifiers, credentials or other private context.

**Workflow:** a primary hits something big or hard → delegates a bounded,
precise brief → the local subagent independently fills discoverable context
gaps → it returns findings, criticism, review or architecture; when the brief
explicitly delegates a concrete edit, it requests approval and applies only
that edit → the primary reviews and integrates the result. Subagents never
touch the task tracker or widen their delegated scope.

### Adding or changing an agent

1. **Primary or subagent?** Primary = Tab-selectable, you drive it.
   Subagent = only reachable when a primary delegates via `subagent` (or an
   explicit `@name`). Analysis / support roles are subagents.
2. **Pick a model** from `providers.alka-mlx.models` or an enabled provider's
   catalog. The exact model reference must resolve on the active backend.
3. **Add the block** under `"agents"`:
   ```jsonc
   "my-agent": {
     "mode": "subagent",
     "model": "alka-mlx/Qwen 4 35B#xHigh",
     "system": "{file:./prompts/SUB_AGENT.md}",
     "permissions": [
       { "action": "edit", "resource": "*", "effect": "deny" }
     ],
     "description": "One or two sentences a primary reads to decide WHEN to delegate here. Be specific — vague descriptions never get picked."
   }
   ```
   `description` is mandatory in practice for subagents.
4. **Persona:** leave `system` unset for AGENTS.md + the built-in
   prompt, or set `"system": "{file:./prompts/NAME.md}"` — a `{file:...}`
   reference is resolved by OpenCode relative to the config directory.
5. **Edit the profile you actually deploy**, validate it as JSON and
   copy it to `~/.config/opencode/opencode.json`. Keep the `alka-mlx` gateway
   settings when changing only the optional subagents.
6. **Verify the model in `/models`**. OpenCode reloads the config on save;
   use `/reload` to force a reload if needed.

## Prompts

| File | Loaded by |
|---|---|
| `AGENTS.md` | every agent — top-level `instructions`, plus the built-in `AGENTS.md` naming convention |
| `SUB_AGENT.md` | all five subagents |
| `PENETRATION.md` | `pentest` |
| `PLAYWRIGHT_TESTS.md` | `playwright-tests` (playwright profile only) |

### `instructions` vs `system`

Confirmed empirically (inspecting raw request bodies through a local echo
proxy):

- **`agents.<name>.system`** — **replaces** OpenCode's entire built-in
  system prompt (identity, tone, tool docs) for that agent. `{file:...}`
  is resolved relative to the config file; a bare string is used
  verbatim. `systemPrompt` is not a real field (silent no-op).
- **`instructions`** (top-level array; plain filenames, absolute paths,
  globs, URLs) — always **appends**, on top of the built-in prompt *or*
  an agent's `system` override. Never wiped by a per-agent override.
- **`AGENTS.md`** loads by a separate built-in convention (project
  `AGENTS.md` traversed upward from cwd, then
  `~/.config/opencode/AGENTS.md`) regardless of `instructions`. Listing
  it in `instructions` is redundant, not the reason it loads.
- **Relative paths in `instructions` resolve against the cwd OpenCode
  was launched from**, not the directory of the active
  `opencode.json`. A resolution miss is silent. For a global rules
  file, use an absolute path; reserve relative paths for files meant to
  travel with a project. This is why `opencode/AGENTS.md` and
  `~/.config/opencode/AGENTS.md` must be kept as two identical copies —
  each loads via the naming convention, next to its own `opencode.json`.

## MCP servers

Auto-discovered via `tools/list` on session start — that handshake itself
costs no model tokens. But every tool an agent's `permissions`
config leaves enabled still gets its JSON schema sent in the `tools`
array on **every** completion request to that agent, whether or not it's
ever called — that *is* a real, per-turn prompt-token cost, roughly
proportional to how many tools are enabled (see `Coding` vs `build` above).
"No baseline cost" only means the MCP connection/discovery step is free,
not that an enabled tool is free to carry.

### `mcp.alka` (`/api/v1/mcp`)

**OWU read-only bridge** (via OWU REST — nothing is written to OWU):
`alka_owu_list_collections`, `alka_owu_read_knowledge`,
`alka_owu_list_prompts`, `alka_owu_get_prompt`,
`alka_owu_list_tools`, `alka_owu_get_tool`,
`alka_owu_list_skills`, `alka_owu_get_skill`.

**Session tasks / projects** (Postgres — survive a compaction, a restart
and a `/sessions` resume): `alka_list_projects`, `alka_create_project`,
`alka_create_task`, `alka_mark_task_done`, `alka_list_open_tasks`,
`alka_get_open_task_detail`, `alka_list_project_tasks`,
`alka_get_project_context`, `alka_get_task_context`,
`alka_record_work_event`, `alka_list_related_events`,
`alka_add_task_dependency`, `alka_close_project`.

Rows belong to the **account**, not the connection. Anything addressed by
an explicit `project_id` / `task_id` works from any later session;
`alka_list_projects` (default `scope="session"`, `scope="all"` for the
whole account) is the way back to those ids after a restart, which mints
a new MCP session id. Only `alka_list_open_tasks` is session-scoped.

Only primaries reach these — every subagent has `alka_*` disabled.

### `mcp.alka-web-search` (`/api/v1/mcp/search`)

One tool: `alka-web-search_web_search` — self-hosted SearXNG with an
intent heuristic controlling snippet length / page-content append.
Disabled for the `playwright-tests` agent; allowed for primaries and for
all five subagents.

### `mcp.playwright-ui` (local, playwright profile only)

`@playwright/mcp@0.0.79 --caps=testing,vision,devtools`. Observation /
assertion tools (`browser_snapshot`, `browser_take_screenshot`,
`browser_verify_*`, tracing/video) are allow-listed; interaction and
`browser_run_code_unsafe` stay at `ask`. Used by `playwright-tests`;
`browser_*` is disabled for every other agent in that profile.

## Web search

The built-in OpenCode `websearch` tool (Exa hosted) is **off** — every
profile denies the `websearch` action in `permissions`. Web search goes
through the MCP `alka-web-search_web_search` tool instead. `webfetch`
(direct URL) stays enabled for primaries, allowed for subagents.

## Context compaction

**No OpenCode plugins are wired** — the `plugins` key is absent from all
profiles. Context is managed entirely by OpenCode's built-in `compaction`
block:

```jsonc
"compaction": {
  "auto": true,        // compact when the window fills
  "keep": { "tokens": 19000 },  // recent tail kept verbatim after a compaction
  "buffer": 1024,      // free-token buffer held during the summarise call
  "background": false  // write the summary only when compaction is due
}
```

**Mechanism** (OpenCode V2):

- **Trigger** — before a request exceeds the model's input budget (the
  window is `limit.input`, capped at `limit.context`), OpenCode summarizes
  the older conversation and keeps the most recent turns, up to
  `compaction.keep.tokens`, verbatim beside the summary.
- Older history → **one** AI-generated summary (objective, decisions,
  completed / active work, blockers, next steps, relevant files), stored as
  an assistant message with the summary flag.
- The recent turns stay verbatim — mildly lossy: long tool outputs are
  capped and attachments become short descriptions; the last user message
  is always replayed.
- Later compactions **update** the existing summary using the conversation
  since that checkpoint.
- `background` (default `true`) writes the summary ahead of time so
  automatic compaction does not wait for it; the profiles set it to
  `false` to keep the summary write synchronous.

**Settable fields (V2):**

| Field | Type / default | Effect |
|---|---|---|
| `auto` | bool / `true` | enable auto-compaction |
| `background` | bool / `true` | write the summary ahead of time so compaction does not pause the session |
| `keep.tokens` | int / `15000` | token cap on the verbatim tail kept beside the summary |
| `buffer` | int or `"N%"` / `"15%"`, at least 16k | share of the model's window kept free before compaction starts |

> **`@tarquinen/opencode-dcp` (dynamic context pruning) was evaluated and removed.**
> It worked, but: (a) the project is in maintenance mode — the
> author's context-management work moved to a separate proxy (Sleev); (b) a
> documented history of breakage on `@ai-sdk/openai-compatible` providers
> ([issue #367](https://github.com/Opencode-DCP/opencode-dynamic-context-pruning/issues/367)
> — duplicate system message / assistant-prefill), which is exactly this
> provider; (c) every mid-context prune invalidates the local MLX prefix cache →
> recurring re-prefill, whereas built-in `compaction` invalidates it once per
> threshold. V2 has no `prune` field — recent context is retained by
> `keep.tokens`. `~/.config/opencode/dcp.jsonc` deleted.

## Graphify

[Graphify](https://pypi.org/project/graphifyy/0.9.97/) is an optional tool for
finding callers and tracing dependencies in this repository. A code-only
graph uses local parsing and needs no API key or MCP server.

With Python >=3.14 and [uv](https://docs.astral.sh/uv/), run from the repository root:

```bash
uv tool install "graphifyy==0.9.97"
graphify . --code-only
graphify explain "Settings"
graphify query "How does configuration reach the API?"
```

The [OpenCode skill](../.opencode/skills/graphify/SKILL.md) and
[plugin](../.opencode/plugins/graphify.js) are already included in the repository.
Once the graph exists, OpenCode can use it when answering questions about the
codebase. The output lives in the git-ignored `graphify-out/` directory.

Run `graphify update` to refresh the graph. Use `graphify hook install` only
if you want automatic updates from local Git hooks. See the
[contributor workflow](../.opencode/AGENTS.md) and
[license notices](../THIRD_PARTY_NOTICES.md#graphify-0997).

## Smoke test (no TUI)

Set `LAN_HOSTNAME` to the Mac gateway before running this check. Use the
credentials required by your MLX deployment; see [MLX API keys](../mlx/API_KEYS.md).

```bash
curl -s "http://${LAN_HOSTNAME}/llm/mlx/v1/chat/completions" \
  -H "Authorization: Bearer ${MLX_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"model":"Inkling_2_Mini","messages":[{"role":"user","content":"hello"}],"stream":false}' \
  | python3 -m json.tool
```

## Setup on a LAN PC

Follow [Install OpenCode](#1-install-opencode) on the client first.

```bash
# Mac's IP (on the Mac):  ipconfig getifaddr en0   (Wi-Fi) / en1 (Ethernet)

# On the PC: copy the chosen profile to
# ~/.config/opencode/opencode.json,
# then if .local doesn't resolve, change baseURL:
#   "baseURL": "http://<mac-studio-ip>/llm/mlx/v1"

# Use a dedicated MLX user key issued for this PC, not the gateway admin key.
export MLX_API_KEY="mlx-..."
export ALKA_API_KEY="..."
opencode
```

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `401` on MLX completions | `MLX_API_KEY` missing, expired, or revoked | set the dedicated user key and restart OpenCode |
| Optional subagent cannot start | Provider is blocked, credentials are missing, or the model reference is unavailable | Check `provider.use`, connect the chosen provider if required and verify the exact model in `/models` |
| `EACCES … ~/.cache/opencode` | `.cache` owned by root | `sudo chown $(whoami):staff ~/.cache` |
| `/mcps` shows a server with 0 tools | `ALKA_API_KEY` unset/expired | re-export, restart OpenCode (both `alka`/`alka-web-search` MCP servers share the key) |
| Config edits ignored | a higher-precedence configuration or policy overrides the setting | check the V2 configuration and policy precedence guides, then edit the intended configuration |
| `system` override lost the built-in tool rules | `system` fully replaces the built-in system prompt | repeat what's needed inside the system prompt, or move it to `instructions` |
| `instructions` file silently missing | relative path resolves against cwd, not the config dir | use an absolute path; check with `opencode debug config` |
| `Connection refused` on the MLX endpoint | wrong `baseURL` or Caddy/MLX gateway down | Check the configured LAN hostname, port and gateway health |
| The LAN hostname won't resolve | mDNS not advertised | use the Mac's LAN IP in `baseURL` |
| Repository tool calls never fire for an optional subagent | Model lacks tool support or permissions block the tool | Check the chosen model's tool support and the active agent permissions |
| `400 invalid reasoning value` on completions | `reasoningEffort` contains an unsupported value or typo | use the configured `none`/`low`/`high`/`xhigh` tiers |
| Variants feel identical / `reasoningEffort` seems ignored | either OpenCode isn't forwarding model `settings` on this provider, or the Qwen template treats thinking as on/off | dump the request body through a local echo proxy and check `reasoning_effort` is present; compare output across tiers |
| A review subagent attempts to modify files | stale config or a write via shell | Check its resolved `system` prompt and permissions |
| Long sessions lose early context / the model "forgets" the task | `limit.context` > real runtime `num_ctx` — backend truncates silently | match `limit.context` to the gateway registry `context` for that model (`/v1/models`); see "Context window" above |
| Model reloads (3–15 s stall) every time you switch between OWU and OpenCode | the two clients drive different `num_ctx` | clear OWU's per-model *Context Length* so it inherits the same env default |

## Notes

- Local completions use the native MLX gateway behind Caddy. Optional
  subagents use the model provider selected in the profile.
- MLX and MCP authentication use their own headers and environment variables.
  An optional model provider uses its own authentication method.
- Caddy blocks non-RFC-1918 sources with `403`.
- The selected `opencode/*` profile is the source for the active global copy;
  sync `~/.config/opencode/opencode.json` by hand after editing it.
