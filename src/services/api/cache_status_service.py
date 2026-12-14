from __future__ import annotations

import logging

from src.common.api.response.cache_status_response import (
    CacheStatusResponse,
    FileReadCacheStats,
    RagCacheStats,
    SessionLanguageCacheStats,
)
from src.interfaces.admin.i_cache_status_service import ICacheStatusService

logger = logging.getLogger(__name__)


class CacheStatusService(ICacheStatusService):
    async def get_status(self) -> CacheStatusResponse:
        from src.db.repositories.session_language_repository import (
            _CACHE_MAX_ENTRIES as _SL_MAX,
        )
        from src.db.repositories.session_language_repository import (
            _cache as _sl_cache,
        )
        from src.services.agent_tools import (
            _FILE_CACHE_MAX_BYTES,
            _FILE_CACHE_MAX_ENTRIES,
            _file_cache,
            _file_cache_bytes,
        )
        from src.utils.context_builder import (
            _RAG_CACHE_MAX_ENTRIES,
            _rag_cache,
            get_cache_pressure_ratio,
        )

        pressure = get_cache_pressure_ratio()
        response = CacheStatusResponse(
            session_language=SessionLanguageCacheStats(
                entries=len(_sl_cache),
                max_entries=_SL_MAX,
            ),
            file_read=FileReadCacheStats(
                entries=len(_file_cache),
                max_entries=_FILE_CACHE_MAX_ENTRIES,
                bytes=_file_cache_bytes,
                max_bytes=_FILE_CACHE_MAX_BYTES,
            ),
            rag=RagCacheStats(
                entries=len(_rag_cache),
                max_entries=_RAG_CACHE_MAX_ENTRIES,
            ),
            pressure_ratio=pressure,
        )
        logger.debug(
            "cache_status: pressure=%.3f sl=%d file=%d/%dB rag=%d",
            pressure,
            response.session_language.entries,
            response.file_read.entries,
            response.file_read.bytes,
            response.rag.entries,
        )
        return response
