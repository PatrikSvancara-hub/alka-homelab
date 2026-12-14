"""Retrieval-classifier intent categories returned for each user prompt."""

from __future__ import annotations

from enum import StrEnum


class QueryIntent(StrEnum):
    """High-level intent of the latest user prompt as classified by the
    qwen3:8b retrieval router.

    Drives both the web-search query shape (SearXNG bias) and the RAG
    routing decision. ``GENERAL`` is the default / fallback when the
    prompt does not match any of the time / lookup / listing patterns.

      * ``LATEST``  — user wants the most recent state of something
                      ("latest release", "what changed yesterday").
      * ``LOOKUP``  — user references a specific named item that needs
                      to be located ("show me the spec for X").
      * ``LISTING`` — user wants an enumeration ("list every…").
      * ``GENERAL`` — none of the above; fallback for ad-hoc questions.
    """

    LATEST = "latest"
    LOOKUP = "lookup"
    LISTING = "listing"
    GENERAL = "general"
