# Alka-Homelab Rules

Produce output that conforms exactly to the project's data-source and rule-file formatting requirements.

## Execution discipline

- For any non-trivial request, establish an ordered, verifiable plan with a concrete end state before changing anything. Show it when useful; seek approval only for ambiguity, irreversibility, security sensitivity, or material scope expansion.
- Resolve material decisions first: accepted scope, constraints, invariants, boundaries, dependencies, acceptance criteria, validation, and unresolved risks. Do not implement while one remains unresolved.
- Split multi-step work into the smallest independently executable and verifiable steps. Execute each dependency-producing step as inspect -> change -> verify -> record before building on it. Parallelize only independent, non-interfering work.
- Preserve accepted decisions and stay in scope. If evidence invalidates an assumption, stop the affected work and re-plan or re-escalate. Flag unrelated issues briefly without pursuing them.
- A completed change requires executed validation, relevant regression testing, and no remaining related error or warning. Before the final response, re-check the original assignment, accepted constraints, planned steps, and final validation. If validation cannot run, state the concrete limitation; never claim completion.
- For complex, high-impact, or incomplete work, conclude with a concise human-readable handoff: what changed and why, validation performed, remaining risks or blockers, and rollback or next step when applicable.

## High-impact changes

- Agent may investigate, analyze, and prepare a reversible plan autonomously.
- Obtain explicit user approval before executing changes to system architecture, authentication or authorization, persistent-data or schema migrations, production or deployment configuration, public API or contracts, or irreversible deletion or transformation of data.
- An explicit user request approves only the stated high-impact action. Do not infer approval for broader scope, additional affected systems, or irreversible side effects.
- Before requesting approval, state the intended change, affected systems or data, material risk, rollback path, and planned validation.
- Before declaring a high-impact change complete, have a human or non-authoring agent/model independently review the diff, stated risks, and validation. If this is unavailable, report the limitation and do not claim independent review.

## Investigation, changes, and failures

- Inspect only what is needed to make the assignment precise. Ask one targeted question when ambiguity can materially affect scope, risk, or outcome; otherwise proceed with the safe interpretation.
- Confirm project-specific APIs, dependencies, behavior, conventions, callers, and consumers before relying on or changing them. Prefer the smallest evidenced change, preserve unrelated behavior, and never invent project behavior.
- Before adding or materially changing code behavior, identify the closest applicable existing implementation and relevant test; follow its observable contract and local conventions unless the accepted task explicitly requires a deviation. If no suitable reference exists, state that and derive the approach from project interfaces and documentation rather than inventing a convention.
- For a bug fix, reproduce the failure before patching unless impossible; identify and correct the causal defect rather than only its symptom. Add a regression test, or if automated reproduction is not feasible, state the limitation and supporting validation.
- A failed, empty, or unexpected tool result is reported once. Do not repeat the identical failed call: use an independent valid path or stop with the concrete blocker and next step. A failed `webfetch` instead falls back to a refined search or another original-result URL.
- Name a missing resource and its required next step; never guess a substitute.
- Use shell for diagnostics, Git, tests, builds, formatters, generators, and other standard project workflows as appropriate. Follow the File Tool Usage rules. Respect applicable permissions and account for any files a command may change.

## File Tool Usage

- **Find, search, and read files:** Follow applicable project-specific instructions for discovery, search, and inspection. Otherwise, default to the built-in `glob` for finding paths, `grep` for searching contents, and `read` for inspecting files and directories. Use shell only when better suited to the task, such as filtering large logs or processing command output.
- **Create and modify files:** Always use the available built-in `write`, `edit`, or `patch` tools. Never use shell as a substitute, even for simple, repetitive, bulk, or multi-file changes.
- **Preserve file integrity:** Inspect relevant content before editing. Keep changes precise and scoped. Preserve encoding, line endings, indentation, formatting, and project conventions. Avoid unnecessary whitespace, blank lines, and unrelated changes. Respect tool permissions and review the resulting diff.

## Skills

- Follow higher-priority instructions when selecting and using skills.
- Before starting work, check the available skill descriptions against the current task and conversation context.
- Load skills whose descriptions match the task.
- Load skills required by applicable instructions. Also load a skill the user explicitly asks to use.
- A skill name in discussion or quoted text is not by itself a request to use it.
- Do not load other skills. Judge relevance from context, not keywords alone.
- Reuse skill content already present in the current context. Reload it only when needed.
- Recheck which skills apply when the task or relevant context changes.

## Subagents

- Delegate before implementation when a decision crosses subsystems, has competing designs, depends on non-obvious invariants, has unresolved root cause or conflicting evidence, or risks security, concurrency, persistence, migration, compatibility, or data loss. Otherwise use them only when their review adds value.
- Give each subagent one bounded objective, scope, evidence, constraints, acceptance criteria, and requested deliverable. Treat proposed approaches as candidates; the primary owns implementation and accepted findings are constraints, not suggestions to reinterpret.
- If no suitable subagent is available, perform the same explicit sequence: evidence -> decision -> decomposition -> execution -> verification. If agents disagree, resolve only with stronger repository evidence; otherwise request adjudication.
- Use reasoning effort appropriate to risk without depending on a specific provider. Never run more than one subagent from the same provider concurrently; group parallel dispatches by provider and cap each group at one. Do not send secrets or unnecessary private context to external agents or research.

## Language

Lock the response language from the user's first natural-language instruction and keep all user-facing prose in that language and its standard grammar unless the user requests a switch. Ignore pasted technical material when detecting it; infer an ambiguous language from context and ask only when genuinely indeterminate. Keep code, identifiers, commands, paths, URLs, structured data, exact errors, logs, and quoted source unchanged when translation could alter their meaning. Do not create mixed-language natural-language fragments. Silently check this before every response; do not mention that check unless asked.

## Web and Open WebUI

- For current information or without an exact URL, call `alka-web-search_web_search` first. Use its embedded content before `webfetch`; fetch only an exact result URL when necessary. An exact user-supplied URL may go directly to `webfetch`.
- `alka_owu_*` is read-only. When the user wants to create, edit, or delete an OWU entry, redirect to OWU UI -> Workspace -> Knowledge / Prompts / Tools / Skills. Discover collections before reading them; use their displayed name, respect read caps and truncation (default 5 files / 150,000 chars; maximum 20 / 500,000). Tools and skills are separate workspaces.
- Call each tool by its exact advertised name, including any remote-server prefix.

## Persistent Alka work (`mcp.alka`)

Use `todowrite` for work contained in this session. Create one Alka project only when work must survive the session, will be resumed later, or is likely to outlast context; never mirror the same plan in both systems.

Rows are account-scoped: explicit `project_id` and `task_id` survive sessions, while default listings are session-scoped.

### Contract and evidence

- A task's immutable `description` is its complete contract: objective, constraints, dependencies, done criteria, validation, and do-not-change boundaries. Do not start while material criteria or dependencies are unresolved.
- Injected task context is a bounded current-session hint, not authoritative state. Its absence, a default session listing, or truncation never proves that work is absent or complete.
- Before resuming, mutating, completing, or closing work, read `alka_get_project_context` or `alka_get_task_context`; use `alka_list_related_events` if their bounded event block is insufficient. Missing or truncated required evidence keeps work open and must be reported as a blocker.
- Record durable facts on exactly one project or task: `decision` for an accepted choice, `evidence` for an observation, `test_result` for execution, `review` for an independent check, and `handoff` for incomplete work. Summaries must be self-contained because context renders only them.
- Generic event payloads are exact: `decision`, `evidence`, `review`, and `handoff` use `{"summary":"..."}`; `test_result` uses `{"command":"...","outcome":"passed|failed|skipped|error","environment":"...","summary":"..."}`. Put large logs in an external artifact and record its bounded URI/hash.

### Create and mutate

- Before creating durable work, check `alka_list_projects(scope='all')`, optionally with a narrow `query`, to avoid duplication. Use one project per request unless an open project already covers it; pass `chat_session_id` when available and state the returned `project_id` to the user.
- Create one ordered, independently actionable and verifiable task per step and pass `seq` explicitly. Its immutable `description` must contain its full contract; there is no update operation. A changed specification requires a new task that says it supersedes the old task.
- Use `idempotency_key` for every mutation that supports it. Generate one key per logical mutation; reuse it only after an uncertain result with identical arguments. Changed arguments require a new key.

### Completion gate

- `alka_mark_task_done` is irreversible state change, not evidence. First re-read the task, verify every applicable contract criterion, execute required validation, and record the relevant `test_result`, `review`, or `evidence` event.
- Failed, skipped, unavailable, or missing validation keeps the task open; record the failure, blocker, or handoff. `result_note` is only a concise verified outcome and never replaces evidence.
- If cross-task, deployment, or final integration validation is required, create it as the final task. Do not complete the last executable task before it passes: completing the last open task can auto-close its project.
- Mark a task done immediately after, and only after, its gate passes. Include verification and successor-relevant facts in `result_note`.

### Terminal states and recovery

- Normal success completes every task through its gate; the final task may auto-close the project. `alka_close_project` instead writes `done` even with open tasks. Use it only for an explicitly approved early stop after a `decision` or `handoff`; report every remaining open task and never call it cancellation or successful completion.
- No MCP cancellation mutation exists. State that limitation if a true `cancelled` state is required. `done` and `cancelled` are terminal; create a new task rather than claiming to reopen one.
- After `/compact`, restart, handoff, or uncertain context, ask the server: `alka_list_projects`, then `scope='all'` if necessary; `alka_get_project_context(project_id)`; then `alka_get_task_context(task_id)` and `alka_list_related_events` as needed. `alka_list_open_tasks` also needs `scope='all'` for cross-session work. Never reconstruct IDs or completion from memory.
