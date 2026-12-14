"""Open WebUI workspace bridge — httpx-backed implementation.

Reads the workspace surface from a running Open WebUI instance via
its public REST API:

  * ``/api/v1/knowledge/`` — collections (paginated)
  * ``/api/v1/knowledge/{id}`` — collection detail with file list
  * ``/api/v1/files/{id}/data/content`` — extracted file text
  * ``/api/v1/prompts/`` — prompt templates (flat list)
  * ``/api/v1/prompts/id/{id}`` — prompt template detail
  * ``/api/v1/tools/`` — tools without source (flat list)
  * ``/api/v1/tools/id/{id}`` — tool detail with Python source + specs
  * ``/api/v1/skills/`` — skills (instruction sets) without body (flat list)
  * ``/api/v1/skills/id/{id}`` — skill detail with full content

The service is **strictly read-only**: the MCP tool layer invokes it
when the model decides OWU content is relevant, never on a schedule.
No local caching — OWU is authoritative for everything. Writes happen
exclusively in the OWU UI; this service has no methods that mutate
OWU state.

Configuration:

  * :data:`settings.openwebui_url` — the OWU base URL reachable from
    the FastAPI container (docker service name in compose, LAN host
    when running natively). Stays in ``.env``.
  * Bearer token — **not** in ``.env``. Fetched on demand from OWU's
    own ``api_key`` Postgres table via :class:`OwuApiKeyResolver`.
    Generating a new key in OWU UI propagates to MCP within ~60 s
    without a service restart.

Both failure modes (URL empty, resolver error) surface as
:class:`OwuKnowledgeError` with an operator-friendly message rather
than a confusing 401 / raw SQL exception.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import TypeAdapter, ValidationError

from src.api.owu import OwuEndpoint
from src.common.api.owu import (
    OwuCollection,
    OwuKnowledgeDetail,
    OwuKnowledgeFilesListing,
    OwuPrompt,
    OwuPromptDetail,
    OwuSkill,
    OwuSkillDetail,
    OwuTool,
    OwuToolDetail,
)
from src.common.enums.api.header_type import HeaderType
from src.common.enums.api.header_value import HeaderValue
from src.core.api.http_api_client import HttpApiClient
from src.core.config import settings
from src.exceptions.http_api_exceptions import (
    HttpApiError,
    HttpStatusError,
)
from src.interfaces.owu.i_owu_api_key_resolver import IOwuApiKeyResolver
from src.interfaces.owu.i_owu_knowledge_service import IOwuKnowledgeService
from src.services.owu.owu_api_key_resolver import OwuApiKeyResolver

logger = logging.getLogger(__name__)


_REQUEST_TIMEOUT_SECONDS: float = 15.0

_owu_client = HttpApiClient(
    timeout=_REQUEST_TIMEOUT_SECONDS,
    name="owu",
)

_COLLECTION_LIST_ADAPTER = TypeAdapter(list[OwuCollection])
_PROMPT_LIST_ADAPTER = TypeAdapter(list[OwuPrompt])
_TOOL_LIST_ADAPTER = TypeAdapter(list[OwuTool])
_SKILL_LIST_ADAPTER = TypeAdapter(list[OwuSkill])


def _extract_items(raw: Any) -> list[dict[str, Any]]:
    """Pull collection rows out of either OWU response shape.

    Newer (paginated): ``{"items": [...], "total": N}``.
    Older (flat list):  ``[...]``.

    Anything else falls through to an empty list so the caller can
    raise a typed error rather than a confusing ``KeyError``.
    """
    if isinstance(raw, dict):
        items = raw.get("items")
        return items if isinstance(items, list) else []
    if isinstance(raw, list):
        return raw
    return []


def _extract_total(raw: Any, *, fallback: int) -> int:
    """Pull ``total`` from the paginated wrapper, or fall back when the
    legacy shape gave us a flat list (in which case the page IS the total)."""
    if isinstance(raw, dict):
        value = raw.get("total")
        if isinstance(value, int) and value >= 0:
            return value
    return fallback


class OwuKnowledgeError(RuntimeError):
    """Domain-level failure raised by :class:`OwuKnowledgeService`.

    Callers (MCP tool handlers, future integrations) catch this single
    exception class — they do not need to know about httpx /
    Pydantic / configuration internals to surface a useful message to
    the model.

    ``status_code`` mirrors the HTTP status when the failure was a
    non-2xx OWU response; ``None`` when the failure was local (config
    missing, JSON schema drift, network error).
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class OwuKnowledgeService(IOwuKnowledgeService):
    """Default :class:`IOwuKnowledgeService` — talks HTTPS to OWU.

    Stateless per call so concurrent MCP requests can share a single
    instance. All HTTP I/O goes through the module-level
    :data:`_owu_client` (a :class:`HttpApiClient`) so the connection
    pool is reused across requests and closed by the shared lifespan
    hook (:func:`src.core.api.http_api_client.close_all_http_clients`).

    The bearer token is fetched from OWU's own ``api_key`` table at
    request time via the injected :class:`IOwuApiKeyResolver` — the
    operator never copies a ``sk-...`` value into Alka's ``.env``.
    Only the OWU base URL stays in :data:`settings.openwebui_url`
    because it is genuinely Alka-side configuration (docker network
    name vs. native uvicorn vs. LAN host).
    """

    def __init__(
        self,
        api_key_resolver: IOwuApiKeyResolver | None = None,
    ) -> None:
        self._api_key_resolver = api_key_resolver or OwuApiKeyResolver()

    async def _require_config(self) -> tuple[str, str]:
        """Validate URL is set, fetch the current API key; raise a clear
        :class:`OwuKnowledgeError` on either failure."""
        url = (settings.openwebui_url or "").rstrip("/")
        if not url:
            raise OwuKnowledgeError(
                "OPENWEBUI_URL is not configured; cannot reach OWU knowledge.",
            )
        token = await self._api_key_resolver.get()
        return url, token

    def _auth_headers(self, token: str) -> dict[str, str]:
        """Build the Bearer auth header dict OWU expects on every call."""
        return {
            HeaderType.AUTHORIZATION: f"{HeaderValue.BEARER} {token}",
            HeaderType.ACCEPT: "application/json",
        }

    def _map_status_to_error(
        self,
        status_code: int,
        path: str,
    ) -> OwuKnowledgeError:
        """Convert an HTTP status into an operator-friendly
        :class:`OwuKnowledgeError`."""
        logger.warning("OWU GET %s returned HTTP %s", path, status_code)
        if status_code == 401:
            detail = (
                "Authentication failed — OWU rejected the admin "
                "API key. The key may have been revoked or expired; "
                "regenerate it in OWU UI → Settings → Account → "
                "API Keys with JWT Expiration = -1."
            )
        elif status_code == 404:
            detail = (
                "Endpoint not found — your Open WebUI version may not "
                "expose this path; check the upstream changelog."
            )
        else:
            detail = f"Open WebUI returned HTTP {status_code} on the requested path."
        return OwuKnowledgeError(detail, status_code=status_code)

    async def _get(self, path: str) -> Any:
        """Issue one authenticated GET to OWU and return parsed JSON.

        Centralises the wrapper interaction so the public methods stay
        small and stay in sync on retry / timeout / header policy. The
        helper is intentionally module-private — callers outside the
        service should not pass raw paths through.

        Failures are translated into :class:`OwuKnowledgeError` so the
        caller never sees a transport-specific exception type.
        """
        url, token = await self._require_config()
        try:
            resp = await _owu_client.get(
                f"{url}{path}",
                headers=self._auth_headers(token),
            )
            return resp.json()
        except HttpStatusError as exc:
            raise self._map_status_to_error(exc.status_code, path) from exc
        except json.JSONDecodeError as exc:
            logger.warning("OWU GET %s returned non-JSON body: %s", path, exc)
            raise OwuKnowledgeError(
                "Open WebUI returned a non-JSON body where one was expected.",
            ) from exc
        except HttpApiError as exc:
            logger.warning("OWU GET %s transport error: %s", path, exc)
            raise OwuKnowledgeError(
                "Open WebUI is unreachable — verify OPENWEBUI_URL and "
                "that the open-webui container is running.",
            ) from exc

    async def _get_text(self, path: str) -> str:
        """Authenticated GET → response body as text. Used for the file
        content endpoint which sometimes returns plain text instead of
        JSON depending on OWU version."""
        url, token = await self._require_config()
        try:
            resp = await _owu_client.get(
                f"{url}{path}",
                headers=self._auth_headers(token),
            )
            return resp.text
        except HttpStatusError as exc:
            raise self._map_status_to_error(exc.status_code, path) from exc
        except HttpApiError as exc:
            logger.warning("OWU GET %s transport error: %s", path, exc)
            raise OwuKnowledgeError(
                "Open WebUI is unreachable — verify OPENWEBUI_URL and "
                "that the open-webui container is running.",
            ) from exc

    async def list_collections(self) -> list[OwuCollection]:
        """Page through OWU's knowledge listing.

        OWU 0.6+ paginates ``/api/v1/knowledge/`` as
        ``{"items": [...], "total": N}``. Older versions returned a
        plain list. We tolerate both shapes and, in the paginated case,
        walk every page until we have all ``total`` items so a workspace
        with >PAGE_ITEM_COUNT collections still resolves correctly.
        """
        raw = await self._get(f"{OwuEndpoint.KNOWLEDGE_LIST}?page=1")
        items = _extract_items(raw)
        total = _extract_total(raw, fallback=len(items))

        try:
            collected = _COLLECTION_LIST_ADAPTER.validate_python(items)
        except ValidationError as exc:
            logger.error(
                "OWU /api/v1/knowledge returned unexpected item shape: %s",
                exc,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected knowledge item shape. "
                "Pin Alka-Homelab's OwuCollection model to your OWU "
                "version or upgrade Alka-Homelab.",
            ) from exc

        if not isinstance(raw, dict) or len(collected) >= total:
            return collected

        page = 2
        while len(collected) < total:
            more_raw = await self._get(f"{OwuEndpoint.KNOWLEDGE_LIST}?page={page}")
            more_items = _extract_items(more_raw)
            if not more_items:
                break
            try:
                collected.extend(
                    _COLLECTION_LIST_ADAPTER.validate_python(more_items),
                )
            except ValidationError as exc:
                logger.error(
                    "OWU /api/v1/knowledge page=%d returned unexpected item shape: %s",
                    page,
                    exc,
                )
                raise OwuKnowledgeError(
                    f"Open WebUI returned an unexpected knowledge item shape on page {page}.",
                ) from exc
            page += 1
            if page > 100:
                logger.warning(
                    "OWU pagination exceeded 100 pages — bailing out "
                    "with %d collections collected.",
                    len(collected),
                )
                break

        return collected

    async def get_collection(self, collection_id: str) -> OwuKnowledgeDetail:
        """Fetch one collection's metadata + materialised file list.

        OWU 0.9.x split the response in two: ``/api/v1/knowledge/{id}``
        carries metadata only (``files: null`` always), and the file
        list lives on ``/api/v1/knowledge/{id}/files`` together with
        inline ``data.content`` when extraction has completed. Older
        versions inlined ``files: [...]`` on the metadata endpoint.

        We probe both: read the metadata, then read ``/files`` and
        merge its ``items`` into :attr:`OwuKnowledgeDetail.files` so the
        consumer-facing shape stays stable across upstream versions.

        When extraction is still running (``data.status != 'completed'``
        on a file row), :attr:`OwuFile.content` stays ``None`` and the
        MCP tool falls back to the per-file ``get_file_content`` hop.
        """
        if not collection_id.strip():
            raise OwuKnowledgeError("collection_id must not be empty.")

        raw = await self._get(
            OwuEndpoint.KNOWLEDGE_DETAIL.format(collection_id=collection_id),
        )

        try:
            detail = OwuKnowledgeDetail.model_validate(raw)
        except ValidationError as exc:
            logger.error(
                "OWU /api/v1/knowledge/%s returned unexpected shape: %s | body head=%r",
                collection_id,
                exc,
                str(raw)[:500],
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected collection detail shape.",
            ) from exc

        if not detail.files:
            await self._populate_files_from_listing(detail)

        return detail

    async def _populate_files_from_listing(
        self,
        detail: OwuKnowledgeDetail,
    ) -> None:
        """Second-hop fetch to ``/api/v1/knowledge/{id}/files``.

        Mutates :attr:`OwuKnowledgeDetail.files` in place when the
        listing endpoint succeeds. On failure (404 for an older OWU that
        does not expose the endpoint, malformed JSON, etc.) we log and
        leave ``detail.files`` empty — the MCP tool will surface an
        ``empty collection`` message rather than crash, and the operator
        can spot the regression in the OWU logs.
        """
        path = OwuEndpoint.KNOWLEDGE_FILES.format(collection_id=detail.id)
        try:
            raw = await self._get(path)
        except OwuKnowledgeError as exc:
            if exc.status_code == 404:
                logger.info(
                    "OWU %s returned 404 — assuming pre-0.9 OWU without "
                    "the dedicated files listing endpoint.",
                    path,
                )
                return
            raise

        try:
            listing = OwuKnowledgeFilesListing.model_validate(raw)
        except ValidationError as exc:
            logger.error(
                "OWU %s returned unexpected shape: %s | body head=%r",
                path,
                exc,
                str(raw)[:500],
            )
            return

        detail.files = [item.to_owu_file() for item in listing.items]

    async def get_file_content(self, file_id: str) -> str:
        if not file_id.strip():
            raise OwuKnowledgeError("file_id must not be empty.")
        body = await self._get_text(
            OwuEndpoint.FILE_CONTENT.format(file_id=file_id),
        )
        try:
            import json as _json

            parsed = _json.loads(body)
        except (ValueError, TypeError):
            return body
        if isinstance(parsed, dict) and "content" in parsed:
            value = parsed["content"]
            return value if isinstance(value, str) else str(value)
        return body

    async def list_prompts(self) -> list[OwuPrompt]:
        """Fetch every prompt template — OWU returns a flat list.

        Unlike ``/api/v1/knowledge/`` which is paginated, OWU's
        ``/api/v1/prompts/`` returns the whole catalogue in one
        response (``list[PromptModel]``). The catalogue is typically
        small (handful of templates) so paginating would add roundtrip
        cost without saving bytes.
        """
        raw = await self._get(OwuEndpoint.PROMPT_LIST)
        if not isinstance(raw, list):
            logger.error(
                "OWU /api/v1/prompts returned non-list shape: %r",
                type(raw).__name__,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected prompts list shape (expected a JSON array).",
            )
        try:
            return _PROMPT_LIST_ADAPTER.validate_python(raw)
        except ValidationError as exc:
            logger.error(
                "OWU /api/v1/prompts returned unexpected item shape: %s",
                exc,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected prompt item shape. "
                "Pin Alka-Homelab's OwuPrompt model to your OWU version "
                "or upgrade Alka-Homelab.",
            ) from exc

    async def get_prompt(self, prompt_id: str) -> OwuPromptDetail:
        if not prompt_id.strip():
            raise OwuKnowledgeError("prompt_id must not be empty.")
        raw = await self._get(
            OwuEndpoint.PROMPT_DETAIL.format(prompt_id=prompt_id),
        )
        if raw is None:
            raise OwuKnowledgeError(
                f"Prompt {prompt_id!r} not found in Open WebUI.",
                status_code=404,
            )
        try:
            return OwuPromptDetail.model_validate(raw)
        except ValidationError as exc:
            logger.error(
                "OWU /api/v1/prompts/id/%s returned unexpected shape: %s",
                prompt_id,
                exc,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected prompt detail shape.",
            ) from exc

    async def list_tools(self) -> list[OwuTool]:
        """Fetch every tool's metadata — Python source is deferred.

        OWU's list endpoint sets ``defer_content=True`` so the response
        omits the (potentially large) Python module body for each tool.
        Call :meth:`get_tool` to materialise the body of a single tool
        when the model decides it's worth reading.
        """
        raw = await self._get(OwuEndpoint.TOOL_LIST)
        if not isinstance(raw, list):
            logger.error(
                "OWU /api/v1/tools returned non-list shape: %r",
                type(raw).__name__,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected tools list shape (expected a JSON array).",
            )
        try:
            return _TOOL_LIST_ADAPTER.validate_python(raw)
        except ValidationError as exc:
            logger.error(
                "OWU /api/v1/tools returned unexpected item shape: %s",
                exc,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected tool item shape. "
                "Pin Alka-Homelab's OwuTool model to your OWU version "
                "or upgrade Alka-Homelab.",
            ) from exc

    async def get_tool(self, tool_id: str) -> OwuToolDetail:
        if not tool_id.strip():
            raise OwuKnowledgeError("tool_id must not be empty.")
        raw = await self._get(
            OwuEndpoint.TOOL_DETAIL.format(tool_id=tool_id),
        )
        if raw is None:
            raise OwuKnowledgeError(
                f"Tool {tool_id!r} not found in Open WebUI.",
                status_code=404,
            )
        try:
            return OwuToolDetail.model_validate(raw)
        except ValidationError as exc:
            logger.error(
                "OWU /api/v1/tools/id/%s returned unexpected shape: %s",
                tool_id,
                exc,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected tool detail shape.",
            ) from exc

    async def list_skills(self) -> list[OwuSkill]:
        """Fetch every skill's metadata — content body is deferred.

        OWU's list response (``GET /api/v1/skills/``) can include the
        full ``content`` via ``extra='allow'`` on newer versions, but
        we still parse it through :class:`OwuSkill` which omits content
        on purpose: the catalogue listing stays compact, and the model
        fetches a single skill body via :meth:`get_skill` when it
        decides to read one. Same shape pattern as tools / prompts.
        """
        raw = await self._get(OwuEndpoint.SKILL_LIST)
        if not isinstance(raw, list):
            logger.error(
                "OWU /api/v1/skills returned non-list shape: %r",
                type(raw).__name__,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected skills list shape (expected a JSON array).",
            )
        try:
            return _SKILL_LIST_ADAPTER.validate_python(raw)
        except ValidationError as exc:
            logger.error(
                "OWU /api/v1/skills returned unexpected item shape: %s",
                exc,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected skill item shape. "
                "Pin Alka-Homelab's OwuSkill model to your OWU version "
                "or upgrade Alka-Homelab.",
            ) from exc

    async def get_skill(self, skill_id: str) -> OwuSkillDetail:
        if not skill_id.strip():
            raise OwuKnowledgeError("skill_id must not be empty.")
        raw = await self._get(
            OwuEndpoint.SKILL_DETAIL.format(skill_id=skill_id),
        )
        if raw is None:
            raise OwuKnowledgeError(
                f"Skill {skill_id!r} not found in Open WebUI.",
                status_code=404,
            )
        try:
            return OwuSkillDetail.model_validate(raw)
        except ValidationError as exc:
            logger.error(
                "OWU /api/v1/skills/id/%s returned unexpected shape: %s",
                skill_id,
                exc,
            )
            raise OwuKnowledgeError(
                "Open WebUI returned an unexpected skill detail shape.",
            ) from exc
