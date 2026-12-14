from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.common.api.response.cache_status_response import CacheStatusResponse


class ICacheStatusService(ABC):
    @abstractmethod
    async def get_status(self) -> CacheStatusResponse: ...
