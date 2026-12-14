"""Typed shapes for Open WebUI skill API responses.

OWU skills (Workspace → Skills tab) are reusable instruction sets — plain
Markdown / text blocks the user pastes into chats or assigns to a model
to bias its behavior. They carry **no** code-execution risk and live in
a separate workspace from OWU tools (which are Python functions and are
admin-only by design — see :class:`OwuTool`).

Wire endpoints:

  * ``GET /api/v1/skills/`` — list of ``SkillUserResponse`` (metadata-only
    by declared schema, but OWU passes ``content`` through via
    ``model_config = ConfigDict(extra='allow')`` so newer OWU versions
    may include it; we still defer ``content`` to the detail call to
    keep the catalogue listing small and deterministic).
  * ``GET /api/v1/skills/id/{id}`` — ``SkillAccessResponse`` with the
    full ``content`` body plus ``write_access`` flag (we ignore the
    latter — MCP is read-only).

The MCP surface is **strictly read-only**: list + get. Writes happen
exclusively through the OWU UI (Workspace → Skills → New / Edit). If
the model wants to append to an existing skill, it must surface the
suggested addition in chat and ask the user to apply it through the UI.
"""

from __future__ import annotations

from pydantic import ConfigDict, Field

from src.utils.serialization.serializer_provider import AppBaseModel


class OwuSkillMeta(AppBaseModel):
    """Lightweight view of OWU's ``SkillMeta`` — just tags.

    OWU stores skill metadata as a nested object whose only declared
    field is ``tags`` (free-form strings the user assigns in the UI for
    grouping). Keep ``extra='ignore'`` so a newer OWU version growing
    additional meta fields doesn't break Alka-Homelab at parse time.
    """

    model_config = ConfigDict(extra="ignore")

    tags: list[str] = Field(
        default_factory=list,
        description="Free-form tags the user assigns in the OWU UI.",
    )


class OwuSkill(AppBaseModel):
    """One entry from ``GET /api/v1/skills/`` — metadata only.

    ``content`` is omitted on purpose: the catalogue listing stays
    compact, and the model fetches a single skill body via
    :meth:`get_skill` when it decides to read one. Mirrors the
    list/detail split used for tools and prompts.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="UUID OWU assigns at creation.")
    name: str = Field(..., description="Display name shown in the OWU UI.")
    description: str | None = Field(
        default=None,
        description=(
            "Short prose the skill author writes for the UI tile / "
            "command palette. Optional in OWU."
        ),
    )
    meta: OwuSkillMeta = Field(
        default_factory=OwuSkillMeta,
        description="Tags + future metadata. Empty when the author left it blank.",
    )
    is_active: bool = Field(
        default=True,
        description=(
            "OWU's per-skill enable flag — inactive skills stay in the "
            "catalogue but are excluded from model injection by OWU."
        ),
    )
    updated_at: int = Field(..., description="Epoch seconds of last edit.")
    created_at: int | None = Field(
        default=None,
        description="Epoch seconds of creation. Optional in older OWU versions.",
    )


class OwuSkillDetail(OwuSkill):
    """Full skill from ``GET /api/v1/skills/id/{id}`` — includes content.

    The MCP layer surfaces this when the model decides a skill's body
    is worth reading. The MCP path never writes it back; if the model
    wants to update an existing skill it surfaces the suggested patch
    in chat and asks the user to apply it through the OWU UI.
    """

    content: str = Field(
        ...,
        description=(
            "Plain text / Markdown body OWU injects into the model "
            "system prompt when the skill is active. Read-only on the "
            "MCP path."
        ),
    )
