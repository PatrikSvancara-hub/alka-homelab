"""Thin reusable wrapper over httpx built around CoreHttpRequest / CoreHttpResponse.

Service code never imports ``httpx`` directly — it constructs one
:class:`HttpApiClient` per integration (typically at module level)
and either:

  * builds an :class:`ICoreHttpRequest` and calls :meth:`HttpApiClient.send`, or
  * uses the per-verb shortcuts (:meth:`get` / :meth:`post` / …) that
    build the request internally.

Every call returns an :class:`ICoreHttpResponse` — caller decides
parsing via ``resp.json(MyModel)`` / ``resp.text`` / ``resp.body`` /
``resp.status_code``, the same way TypeScript's
``response.json<T>()`` and Java's ``ResponseEntity<T>`` work. No
separate "typed vs raw vs probe" method families.

Default behaviour raises :class:`HttpStatusError` on non-2xx. Opt out
per call with ``raise_on_error=False`` for probes / liveness checks
that want to branch on ``resp.status_code`` without a try/except.

Lifecycle: every instance auto-registers in :data:`_SHUTDOWN_REGISTRY`
at construction time. One :func:`close_all_http_clients` call from
each FastAPI lifespan shutdown closes every active client — no
per-module ``close_*_client()`` boilerplate.

Errors live in :mod:`src.exceptions.http_api_exceptions` — import the
typed exception classes from there to branch on transport failures
(``HttpStatusError.status_code``, …).
"""

from __future__ import annotations

import ipaddress
import logging
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from src.core.layer.api import CoreHttpRequest, CoreHttpResponse
from src.exceptions.http_api_exceptions import (
    HttpApiError,
    HttpStatusError,
    HttpTimeoutError,
)
from src.interfaces.api.i_core_http_request import HeaderMap, ICoreHttpRequest
from src.interfaces.api.i_core_http_response import ICoreHttpResponse
from src.utils.serialization.serializer_provider import (
    AppBaseModel,
    SerializerProvider,
)

__all__ = [
    "HeaderMap",
    "HttpApiClient",
    "close_all_http_clients",
    "get",
    "head",
    "post",
    "reset_registry_for_tests",
]


_SCHEME_PREFIX_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://")

_DNS_HOSTNAME_RE = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)*\.?"
)

_ZONE_ID_RE = re.compile(r"[A-Za-z0-9.\-]*")


def _safe_host_label(host: str) -> str | None:
    """Label-safe form of a normalized hostname, or None when unusable.

    Anything rejected here falls back to the constant ``ad-hoc`` label —
    raw input is never echoed into a logger name.
    """
    if ":" in host:
        literal, _, zone = host.partition("%")
        try:
            ipaddress.IPv6Address(literal)
        except ValueError:
            return None
        if not _ZONE_ID_RE.fullmatch(zone):
            return None
        return f"[{host}]"
    if "%" in host:
        return None
    if len(host) > 253 or not _DNS_HOSTNAME_RE.fullmatch(host):
        return None
    return host


class HttpApiClient:
    """Reusable httpx wrapper. One instance per integration.

    Construct at module level, reuse across calls, let
    :func:`close_all_http_clients` shut everything down from the app
    lifespan. Use as an async context manager for one-shot scripts.

    Args:
        base_url:          Joined with ``request.path`` on every call.
                           ``None`` requires absolute URLs at call
                           sites (one-off webhooks, dynamic URL probes).
                           A request can override the client base via
                           ``CoreHttpRequest.base_url``.
        timeout:           Default timeout. Plain ``float`` applies
                           uniformly across phases; pass
                           ``httpx.Timeout`` for per-phase control.
                           Override per call via ``request.timeout``
                           or the ``timeout`` kwarg on the shortcuts.
        default_headers:   Static headers attached to every request
                           (e.g. User-Agent, static Bearer). Keys may
                           be ``str`` or :class:`HeaderType` members.
        follow_redirects:  Forwarded to ``httpx.AsyncClient``. Default
                           ``False`` matches httpx. URL-probe callers
                           that need to chase 301/302 should opt in.
        name:              Logger / telemetry label. Derived from
                           ``base_url`` when omitted.

    Auth note:
        Static Bearer: put ``Authorization`` in ``default_headers``::

            HttpApiClient(
                default_headers={
                    HeaderType.AUTHORIZATION:
                        f"{HeaderValue.BEARER} {token}",
                },
            )

        Dynamic Bearer: pass per-call ``headers=`` with a freshly
        resolved token (the shortcut methods accept ``headers=``;
        :meth:`send` callers put them on the request).
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout: float | httpx.Timeout = 30.0,
        default_headers: HeaderMap | None = None,
        follow_redirects: bool = False,
        name: str | None = None,
    ) -> None:
        self._base_url = base_url or ""
        self._timeout = timeout if isinstance(timeout, httpx.Timeout) else httpx.Timeout(timeout)
        self._default_headers: dict[str, str] = {
            str(k): str(v) for k, v in (default_headers or {}).items()
        }
        self._follow_redirects = follow_redirects
        self._name = name or self._derive_name(base_url)
        self._logger = logging.getLogger(f"http.{self._name}")
        self._client: httpx.AsyncClient | None = None
        _SHUTDOWN_REGISTRY.add(self)

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                headers=self._default_headers,
                follow_redirects=self._follow_redirects,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        _SHUTDOWN_REGISTRY.discard(self)

    async def __aenter__(self) -> HttpApiClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def send(
        self,
        request: ICoreHttpRequest,
        *,
        raise_on_error: bool = True,
    ) -> ICoreHttpResponse:
        """Send an :class:`ICoreHttpRequest`, return an
        :class:`ICoreHttpResponse`.

        ``raise_on_error=True`` (default) raises
        :class:`HttpStatusError` on non-2xx so happy-path callers can
        treat the return as guaranteed 2xx. Pass ``False`` for probes
        / liveness checks that want to inspect ``resp.status_code``
        directly.

        Body fields on the request are mutually exclusive — the
        :class:`CoreHttpRequest` constructor enforces this. Pydantic
        ``json`` bodies are serialised via
        :class:`SerializerProvider` (``exclude_none``) so the wire
        payload matches what ``model_dump(exclude_none=True)``
        produces.
        """
        client = self._ensure_client()
        url = self._resolve_url(request.base_url, request.path)
        headers = self._merge_headers(request.headers)
        body_kwargs = self._encode_body(request)
        timeout = self._resolve_timeout(request.timeout)

        t0 = time.monotonic()
        try:
            raw_resp = await client.request(
                request.method,
                url,
                params=request.query_params,
                headers=headers,
                timeout=timeout,
                **body_kwargs,
            )
        except httpx.TimeoutException as exc:
            raise HttpTimeoutError(
                f"{self._name}: {request.method} {url} timed out",
            ) from exc
        except httpx.HTTPError as exc:
            raise HttpApiError(
                f"{self._name}: {request.method} {url} failed: {type(exc).__name__}",
            ) from exc

        duration_ms = int((time.monotonic() - t0) * 1000)
        self._logger.info(
            "%s %s → %d (%d ms)",
            request.method,
            url,
            raw_resp.status_code,
            duration_ms,
        )

        if raise_on_error and raw_resp.status_code >= 400:
            raise HttpStatusError(
                status_code=raw_resp.status_code,
                body=raw_resp.text,
                url=str(raw_resp.url),
            )

        return CoreHttpResponse(
            status_code=raw_resp.status_code,
            headers={k.lower(): v for k, v in raw_resp.headers.items()},
            body=raw_resp.content,
            final_url=str(raw_resp.url),
        )

    async def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: HeaderMap | None = None,
        timeout: float | httpx.Timeout | None = None,
        raise_on_error: bool = True,
    ) -> ICoreHttpResponse:
        """Shortcut: ``GET path`` → response. Builds a
        :class:`CoreHttpRequest` and calls :meth:`send`."""
        return await self.send(
            CoreHttpRequest(
                method="GET",
                path=path,
                query_params=params,
                headers=headers,
                timeout=timeout,
            ),
            raise_on_error=raise_on_error,
        )

    async def post(
        self,
        path: str,
        *,
        json: AppBaseModel | Any = None,
        form_data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        content: bytes | str | None = None,
        params: dict[str, Any] | None = None,
        headers: HeaderMap | None = None,
        timeout: float | httpx.Timeout | None = None,
        raise_on_error: bool = True,
    ) -> ICoreHttpResponse:
        """Shortcut: ``POST path`` → response. ``json`` accepts a
        Pydantic :class:`AppBaseModel` directly — no manual
        ``model_dump`` at the call site."""
        return await self.send(
            CoreHttpRequest(
                method="POST",
                path=path,
                json=json,
                form_data=form_data,
                files=files,
                content=content,
                query_params=params,
                headers=headers,
                timeout=timeout,
            ),
            raise_on_error=raise_on_error,
        )

    async def put(
        self,
        path: str,
        *,
        json: AppBaseModel | Any = None,
        form_data: dict[str, Any] | None = None,
        content: bytes | str | None = None,
        params: dict[str, Any] | None = None,
        headers: HeaderMap | None = None,
        timeout: float | httpx.Timeout | None = None,
        raise_on_error: bool = True,
    ) -> ICoreHttpResponse:
        return await self.send(
            CoreHttpRequest(
                method="PUT",
                path=path,
                json=json,
                form_data=form_data,
                content=content,
                query_params=params,
                headers=headers,
                timeout=timeout,
            ),
            raise_on_error=raise_on_error,
        )

    async def patch(
        self,
        path: str,
        *,
        json: AppBaseModel | Any = None,
        form_data: dict[str, Any] | None = None,
        content: bytes | str | None = None,
        params: dict[str, Any] | None = None,
        headers: HeaderMap | None = None,
        timeout: float | httpx.Timeout | None = None,
        raise_on_error: bool = True,
    ) -> ICoreHttpResponse:
        return await self.send(
            CoreHttpRequest(
                method="PATCH",
                path=path,
                json=json,
                form_data=form_data,
                content=content,
                query_params=params,
                headers=headers,
                timeout=timeout,
            ),
            raise_on_error=raise_on_error,
        )

    async def delete(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: HeaderMap | None = None,
        timeout: float | httpx.Timeout | None = None,
        raise_on_error: bool = True,
    ) -> ICoreHttpResponse:
        return await self.send(
            CoreHttpRequest(
                method="DELETE",
                path=path,
                query_params=params,
                headers=headers,
                timeout=timeout,
            ),
            raise_on_error=raise_on_error,
        )

    async def head(
        self,
        path: str,
        *,
        headers: HeaderMap | None = None,
        timeout: float | httpx.Timeout | None = None,
        raise_on_error: bool = True,
    ) -> ICoreHttpResponse:
        """HEAD → response (body is always empty for HEAD).

        Pass ``raise_on_error=False`` for liveness probes that need to
        branch on ``resp.status_code`` (HEAD-then-GET fallback,
        405-tolerant checks)."""
        return await self.send(
            CoreHttpRequest(
                method="HEAD",
                path=path,
                headers=headers,
                timeout=timeout,
            ),
            raise_on_error=raise_on_error,
        )

    def _resolve_url(self, request_base: str | None, path: str) -> str:
        """Pick the URL to send. Absolute paths win; per-request
        ``base_url`` overrides the client-level one."""
        if path.startswith(("http://", "https://")):
            return path
        if request_base:
            return f"{request_base.rstrip('/')}/{path.lstrip('/')}"
        return path

    def _merge_headers(self, request_headers: HeaderMap | None) -> dict[str, str]:
        """Per-request headers override client defaults on key clash."""
        merged = dict(self._default_headers)
        if request_headers:
            for k, v in request_headers.items():
                merged[str(k)] = str(v)
        return merged

    def _resolve_timeout(
        self,
        request_timeout: float | httpx.Timeout | None,
    ) -> httpx.Timeout | None:
        """``None`` from the request means "keep client default"."""
        if request_timeout is None:
            return None
        if isinstance(request_timeout, httpx.Timeout):
            return request_timeout
        return httpx.Timeout(request_timeout)

    @staticmethod
    def _encode_body(request: ICoreHttpRequest) -> dict[str, Any]:
        """Translate the request's body field into the right httpx
        kwarg. The mutual-exclusion invariant is already enforced by
        :class:`CoreHttpRequest.__post_init__`, so at most one branch
        contributes here."""
        body_json = request.json
        if body_json is not None:
            if isinstance(body_json, AppBaseModel):
                return {"json": SerializerProvider.to_dict(body_json)}
            return {"json": body_json}
        if request.form_data is not None:
            return {"data": request.form_data}
        if request.files is not None:
            return {"files": request.files}
        if request.content is not None:
            return {"content": request.content}
        return {}

    @staticmethod
    def _derive_name(base_url: str | None) -> str:
        """Derive a log-safe client label: scheme + host + port, nothing else.

        The previous implementation copied the whole netloc into the
        ``http.<name>`` logger name, exposing userinfo in log records.
        Path, query and fragment are dropped; IPv6 hosts are re-bracketed.
        Anything without a usable host — or with an invalid port — falls
        back to a constant label; the raw input is never echoed.
        """
        if not base_url:
            return "ad-hoc"
        try:
            if _SCHEME_PREFIX_RE.match(base_url) or base_url.startswith("//"):
                parts = urlsplit(base_url)
            else:
                parts = urlsplit(f"//{base_url}")
            host = parts.hostname
            if not host:
                return "ad-hoc"
            label = _safe_host_label(host)
            if label is None:
                return "ad-hoc"
            if parts.port is not None:
                label = f"{label}:{parts.port}"
            scheme = parts.scheme.lower()
            return f"{scheme}://{label}" if scheme else label
        except ValueError:
            return "ad-hoc"


_SHUTDOWN_REGISTRY: set[HttpApiClient] = set()


async def close_all_http_clients() -> None:
    """Close every :class:`HttpApiClient` constructed in this process.

    Call from each FastAPI lifespan shutdown. Idempotent — calling it
    twice in a row is a no-op the second time. New clients added in
    any module participate automatically — no per-module shutdown
    boilerplate.
    """
    log = logging.getLogger("http")
    for client in list(_SHUTDOWN_REGISTRY):
        try:
            await client.close()
        except Exception as exc:
            log.warning(
                "close failed for %s: %s",
                client._name,
                type(exc).__name__,
            )
    _SHUTDOWN_REGISTRY.clear()


def reset_registry_for_tests() -> None:
    """Drop the registry without closing — for test fixture teardown."""
    _SHUTDOWN_REGISTRY.clear()


async def get(
    url: str,
    *,
    timeout: float = 30.0,
    params: dict[str, Any] | None = None,
    headers: HeaderMap | None = None,
    raise_on_error: bool = True,
) -> ICoreHttpResponse:
    """One-off GET → :class:`ICoreHttpResponse`. Creates and disposes a
    short-lived client. Use for webhooks / probes that do not justify
    a module-level :class:`HttpApiClient`."""
    async with HttpApiClient(timeout=timeout) as c:
        return await c.get(
            url,
            params=params,
            headers=headers,
            raise_on_error=raise_on_error,
        )


async def post(
    url: str,
    *,
    json: AppBaseModel | Any = None,
    timeout: float = 30.0,
    params: dict[str, Any] | None = None,
    headers: HeaderMap | None = None,
    raise_on_error: bool = True,
) -> ICoreHttpResponse:
    """One-off POST → :class:`ICoreHttpResponse`. Creates and disposes
    a short-lived client."""
    async with HttpApiClient(timeout=timeout) as c:
        return await c.post(
            url,
            json=json,
            params=params,
            headers=headers,
            raise_on_error=raise_on_error,
        )


async def head(
    url: str,
    *,
    timeout: float = 10.0,
    headers: HeaderMap | None = None,
    raise_on_error: bool = True,
) -> ICoreHttpResponse:
    """One-off HEAD → :class:`ICoreHttpResponse`. Creates and disposes
    a short-lived client."""
    async with HttpApiClient(timeout=timeout) as c:
        return await c.head(
            url,
            headers=headers,
            raise_on_error=raise_on_error,
        )
