from __future__ import annotations

from src.common.enums.ai.interface_type import InterfaceType
from src.common.models.base import AppRequest, AppResponse


class BuildContextRequest(AppRequest):
    """Legacy input DTO of the removed context pipeline.

    The ``skip_*`` flags let tools-mode callers (OpenCode CLI) opt out of
    every step that would inspect or mutate the last user message —
    tool-call args must remain byte-exact for the feedback loop to work.
    """

    messages: list[dict]

    model: str

    rag_enabled: bool = True

    instructions: str | None = None

    hint_language: str | None = None

    session_id: str = ""

    user_id: str = ""

    interface_type: InterfaceType = InterfaceType.OWU

    task_identity: str = ""

    skip_reformulation: bool = False

    skip_web_search: bool = False

    skip_behavioral: bool = False

    skip_datetime: bool = False

    skip_retrieval: bool = False

    bearer_token: str | None = None


class RAGContextResponse(AppResponse):
    """Output of PGVector similarity search.

    ``context`` is a formatted string ready to inject as a system message.
    Empty string when no chunks exceed ``min_score`` or on error.
    """

    context: str

    chunk_count: int


class BuildContextResponse(AppResponse):
    """Legacy output DTO of the removed context pipeline."""

    messages: list[dict]
