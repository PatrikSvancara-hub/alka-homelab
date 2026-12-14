"""Typed shapes for Open WebUI prompt-template API responses.

Mirrors the subset of ``PromptModel`` / ``PromptAccessResponse`` from
OWU's own Pydantic models that Alka-Homelab's MCP layer actually
consumes — slash command, display name, template body. Access-control
fields (``access_grants``, ``write_access``) are intentionally dropped
because the MCP surface is **read-only**; if a model wants to inspect
permissions it would have to do so through the OWU UI instead.

OWU's prompt list endpoint (``GET /api/v1/prompts/``) returns a flat
JSON array of ``PromptModel`` — no pagination wrapper. The detail
endpoint (``GET /api/v1/prompts/id/{prompt_id}``) returns a single
``PromptAccessResponse`` which is just ``PromptModel`` + ``user``
+ ``write_access`` — both extras ignored here.
"""

from __future__ import annotations

from typing import Any

from pydantic import ConfigDict, Field

from src.utils.serialization.serializer_provider import AppBaseModel


class OwuPrompt(AppBaseModel):
    """One prompt-template entry from ``GET /api/v1/prompts/``.

    ``command`` is the slash trigger users type in OWU chat
    (``/refactor``, ``/summarise``). ``name`` is the human-readable
    display name shown in the workspace list. ``content`` is the raw
    template body — may contain ``{{variable}}`` placeholders that the
    OWU UI substitutes at send time.
    """

    model_config = ConfigDict(extra="ignore")

    id: str | None = Field(
        default=None,
        description="UUID OWU assigns at creation. May be absent on legacy rows.",
    )
    command: str = Field(
        ...,
        description=(
            "Slash command identifier (without leading slash) — unique across the workspace."
        ),
    )
    name: str = Field(..., description="Display name shown in the OWU UI.")
    content: str = Field(..., description="Template body verbatim.")
    is_active: bool = Field(
        default=True,
        description="Whether the prompt is enabled in the slash-command picker.",
    )
    updated_at: int | None = Field(
        default=None,
        description="Epoch seconds of last edit. Optional in older OWU versions.",
    )


class OwuPromptDetail(OwuPrompt):
    """Full prompt detail from ``GET /api/v1/prompts/id/{prompt_id}``.

    Adds ``data`` (structured parameter schema) and ``meta`` (free-form
    description / icon / tags container). Both are kept as untyped dict
    so a minor OWU release adding a sub-field never breaks parsing.
    """

    data: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Structured prompt parameters — variable definitions, default values, validators."
        ),
    )
    meta: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Free-form metadata — typically holds ``description``, ``icon``, ``category``."
        ),
    )
    tags: list[str] = Field(
        default_factory=list,
        description="Tag labels for workspace filtering.",
    )
    version_id: str | None = Field(
        default=None,
        description="Active history version id when version history is enabled.",
    )
