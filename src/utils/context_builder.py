from __future__ import annotations

from collections import OrderedDict
from threading import Lock

from src.common.models.context import RAGContextResponse

_RAG_CACHE_MAX_ENTRIES: int = 2048

_rag_cache: OrderedDict[str, RAGContextResponse] = OrderedDict()
_rag_cache_lock = Lock()


def _rag_cache_clear_all() -> None:
    """Flush the whole RAG result cache. Called by corpus-change handlers
    and by Layer 3 Tier 4 cache-pressure events."""
    with _rag_cache_lock:
        _rag_cache.clear()


def get_cache_pressure_ratio() -> float:
    """Aggregate process-local cache usage as fraction of total budget.

    Sums Layer 5 (file-read) byte usage and Layer 6 (RAG) entry-count budget
    (estimated at ~2 KB per entry) and returns the ratio against their
    combined budget. Read-only; safe to call on every request.
    """
    from src.services.agent_tools import (
        _FILE_CACHE_MAX_BYTES,
        _file_cache_bytes,
    )

    rag_bytes = len(_rag_cache) * 2048
    rag_budget = _RAG_CACHE_MAX_ENTRIES * 2048

    total_used = _file_cache_bytes + rag_bytes
    total_budget = _FILE_CACHE_MAX_BYTES + rag_budget
    if total_budget == 0:
        return 0.0
    return total_used / total_budget
