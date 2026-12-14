"""URL paths exposed by Open WebUI's REST API.

Mirrors :class:`HeaderType` / :class:`HeaderValue` / :class:`MediaType`:
typed constants for wire literals so a string never sits inline in a
service body.

These are *relative* paths — concatenated to :data:`settings.openwebui_url`
at call time. Format-string members (those with ``{id}`` placeholders) are
constructed via :meth:`OwuEndpoint.format` so the caller doesn't have to
deal with ``str.format`` ergonomics directly.

Adding a new endpoint:
  1. Add a member with the literal path. Keep trailing ``/`` only when
     OWU mandates it (a few list endpoints redirect to it otherwise).
  2. If it carries path parameters, use ``{name}``; resolve via
     :meth:`OwuEndpoint.format`.
  3. Group members under one of the section comments below.
"""

from __future__ import annotations

from enum import StrEnum


class OwuEndpoint(StrEnum):
    """Path constants for OWU REST endpoints used by Alka services."""

    KNOWLEDGE_LIST = "/api/v1/knowledge/"
    KNOWLEDGE_DETAIL = "/api/v1/knowledge/{collection_id}"
    KNOWLEDGE_FILES = "/api/v1/knowledge/{collection_id}/files"

    FILE_DETAIL = "/api/v1/files/{file_id}"
    FILE_CONTENT = "/api/v1/files/{file_id}/data/content"

    PROMPT_LIST = "/api/v1/prompts/"
    PROMPT_DETAIL = "/api/v1/prompts/id/{prompt_id}"

    TOOL_LIST = "/api/v1/tools/"
    TOOL_DETAIL = "/api/v1/tools/id/{tool_id}"

    SKILL_LIST = "/api/v1/skills/"
    SKILL_DETAIL = "/api/v1/skills/id/{skill_id}"

    RETRIEVAL_QUERY_COLLECTION = "/api/v1/retrieval/query/collection"
    RETRIEVAL_QUERY_DOC = "/api/v1/retrieval/query/doc"

    def format(self, **kwargs: str) -> str:
        """Substitute path parameters and return the final path.

        Wrapper around ``str.format`` so the caller writes
        ``OwuEndpoint.KNOWLEDGE_DETAIL.format(collection_id=...)`` instead
        of ``OwuEndpoint.KNOWLEDGE_DETAIL.value.format(collection_id=...)``.
        Members without placeholders return their value unchanged so
        callers can use a single helper across both shapes.
        """
        return self.value.format(**kwargs)
