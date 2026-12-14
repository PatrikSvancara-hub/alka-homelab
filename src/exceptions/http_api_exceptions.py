"""Transport-level exceptions raised by :class:`HttpApiClient`.

Distinct from :class:`AppException` and its subclasses: those map to
HTTP responses our FastAPI surface returns to clients. The errors
below model failures of OUTBOUND calls (MLX gateway, OWU, SearXNG, Forge,
webhooks) and are caller-handled — they should NOT propagate
unhandled to the FastAPI exception handler, because doing so would
echo an upstream's failure as if it were ours (e.g. an upstream 401
would be surfaced verbatim).

Recommended pattern at every callsite::

    try:
        resp = await _client.post(path, json=req)
        result = resp.json(Resp)
    except HttpStatusError as exc:
        if exc.status_code == 404:
            return fallback_value
        raise SomeDomainError(...) from exc
    except HttpApiError as exc:
        logger.warning("upstream down: %s", exc)
        return degraded_result
"""

from __future__ import annotations


class HttpApiError(Exception):
    """Base for every transport failure surfaced by :class:`HttpApiClient`.

    Catch this when the caller does not care about the failure mode
    and just wants to fall through to a degraded path (e.g. webhook
    poster that logs and continues).
    """


class HttpTimeoutError(HttpApiError):
    """Connect / read / write / pool timeout reaching the upstream."""


class HttpStatusError(HttpApiError):
    """Non-2xx HTTP response.

    Exposes ``status_code`` + ``body`` + ``url`` as typed attributes
    so callers can branch (e.g. fall back to defaults on 404, surface
    401 as an auth failure to the user, treat 429 as retriable).
    """

    def __init__(self, status_code: int, body: str, url: str) -> None:
        self.status_code = status_code
        self.body = body
        self.url = url
        super().__init__(f"{url} → HTTP {status_code}: {body[:200]}")
