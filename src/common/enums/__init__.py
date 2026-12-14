"""Cross-cutting enumerations shared across api / db / service layers.

This package is the single source of truth for every enum used in more
than one module. Layout mirrors the parent ``src/common/`` tree:

    src/common/enums/
    ├── shared/      — cross-cutting lifecycle / status vocabularies
    ├── api/         — HTTP wire-protocol (header names, values, media types)
    ├── mcp/         — MCP wire-protocol (tool name registry)
    └── ai/          — AI / agent vocabulary and safety deny-lists

Add new members to the matching subpackage; create new buckets only
when a vocabulary genuinely does not fit any existing one. Pydantic
DTOs that reference an enum import it from here rather than declaring
their own copy — keeps the wire contract single-sourced.

This top-level ``__init__`` re-exports only the most cross-cutting
members (currently :class:`CliSessionStatus`) so they keep their
short alias ``from src.common.enums import CliSessionStatus``.
Layer-specific enums must be imported from their subpackage.
"""

from src.common.enums.shared import CliSessionStatus

__all__ = ["CliSessionStatus"]
