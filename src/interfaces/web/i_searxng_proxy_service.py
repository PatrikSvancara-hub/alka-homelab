from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.common.api.request.web_proxy_request import SearXngQueryParams


class ISearXngProxyService(ABC):
    """SearXNG-shape proxy with Alka intelligence layer (URL guard, filter).

    Plan: docs/plans/plan_web_search_standardized_api.md §5.
    Returns SearXNG-compatible JSON so OWU can swap upstream with zero
    code change on its side.
    """

    @abstractmethod
    async def proxy_search(self, params: SearXngQueryParams) -> dict:
        """Core orchestration — fetch, URL guard, shape response.

        Callers that already hold a validated ``SearXngQueryParams``
        (e.g. the MCP ``web_search`` tool) call this directly.
        """

    @abstractmethod
    async def search_from_query(
        self,
        *,
        q: str,
        format: str,
        language: str | None,
        categories: str | None,
        pageno: int | None,
        time_range: str | None,
        safesearch: int | None,
    ) -> dict:
        """HTTP-facing entrypoint — raw query params in, response dict out.

        Owns everything the controller used to do inline: the
        enabled/disabled feature gate, ``SearXngQueryParams`` validation,
        and mapping upstream transport failures to an ``AppException``.
        Raises ``AppException`` subclasses only — never
        ``src.exceptions.http_api_exceptions`` types, so callers never
        need a try/except.
        """
