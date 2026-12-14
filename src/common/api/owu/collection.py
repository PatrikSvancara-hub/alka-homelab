"""Typed shapes for Open WebUI knowledge / file API responses.

The shapes mirror upstream OWU Pydantic models in
``backend/open_webui/models/knowledge.py`` and ``…/files.py``. Two
things in the OWU schema demand special handling:

  * ``KnowledgeResponse.files: Optional[list[...]] = None`` — empty
    collections deliver an explicit JSON ``null`` for the file list,
    not an empty array.
  * ``FileMetadataResponse`` carries no top-level ``filename`` — the
    display name lives in ``meta.name``. Newer ``FileModelResponse``
    keeps ``filename`` at the top level. OWU mixes both shapes inside
    one ``files`` array (``list[FileMetadataResponse | dict]``).

Pydantic validators below coerce ``null`` to the sane default for each
field so the consumer code never has to guard against ``None``, and
:attr:`OwuFile.display_name` resolves the filename from whichever
source actually carries it.
"""

from __future__ import annotations

from typing import Any

from pydantic import ConfigDict, Field, field_validator

from src.utils.serialization.serializer_provider import AppBaseModel


class OwuFile(AppBaseModel):
    """One file inside an OWU knowledge collection.

    Returned both at the top level of ``GET /api/v1/knowledge/{id}`` and
    (since OWU 0.9.x) by the dedicated ``GET /api/v1/knowledge/{id}/files``
    listing endpoint. Only the fields Alka-Homelab actually consumes are
    typed; the rest stays in ``meta`` so a minor OWU upgrade adding a
    column never breaks parsing.

    ``content`` is populated only by the ``/files`` endpoint (OWU 0.9.x
    ``data.content``) so the MCP read tool can skip a per-file fetch.
    Legacy detail-endpoint payloads omit it; consumers fall back to
    :meth:`OwuKnowledgeService.get_file_content` when ``content is None``.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="UUID OWU assigns at upload time.")
    filename: str = Field(
        default="",
        description=(
            "Original filename. Empty when OWU has not finished "
            "processing the upload yet, OR when OWU returned the "
            "lighter ``FileMetadataResponse`` shape which omits the "
            "field. Use :attr:`display_name` for the canonical name."
        ),
    )
    meta: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Free-form metadata (content_type, size, hash, page_count, "
            "name). OWU schema varies between releases; keep loose to "
            "ride out minor version bumps."
        ),
    )
    content: str | None = Field(
        default=None,
        description=(
            "Extracted plaintext, when OWU inlined it in the response "
            "(``data.content`` on the ``/api/v1/knowledge/{id}/files`` "
            "listing in OWU 0.9.x). ``None`` means the consumer must "
            "still fetch the content via ``get_file_content(file_id)``. "
            "``data.status`` must also be ``'completed'`` for the inline "
            "content to be trusted — see "
            ":meth:`_coerce_content_from_data` for the extraction rule."
        ),
    )

    @field_validator("filename", mode="before")
    @classmethod
    def _coerce_null_filename(cls, value: Any) -> Any:
        """OWU may emit a JSON ``null`` here when the upload has not
        materialised yet — coerce to ``""`` so the field type holds."""
        return "" if value is None else value

    @field_validator("meta", mode="before")
    @classmethod
    def _coerce_null_meta(cls, value: Any) -> Any:
        """``meta`` is a nullable JSON column upstream; coerce ``null``
        to an empty dict so consumers can call ``.get()`` unconditionally."""
        return {} if value is None else value

    @property
    def display_name(self) -> str:
        """Canonical filename for filter matching and operator-facing logs.

        Resolution order, picking the first non-empty source:

          1. Top-level ``filename`` (``FileModelResponse`` shape).
          2. ``meta['name']`` (``FileMetadataResponse`` shape — the
             common case for files returned inside the knowledge detail).
          3. ``meta['filename']`` (rare legacy / direct-from-Files endpoint).
          4. The file ``id`` as last-resort identifier so log lines
             always carry something traceable.
        """
        if self.filename:
            return self.filename

        meta_name = self.meta.get("name") or self.meta.get("filename")

        if isinstance(meta_name, str) and meta_name:
            return meta_name

        return self.id


class OwuCollection(AppBaseModel):
    """Top-level summary returned by ``GET /api/v1/knowledge/``.

    Lighter than :class:`OwuKnowledgeDetail` — files are referenced by
    id only (``data.file_ids``) and have to be fetched via the detail
    endpoint. Used by the MCP service to resolve a user-facing name
    (``'Product Docs'``) to OWU's internal id.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., description="Collection UUID — used in subsequent fetches.")
    name: str = Field(
        ...,
        description=(
            "Display name shown in OWU workspace UI. The MCP tool "
            "matches on this field case-insensitively."
        ),
    )
    description: str | None = Field(
        default=None,
        description="Optional human-readable description (may be empty).",
    )
    user_id: str | None = Field(
        default=None,
        description="Owner UUID. Not used by the MCP layer.",
    )


class OwuKnowledgeDetail(AppBaseModel):
    """Full collection returned by ``GET /api/v1/knowledge/{id}``.

    Carries the materialised file list so the MCP tool can iterate
    files, apply the optional filename filter, and fetch raw content
    one file at a time.

    OWU 0.9.x stopped inlining the file list on the detail endpoint —
    it always returns ``files: null`` and exposes the list separately
    on ``/api/v1/knowledge/{id}/files``. :meth:`OwuKnowledgeService.get_collection`
    fetches the listing endpoint as a second hop and populates
    :attr:`files` from it so the consumer-facing shape stays stable
    across OWU versions. The validator below still coerces a stray
    ``null`` for the legacy / partial-population cases.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(...)
    name: str = Field(...)
    description: str | None = Field(default=None)
    files: list[OwuFile] = Field(
        default_factory=list,
        description=(
            "Materialised file list — empty collections are valid. "
            "Populated by ``OwuKnowledgeService.get_collection`` from "
            "the dedicated ``/api/v1/knowledge/{id}/files`` endpoint on "
            "OWU 0.9.x, with a legacy fallback to the inline shape on "
            "older versions. The validator below coerces JSON ``null`` "
            "to an empty list so downstream iteration is unconditional."
        ),
    )

    @field_validator("files", mode="before")
    @classmethod
    def _coerce_null_files(cls, value: Any) -> Any:
        """OWU's ``KnowledgeResponse.files`` is declared
        ``Optional[list[FileMetadataResponse | dict]] = None``. Empty
        and OWU 0.9.x detail responses arrive as JSON ``null`` instead
        of ``[]`` — coerce so the field type holds and downstream
        iteration is unconditional."""
        return [] if value is None else value


class OwuKnowledgeFile(AppBaseModel):
    """One row from ``GET /api/v1/knowledge/{id}/files`` (OWU 0.9.x).

    OWU returns an envelope ``{"items": [...], "directories": [...],
    "breadcrumbs": [...], "total": N}``. Only ``items`` is consumed by
    Alka — each item carries the metadata fields shared with
    :class:`OwuFile` plus a ``data`` blob with ``status``
    (``completed`` / ``processing`` / ``failed``) and ``content`` (the
    extracted plaintext). The reader keeps the model lean and projects
    onto :class:`OwuFile` so the downstream code path is uniform.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(...)
    filename: str = Field(default="")
    meta: dict[str, Any] = Field(default_factory=dict)
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("filename", mode="before")
    @classmethod
    def _coerce_null_filename(cls, value: Any) -> Any:
        return "" if value is None else value

    @field_validator("meta", mode="before")
    @classmethod
    def _coerce_null_meta(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("data", mode="before")
    @classmethod
    def _coerce_null_data(cls, value: Any) -> Any:
        return {} if value is None else value

    def to_owu_file(self) -> OwuFile:
        """Project onto :class:`OwuFile` with extracted content when ready.

        ``data.status == 'completed'`` is the OWU contract for "the
        extraction pipeline has produced a usable plaintext"; any other
        status (``processing``, ``failed``) means the inline content is
        either missing or stale, so we leave :attr:`OwuFile.content` as
        ``None`` and let the MCP tool fall through to the per-file
        ``get_file_content`` hop.
        """
        content: str | None = None
        status = self.data.get("status")
        raw_content = self.data.get("content")
        if status == "completed" and isinstance(raw_content, str):
            content = raw_content
        return OwuFile(
            id=self.id,
            filename=self.filename,
            meta=self.meta,
            content=content,
        )


class OwuKnowledgeFilesListing(AppBaseModel):
    """Envelope returned by ``GET /api/v1/knowledge/{id}/files`` on OWU 0.9.x.

    ``directories``, ``breadcrumbs`` and ``total`` are part of OWU's
    workspace-knowledge UI navigation; Alka-Homelab only consumes
    ``items`` today. They are typed as ``Any`` so a schema bump that
    adds fields to either side does not break parsing.
    """

    model_config = ConfigDict(extra="ignore")

    items: list[OwuKnowledgeFile] = Field(default_factory=list)

    @field_validator("items", mode="before")
    @classmethod
    def _coerce_null_items(cls, value: Any) -> Any:
        return [] if value is None else value
