# Code Style Guide — Alka-Homelab AI Platform  
> Goal: Readable, clear, consistent code.  
> Rules are simple — follow them always, without exception.  

---

## 1. Indentation and Line Length  
- Indentation: **4 spaces** — never tabs  
- Maximum line length: **100 characters**  
- Break long expressions across multiple lines, align with the opening parenthesis  
```python
# ✅ Correct
result = some_function(
    first_argument,
    second_argument,
    third_argument,
)

# ❌ Incorrect
result = some_function(first_argument, second_argument, third_argument, fourth_argument)
```  

---

## 2. Empty Lines — Code Rhythm  

### Between blocks at module level  
```python
# 2 empty lines between functions and classes at module level


def first_function() -> None:
    pass


def second_function() -> None:
    pass


class MyClass:
    pass
```  

### Between methods in a class  
```python
class MyClass:

    def first_method(self) -> None:
        pass

    def second_method(self) -> None:
        pass
```  

### Before and after `if`, `for`, `while`, `try`, `return` — inside a function  
```python
# ✅ Correct — empty line before and after block
def process(items: list[str]) -> str | None:
    if not items:
        return None

    results = []

    for item in items:
        cleaned = item.strip()

        if not cleaned:
            continue

        results.append(cleaned)

    return ", ".join(results)


# ❌ Incorrect — blocks run together, read as continuous text
def process(items: list[str]) -> str | None:
    if not items:
        return None
    results = []
    for item in items:
        cleaned = item.strip()
        if not cleaned:
            continue
        results.append(cleaned)
    return ", ".join(results)
```  

### Exceptions to empty lines  
Short guard clauses (max 2 lines) may omit empty line after:  
```python
# ✅ OK — guard clause, immediately followed by logic
def send(message: str) -> None:
    if not message:
        raise ValueError("message cannot be empty")
    ...
```  

---

## 3. File-level Comments  
Every file must start with a header. No exceptions.  
```python
# =============================================================================
# src/services/api/cache_status_service.py
#
# Cache diagnostics — builds a read-only snapshot for the admin status route.
#
# Returns: CacheStatusResponse
# =============================================================================
```  

---

## 4. Class-level Comments  
```python
class SessionOrchestrator:
    """
    Manages the full AI pipeline for a single chat request.

    Responsibilities:
      - Language detection
      - RAG retrieval (if enabled)
      - Prompt reformulation
      - History selection
      - Model inference

    Not responsible for: auth, rate limiting, streaming transport.
    """
```  

---

## 5. Function/Method-level Comments  

### Single-line docstring — for simple functions  
```python
def strip_thinking(text: str) -> str:
    """Remove 🤖…🤖 blocks from model output."""
    ...
```  

### Multi-line docstring — for complex functions  
```python
async def reformulate(
    message: str,
    deep: bool,
    rag_context: str | None = None,
) -> str:
    """
    Rewrite the user message before sending it to the main model.

    Args:
        message:     Original user message (stored in DB as-is).
        deep:        If True, uses structured Goal→Steps→Constraints→Output format.
        rag_context: Retrieved Qdrant chunks, injected into the reformulation prompt.

    Returns:
        Reformulated message string. Falls back to original message on any error.

    Raises:
        Does not raise — failures are logged and original message is returned.
    """
    ...
```  

### Inline comments — only when code itself is insufficient  

```python
# ✅ Correct — explains WHY, not WHAT
# deepseek-r1 crashes if /think or /no_think tokens are present —
# it manages extended reasoning natively.
if think is None:
    return system_prompt

# ❌ Incorrect — comment repeats code
# check if message is empty
if not message:
    return None
```  

---

## 6. Naming  

| Type | Style | Example |
|------|-------|---------|
| Functions and methods | `snake_case` | `detect_language()` |
| Variables | `snake_case` | `session_language` |
| Classes | `PascalCase` | `ExecutionPlan` |
| Constants | `UPPER_SNAKE_CASE` | `MAX_RETRY_COUNT = 2` |
| Private functions | `_snake_case` | `_validate_output()` |
| Files/modules | `snake_case` | `embed_worker.py` |

### Naming rules  

```python
# ✅ Name describes what function does
def _resolve_session_language(message: str, session: ChatSession) -> str: ...
def _validate_model_output(content: str, model: str, session_id: str) -> None: ...

# ❌ Vague, says nothing
def process(data): ...
def handle(x, y): ...

# ✅ Boolean variables start with is_/has_/use_
is_empty = not content.strip()
has_rag_context = rag_context is not None
use_deep_reformulation = plan.think is True

# ❌ Ambiguous
empty = not content.strip()
rag = rag_context is not None
```  

---

## 7. Type Annotations  
Every function must have annotated parameters and return type. No exceptions.  
```python
# ✅ Correct
async def retrieve(
    query: str,
    top_k: int = 5,
) -> str | None:
    ...

# ❌ Incorrect — no types
async def retrieve(query, top_k=5):
    ...
```  

Use Python >=3.14 style:  
```python
# ✅ Python >=3.14
str | None          # instead of Optional[str]
list[str]           # instead of List[str]
dict[str, int]      # instead of Dict[str, int]
```  

---

## 8. Error Handling  
```python
# ✅ Correct — specific exception type, structured log with context
try:
    result = await llm.ainvoke(messages)
except Exception as exc:
    logger.error(
        "reformulate: inference failed | model=%s error=%s",
        settings.model_reformulate,
        exc,
    )
    return original_message

# ❌ Incorrect — silent swallowing, no context
try:
    result = await llm.ainvoke(messages)
except Exception:
    pass
```  

### Guard clauses first, main logic later  
```python
# ✅ Correct — fail fast, main logic without extra indentation
def process(message: str, session: ChatSession) -> str:
    if not message:
        raise ValueError("message cannot be empty")

    if not session.rag_enabled:
        return message

    # Main logic here, without extra nesting
    context = retrieve(message)

    return reformulate(message, context)
```  

---

## 9. Logging  
```python
# ✅ Correct — structured format, context in message
logger.info(
    "chat: pipeline start | session=%s model=%s docs=%s think=%s",
    session.id,
    plan.model,
    plan.use_rag,
    plan.think,
)

logger.warning(
    "chat: empty response | model=%s session=%s",
    plan.model,
    session.id,
)

logger.error(
    "translate: model unavailable | model=%s error=%s",
    settings.model_translate,
    exc,
)

# ❌ Incorrect — no context, f-string (slower)
logger.info(f"starting pipeline for {session.id}")
logger.error("something failed")
```  

---

## 10. Imports  
```python
# Order of blocks (empty line between each):

# 1. Standard library
from __future__ import annotations

import logging
import uuid
from pathlib import Path

# 2. Third-party
from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

# 3. Internal modules
from src.core.config import settings
from src.exceptions.base import AppException

# ❌ Incorrect — mixed order, no separation
from src.core.config import settings
import logging
from fastapi import HTTPException
import uuid
```  

---

## 11. Constants — Not Magic Numbers  
```python
# ✅ Correct — constant has name and is at top of file
MAX_RETRY_COUNT: int = 2
EMPTY_RESPONSE_THRESHOLD: int = 0
LOG_CONTEXT_SEPARATOR: str = " | "

if retry_count >= MAX_RETRY_COUNT:
    raise HTTPException(status_code=502, detail="Model returned empty response.")

# ❌ Incorrect — magic number, missing context
if retry_count >= 2:
    raise HTTPException(status_code=502, detail="error")
```  

---

## 12. Legacy Agent Architecture Patterns

### Repository pattern
All DB access goes through abstract interfaces. Routers never call the database directly.

```python
# ✅ Correct — router delegates to service, service delegates to repository
@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: str,
    service: IProjectService = Depends(get_project_service),
) -> ProjectResponse:
    return await service.get_async(project_id)

# ❌ Incorrect — router contains DB query
@router.get("/{project_id}")
async def get_project(project_id: str, db = Depends(get_db)):
    row = await db.fetchrow("SELECT * FROM projects WHERE id=$1", project_id)
    return dict(row)
```

### Dependency injection
Use FastAPI `Depends()` to compose repositories → services → routers:

```python
def get_project_service(db: Any = Depends(get_db)) -> IProjectService:
    project_repo: IProjectRepository = ProjectRepository(db)
    task_repo: ITaskRepository = TaskRepository(db)
    return ProjectService(project_repo, task_repo)
```

### Typed responses
Every endpoint must declare `response_model=` and return a Pydantic model.
Never return raw `dict` from an endpoint.

```python
# ✅ Correct — Pydantic model
class ProjectResponse(BaseModel):
    id: str
    status: str
    arch_plan: dict | None = None

@router.get("/{id}", response_model=ProjectResponse)
async def get_project(...) -> ProjectResponse: ...

# ❌ Incorrect — raw dict
@router.get("/{id}")
async def get_project(...) -> dict:
    return {"id": ..., "status": ...}
```

### Layer responsibilities

| Layer | Can import | Cannot import |
|---|---|---|
| Router | Service interfaces, response models, FastAPI | Repositories, DB, other routers |
| Service | Repository interfaces, response models | Routers, FastAPI, other services |
| Repository | DB (asyncpg), entity types | Services, routers, FastAPI |

---

## 13. Quick Checklist Before Every PR  
```
□ Every function has a docstring
□ Every function has type annotations
□ Empty line before and after if / for / while / try / return
□ 2 empty lines between functions at module level
□ 1 empty line between methods in a class
□ No magic numbers — all in constants
□ Every except has a log with context
□ Imports correctly ordered and separated
□ File has header comment
□ Lines max 100 characters
□ Endpoints return Pydantic models (never raw dicts)
□ Routers contain no business logic or DB calls
□ ruff check passes without errors
□ mypy passes without errors
```
