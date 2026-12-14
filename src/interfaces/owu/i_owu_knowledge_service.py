"""Service contract for the Open WebUI knowledge / prompts / tools / skills bridge."""

from __future__ import annotations

from abc import ABC, abstractmethod

from src.common.api.owu import (
    OwuCollection,
    OwuKnowledgeDetail,
    OwuPrompt,
    OwuPromptDetail,
    OwuSkill,
    OwuSkillDetail,
    OwuTool,
    OwuToolDetail,
)


class IOwuKnowledgeService(ABC):
    """Read-only bridge to the Open WebUI workspace surface.

    Concrete implementations call OWU's REST API on behalf of the MCP
    tool layer so the model running in OpenCode (or any other MCP
    client) can inspect what the user has stored in OWU — knowledge
    collections + files, prompt templates, tools. The interface stays
    small and pure-async so the implementing transport (httpx, mocked
    test client, future internal SDK) can be swapped without touching
    call sites.

    Auth is owned by the implementation — callers do not pass tokens
    through this surface. Failure modes are surfaced as
    :class:`OwuKnowledgeError`; the calling layer (MCP tool handler)
    translates these into structured user-facing messages.

    **No write surface.** OWU is the single source of truth for all
    workspace content and writes happen exclusively in the OWU UI. If
    the CLI model decides new content belongs in the workspace it
    proposes a local ``suggested_kb_entry.md`` file for the user to
    upload manually — it never mutates OWU directly.
    """

    @abstractmethod
    async def list_collections(self) -> list[OwuCollection]:
        """Fetch the workspace's knowledge collections.

        Returns:
            All collections the configured OWU token has access to.
        """
        ...

    @abstractmethod
    async def get_collection(self, collection_id: str) -> OwuKnowledgeDetail:
        """Fetch one collection with its materialised file list.

        Args:
            collection_id: UUID from :meth:`list_collections` output.
        """
        ...

    @abstractmethod
    async def get_file_content(self, file_id: str) -> str:
        """Fetch the extracted text content of one file.

        OWU runs file content through its own extractor at upload
        (PDF → text, OCR, …) and stores the plaintext alongside the
        original. This method returns that plaintext verbatim — the
        MCP layer truncates / formats for the model.

        Args:
            file_id: UUID returned in :class:`OwuFile`.

        Returns:
            Extracted text. Empty string when OWU has no extracted text
            (binary upload, extractor failure).
        """
        ...

    @abstractmethod
    async def list_prompts(self) -> list[OwuPrompt]:
        """Fetch every prompt template the OWU token can see.

        Returns the flat list shape OWU emits on
        ``GET /api/v1/prompts/`` — one :class:`OwuPrompt` per row, with
        the template body included. Empty list when the workspace has
        no prompts defined yet (normal — users start empty).
        """
        ...

    @abstractmethod
    async def get_prompt(self, prompt_id: str) -> OwuPromptDetail:
        """Fetch one prompt template with full metadata.

        Args:
            prompt_id: UUID from :meth:`list_prompts` output. NOT the
                slash command — OWU's detail endpoint keys on internal
                id, not user-facing command.
        """
        ...

    @abstractmethod
    async def list_tools(self) -> list[OwuTool]:
        """Fetch every tool registered in the workspace — metadata only.

        OWU's list endpoint defers ``content`` so the response stays
        small for workspaces with dozens of tools. Use
        :meth:`get_tool` to fetch the Python body for one specific
        tool when the model decides it's worth reading.
        """
        ...

    @abstractmethod
    async def get_tool(self, tool_id: str) -> OwuToolDetail:
        """Fetch one tool with its Python source and specs.

        Args:
            tool_id: UUID from :meth:`list_tools` output.

        Returns:
            Detail object including the executable Python ``content``
            and OWU-derived ``specs`` (OpenAPI-style function specs).
        """
        ...

    @abstractmethod
    async def list_skills(self) -> list[OwuSkill]:
        """Fetch every skill registered in the workspace — metadata only.

        Skills are reusable instruction sets (Workspace → Skills in the
        OWU UI). The list endpoint omits the body to keep the catalogue
        compact; use :meth:`get_skill` to materialise content for a
        single skill when the model decides it's worth reading.
        """
        ...

    @abstractmethod
    async def get_skill(self, skill_id: str) -> OwuSkillDetail:
        """Fetch one skill with its full instruction body.

        Args:
            skill_id: UUID from :meth:`list_skills` output.

        Returns:
            Detail object including the Markdown / plain-text
            ``content`` OWU injects when the skill is active.
        """
        ...
