from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

from src.common.enums.api.header_type import HeaderType
from src.common.enums.api.header_value import HeaderValue

load_dotenv(Path(__file__).parent.parent.parent / ".env")

WEBUI_URL = os.environ.get("WEBUI_URL", "http://localhost:3000")
WEBUI_TOKEN = os.environ.get("WEBUI_ADMIN_TOKEN", "")
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"

HTTP_TIMEOUT = 30.0


def _ok(msg: str) -> str:
    return f"\033[32m✓\033[0m {msg}"


def _err(msg: str) -> str:
    return f"\033[31m✗\033[0m {msg}"


def _info(msg: str) -> str:
    return f"\033[34m→\033[0m {msg}"


def _warn(msg: str) -> str:
    return f"\033[33m!\033[0m {msg}"


def _skip(msg: str) -> str:
    return f"\033[90m–\033[0m {msg}"


def _headers() -> dict:
    return {HeaderType.AUTHORIZATION: f"{HeaderValue.BEARER} {WEBUI_TOKEN}"}


PROMPTS: list[dict] = [
    {
        "command": "/user-story",
        "title": "User Story (INVEST)",
        "content": """\
Write a well-formed user story following the INVEST criteria
(Independent, Negotiable, Valuable, Estimable, Small, Testable).

Feature or requirement to describe:
{{FEATURE}}

Output format:

**User Story**
As a [role], I want [capability] so that [benefit].

**Acceptance Criteria** (Gherkin)
- Given / When / Then (repeat as needed)

**Definition of Done**
- [ ] item 1
- [ ] item 2

**Story Points estimate:** [1 / 2 / 3 / 5 / 8]
**Priority:** [Must / Should / Could / Won't]
""",
    },
    {
        "command": "/bug-report",
        "title": "Bug Report",
        "content": """\
Create a structured bug report from the following description.

Bug description:
{{DESCRIPTION}}

Output format:

**Summary:** one-sentence title

**Environment**
- OS / platform:
- Version / branch:
- Relevant config:

**Steps to Reproduce**
1.
2.
3.

**Expected behaviour:**

**Actual behaviour:**

**Error message / stack trace:**
```
(paste here)
```

**Severity:** [Critical / High / Medium / Low]
**Workaround available:** Yes / No

**Possible root cause (if known):**
""",
    },
    {
        "command": "/be-service",
        "title": "FastAPI Service Scaffold",
        "content": """\
Generate a FastAPI service module following Alka-Homelab conventions.

Service description:
{{DESCRIPTION}}

Conventions to follow:
- Controller path: src/api/controllers/<name>_controller.py
- Router: APIRouter(), registered in src/core/api/routers.py with a versioned prefix
- Auth: Depends(require_auth_rl) from src/services/api/auth.py on protected routes;
  follow the existing OWU API-key dependency for MCP endpoints
- Pydantic models in src/common/api/request/ and src/common/api/response/
- DB access via AsyncSession from src/db/session.py
- Errors via AppException from src/exceptions/base.py
- Logging: logger = logging.getLogger(__name__)
- Keep the controller thin: delegate business logic to src/services/ and
  database access to repositories in src/db/

Output:
1. Request and response Pydantic models
2. src/api/controllers/<name>_controller.py — router with CRUD endpoints
3. Router registration in src/core/api/routers.py
""",
    },
    {
        "command": "/analyzer",
        "title": "Code Analyser",
        "content": """\
Analyse the following code across three dimensions: security, performance, and maintainability.

```
{{CODE}}
```

Output format:

## Security
| Severity | Issue | Line | Recommendation |
|----------|-------|------|----------------|

## Performance
| Impact | Issue | Line | Recommendation |
|--------|-------|------|----------------|

## Maintainability
| Issue | Line | Recommendation |
|-------|------|----------------|

## Summary
- **Critical issues:** N
- **Refactor priority:** High / Medium / Low
- **One-line verdict:** ...
""",
    },
    {
        "command": "/adr",
        "title": "Architecture Decision Record (MADR)",
        "content": """\
Write an Architecture Decision Record using the MADR
(Markdown Architectural Decision Records) format.

Decision to document:
{{DECISION}}

Output format:

# ADR-NNNN: [short title]

**Date:** YYYY-MM-DD
**Status:** Proposed | Accepted | Deprecated | Superseded

## Context and Problem Statement
[What is the issue that we're seeing that motivates this decision or change?]

## Decision Drivers
- [driver 1]
- [driver 2]

## Considered Options
1. [option 1]
2. [option 2]
3. [option 3]

## Decision Outcome
**Chosen option:** [option N], because [justification].

### Positive Consequences
- [consequence 1]

### Negative Consequences
- [consequence 1]

## Pros and Cons of the Options

### [option 1]
- Good, because ...
- Bad, because ...

### [option 2]
- Good, because ...
- Bad, because ...
""",
    },
]


def list_existing_prompts(client: httpx.Client) -> dict[str, str]:
    """Return {command: id} for all existing prompts."""
    r = client.get(f"{WEBUI_URL}/api/v1/prompts/", headers=_headers())
    if r.status_code != 200:
        return {}
    return {p["command"]: p["command"] for p in r.json()}


def create_prompt(client: httpx.Client, prompt: dict) -> bool:
    """Create a single prompt. Returns True on success."""
    r = client.post(
        f"{WEBUI_URL}/api/v1/prompts/create",
        headers=_headers(),
        json={
            "command": prompt["command"],
            "title": prompt["title"],
            "content": prompt["content"],
        },
        timeout=HTTP_TIMEOUT,
    )
    return r.status_code == 200


def update_prompt(client: httpx.Client, prompt: dict) -> bool:
    """Update an existing prompt by command. Returns True on success."""
    r = client.post(
        f"{WEBUI_URL}/api/v1/prompts/{prompt['command']}/update",
        headers=_headers(),
        json={
            "title": prompt["title"],
            "content": prompt["content"],
        },
        timeout=HTTP_TIMEOUT,
    )
    return r.status_code == 200


def main() -> None:
    if not WEBUI_TOKEN and not DRY_RUN:
        print(_err("WEBUI_ADMIN_TOKEN nie je nastavený."))
        print("  Získaj ho: Open WebUI → User Settings → Account → API Keys")
        print("  Spustenie: WEBUI_ADMIN_TOKEN=xxx python src/scripts/create_openwebui_prompts.py")
        sys.exit(1)

    print("\n" + "─" * 60)
    print("  Alka-Homelab: Vytvorenie šablón promptov v Open WebUI")
    print("─" * 60)
    if DRY_RUN:
        print(_warn("DRY RUN — žiadne volania API, len výpis templates"))
    print(f"  Open WebUI: {WEBUI_URL}")
    print(f"  Templates:  {len(PROMPTS)}")
    print("─" * 60 + "\n")

    if DRY_RUN:
        for p in PROMPTS:
            print(f"  {p['command']:<20} {p['title']}")
        print()
        print(_warn("DRY RUN ukončený — spusti bez DRY_RUN=1 pre reálne vytvorenie"))
        return

    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        try:
            r = client.get(f"{WEBUI_URL}/api/v1/auths/", headers=_headers())
            if r.status_code == 401:
                print(_err("WEBUI_ADMIN_TOKEN je neplatný alebo expiroval."))
                sys.exit(1)
        except httpx.ConnectError:
            print(_err(f"Open WebUI nie je dostupné na {WEBUI_URL}"))
            print("  Skontroluj: docker compose ps | grep open-webui")
            sys.exit(1)

        existing = list_existing_prompts(client)
        ok_count = err_count = 0

        for prompt in PROMPTS:
            cmd = prompt["command"]
            if cmd in existing:
                print(f"  {cmd:<20} ", end="", flush=True)
                if update_prompt(client, prompt):
                    print(_ok("aktualizovaný"))
                    ok_count += 1
                else:
                    print(_err("aktualizácia zlyhala"))
                    err_count += 1
            else:
                print(f"  {cmd:<20} ", end="", flush=True)
                if create_prompt(client, prompt):
                    print(_ok("vytvorený"))
                    ok_count += 1
                else:
                    print(_err("vytvorenie zlyhalo"))
                    err_count += 1

    print()
    print("─" * 60)
    print(f"  Hotovo: {ok_count} OK, {err_count} chýb")
    if ok_count > 0:
        print("\n  Otvor Open WebUI → Workspace → Prompts")
        print("  V chate napíš '/' pre autocomplete zoznam príkazov")
    print("─" * 60 + "\n")


if __name__ == "__main__":
    main()
