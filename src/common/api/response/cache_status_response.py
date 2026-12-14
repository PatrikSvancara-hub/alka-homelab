from pydantic import Field

from src.utils.serialization.serializer_provider import AppBaseModel


class SessionLanguageCacheStats(AppBaseModel):
    entries: int = Field(..., ge=0)

    max_entries: int = Field(..., ge=0)


class FileReadCacheStats(AppBaseModel):
    entries: int = Field(..., ge=0)

    max_entries: int = Field(..., ge=0)

    bytes: int = Field(..., ge=0)

    max_bytes: int = Field(..., ge=0)


class RagCacheStats(AppBaseModel):
    entries: int = Field(..., ge=0)

    max_entries: int = Field(..., ge=0)


class CacheStatusResponse(AppBaseModel):
    session_language: SessionLanguageCacheStats

    file_read: FileReadCacheStats

    rag: RagCacheStats

    pressure_ratio: float = Field(..., ge=0.0)
