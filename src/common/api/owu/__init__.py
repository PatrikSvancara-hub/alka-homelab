"""Typed DTOs for the Open WebUI REST API.

Open WebUI (port 3000) exposes a stable REST API under ``/api/v1/*``
that mirrors what its own UI uses. Alka-Homelab's MCP layer proxies a
read-only subset of those endpoints — workspace knowledge collections,
file content, prompt templates, and tools — so OpenCode sessions can
read what the user maintains through OWU without duplicating storage.

Writes happen exclusively through the OWU UI; the MCP surface never
mutates OWU state. If the model concludes new content belongs in the
knowledge base it suggests a local ``suggested_kb_entry.md`` file the
user can upload manually.

This package holds the typed response shapes Alka-Homelab expects from
those calls. Wire-name fields keep camelCase verbatim where OWU returns
them (``user_id``, ``created_at`` are already snake_case in OWU so no
aliasing needed). Optional fields default to None so version drift
inside OWU doesn't surface as Pydantic validation errors at parse time.
"""

from src.common.api.owu.collection import (
    OwuCollection,
    OwuFile,
    OwuKnowledgeDetail,
    OwuKnowledgeFile,
    OwuKnowledgeFilesListing,
)
from src.common.api.owu.prompt import OwuPrompt, OwuPromptDetail
from src.common.api.owu.retrieval import (
    OwuRetrievalEnvelope,
    OwuRetrievalHit,
    OwuRetrievalResult,
)
from src.common.api.owu.skill import OwuSkill, OwuSkillDetail, OwuSkillMeta
from src.common.api.owu.tool import OwuTool, OwuToolDetail, OwuToolMeta

__all__ = [
    "OwuCollection",
    "OwuFile",
    "OwuKnowledgeDetail",
    "OwuKnowledgeFile",
    "OwuKnowledgeFilesListing",
    "OwuPrompt",
    "OwuPromptDetail",
    "OwuRetrievalEnvelope",
    "OwuRetrievalHit",
    "OwuRetrievalResult",
    "OwuSkill",
    "OwuSkillDetail",
    "OwuSkillMeta",
    "OwuTool",
    "OwuToolDetail",
    "OwuToolMeta",
]
