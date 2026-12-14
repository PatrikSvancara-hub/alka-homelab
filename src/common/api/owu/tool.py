"""Typed shapes for Open WebUI tool / skill API responses.

Open WebUI tools are Python
functions the model can invoke during a chat — workspace ``Tools``
tab in the OWU UI. Our MCP layer exposes a **read-only** view: the
model can list them, inspect what each one does, and study the source
to decide whether to recommend the user enable one — but it cannot
register / edit / delete them. Writes happen exclusively through the
OWU UI.

OWU's list endpoint (``GET /api/v1/tools/``) returns
``list[ToolUserResponse]`` with ``defer_content=True`` — the heavy
Python source is **not** shipped on the list path; ``content`` is only
materialised when calling ``GET /api/v1/tools/export`` (which carries
the whole catalogue) or ``GET /api/v1/tools/id/{id}`` (single tool).
:class:`OwuToolDetail` therefore extends :class:`OwuTool` with
``content`` and ``specs`` so callers can distinguish list-shape from
detail-shape at the type level.
"""

from __future__ import annotations

from typing import Any

from pydantic import ConfigDict, Field

from src.utils.serialization.serializer_provider import AppBaseModel


class OwuToolMeta(AppBaseModel):
    """Lightweight view of OWU's ``ToolMeta`` — just description + manifest.

    OWU stores tool metadata as a nested ``ToolMeta`` object whose
    fields are documented loosely; we forward exactly what the model
    cares about (a human-readable description) and keep the rest open
    inside ``manifest`` for forward compatibility.
    """

    model_config = ConfigDict(extra="ignore")

    description: str | None = Field(
        default=None,
        description=("Short prose the tool author writes for the UI tile / command palette."),
    )
    manifest: dict[str, Any] = Field(
        default_factory=dict,
        description="Free-form tool manifest — author, version, icon, …",
    )


class OwuTool(AppBaseModel):
    """One entry from ``GET /api/v1/tools/`` — metadata only, no source.

    Use :meth:`get_tool` to fetch a single tool with its Python body.
    Listing every body in one call would balloon the model's context
    for a workspace with many tools.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="UUID OWU assigns at creation.")
    name: str = Field(..., description="Display name shown in the OWU UI.")
    meta: OwuToolMeta = Field(
        default_factory=OwuToolMeta,
        description="Description + manifest. Empty when the author left it blank.",
    )
    updated_at: int = Field(..., description="Epoch seconds of last edit.")
    created_at: int | None = Field(
        default=None,
        description="Epoch seconds of creation. Optional in older OWU versions.",
    )


class OwuToolDetail(OwuTool):
    """Full tool from ``GET /api/v1/tools/id/{id}`` — includes source.

    The MCP layer surfaces this for the model to read; the model never
    writes it back. If the model wants a similar tool created, it
    suggests a local ``suggested_kb_entry.md`` file for the user to
    apply through the OWU UI.
    """

    content: str = Field(
        ...,
        description=(
            "Python module body OWU executes in its tool runner. Read-only on the MCP path."
        ),
    )
    specs: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "OpenAPI-style function specs OWU derives from the Python "
            "source — what the model would see if the tool were "
            "exposed for direct calling."
        ),
    )
