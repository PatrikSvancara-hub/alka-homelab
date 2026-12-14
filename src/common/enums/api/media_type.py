"""
Shared HTTP media-type (MIME) values used across both FastAPI apps.

Centralises the literal strings the platform passes as ``media_type`` to
``StreamingResponse``/``Response``, as ``mime_type`` on attachment DTOs,
and as keys/values when negotiating ``Content-Type`` with external
services (Open WebUI uploads, RAG ingestion, image generation).

``StrEnum`` keeps the value side identical to the literal string so:

1. Existing code paths that compare ``content_type == "application/pdf"``
   continue to work unchanged when the literal is swapped for
   ``MediaType.APPLICATION_PDF``.
2. FastAPI's ``StreamingResponse(media_type=...)`` accepts the enum
   directly — Starlette serialises any ``str`` subclass — so callers do
   not need ``.value`` indirection.

Only static MIME values belong here. Dynamically composed types such as
``f"image/{suffix}"`` stay as f-strings; the enum is a registry of
known types.
"""

from __future__ import annotations

from enum import StrEnum


class MediaType(StrEnum):
    """Canonical MIME types used as ``media_type`` / ``mime_type`` values.

    Members are grouped by family in the source order below so the
    file reads as a small inventory: SSE streaming first (the dominant
    use case across completion orchestrators), then generic
    application/text bodies (RAG ingestion, file attachments), then
    image MIME values used by attachments and project covers.
    """

    TEXT_EVENT_STREAM = "text/event-stream"

    APPLICATION_JSON = "application/json"
    APPLICATION_OCTET_STREAM = "application/octet-stream"
    APPLICATION_PDF = "application/pdf"

    TEXT_PLAIN = "text/plain"
    TEXT_MARKDOWN = "text/markdown"

    IMAGE_JPEG = "image/jpeg"
