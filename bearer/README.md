# 🛡️ Bearer security scanning

Static analysis and secret scanning of this repository with [Bearer](https://docs.bearer.com/).
The Compose services use `bearer/bearer:latest`; no local Bearer install is needed.

For the main stack and its prerequisites, see the [project README](../README.md).

Both services scan from the repository root, including tests, and produce one HTML report
under `./out/` (ignored by Git). Coverage depends on the languages and file types Bearer
supports.

## Requirements

- Docker + Docker Compose.
- Run all commands **from this `bearer/` directory** (the compose file mounts `..` as `/repo`).
- Config: `config/bearer.yml` reports critical, high, medium and low findings and sets
  `fail-on-severity: critical,high`. It respects `.gitignore` and excludes generated reports,
  `node_modules/`, `**/build/**` and `**/target/**`.
- Diff scans only: clean working tree (Bearer refuses with
  `uncommitted changes found`) and an existing base branch. This repo's default branch
  is `main` (there is no `master`); override with `BEARER_DIFF_BASE_BRANCH`.

## Services

| Service | Target | Report (in `out/`) |
|---|---|---|
| `bearer-full` | Repository root | `security-scan.html` |
| `bearer-diff` | Repository root vs base | `security-scan-diff.html` |

## How to run

```bash
# full scans (work on a dirty tree)
docker compose -f bearer-docker-compose.yml run --rm bearer-full

# diff scans (clean tree required; base defaults to main)
docker compose -f bearer-docker-compose.yml run --rm bearer-diff
docker compose -f bearer-docker-compose.yml run --rm -e BEARER_DIFF_BASE_BRANCH=develop bearer-diff
```

## What a successful run looks like

- The console shows `Scanning target .` and `out/` contains a fresh HTML report.
- Each report header shows `C <n> H <n> M <n> L <n> W <n>` (critical/high/medium/low/warning counts).
- The command returns Bearer's exit status. Check the report for findings and the console for
  errors such as a dirty working tree or a missing diff base.

`The security report is not yet available for your application.` means no report was produced.

## Evaluating results (humans and agents)

Report anatomy — every finding has: **title, severity, Rule ID, CWE, Fingerprint,
`Filename:line`** with a code excerpt, description and remediation. The fingerprint is
stable across runs → use it to deduplicate and to compare against a baseline.

Triage checklist per finding:

1. Open the cited `file:line` and trace the data flow — is the flagged input actually
   attacker-controllable (HTTP request, tunnel traffic, file path from a request), or
   operator-controlled (CLI args, env, internal constants)? Bearer reports sinks, not
   reachability.
2. Diff reports list only **new** findings vs the base branch — treat those as
   must-fix-before-merge.
3. Use a baseline from the same scan scope and rule set to evaluate new findings.

Historical per-package snapshot (2026-11-08, Bearer 2.1.3, `main` @ `eec7426`).
The repository-wide scan covers more files and also checks for secrets.

| Package | C | H | M | Notable |
|---|---|---|---|---|
| `src/` | 3 | 1 | 1 | code injection `services/api/auth.py:261` (CWE-94); SQL injection ×2 `scripts/migrate_mcp_ownership.py:330/350` (CWE-89); path traversal `services/agent_tools.py:338` (CWE-22); sensitive data in logger `core/api/http_api_client.py:451` (CWE-532, M) |
| `caddy/` | 0 | 0 | 0 | clean |
| `mlx/` | 1 | 3 | 0 | OS command injection `mlx-watch.py:111` (CWE-78); path traversal ×3 `mlx_gateway/config.py:272`, `mlx_gateway/utils/engine_attestation.py:183`, `mlx_gateway/utils/model_installation.py:103` (CWE-22) |

Filenames in the historical snapshot are relative to the scanned package.
