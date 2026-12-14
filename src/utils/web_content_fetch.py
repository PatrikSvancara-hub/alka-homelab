from __future__ import annotations

import asyncio
import html as html_lib
import ipaddress
import logging
import re
from urllib.parse import urljoin, urlsplit

from src.core.api.http_api_client import HttpApiClient
from src.utils.web_search_cache import cache_get, cache_put, make_key

logger = logging.getLogger(__name__)

_MAX_BODY_BYTES: int = 2_000_000
_MAX_REDIRECTS: int = 2
_TEXT_CONTENT_TYPES: tuple[str, ...] = ("text/html", "text/plain", "application/xhtml")

_fetch_semaphore = asyncio.Semaphore(6)

_client = HttpApiClient(timeout=5.0, follow_redirects=False, name="web-content")

_REDIRECT_STATUSES: frozenset[int] = frozenset({301, 302, 303, 307, 308})

_CONTENT_USER_AGENT: str = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
_CONTENT_HEADERS: dict[str, str] = {
    "User-Agent": _CONTENT_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "cs,sk,en,de,fr;q=0.9,*;q=0.5",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}


_DROP_BLOCKS_RE = re.compile(
    r"<(script|style|noscript|svg|head|nav|header|footer|form|iframe|template)\b.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_COOKIE_MODAL_RE = re.compile(
    r"<(div|section|aside)\b[^>]*(?:class|id)=\"[^\"]*"
    r"(?:cookies-info|cookie-consent|cookie-modal|cookie-popup|gdpr-modal|cookie-banner)"
    r"[^\"]*\"[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_BLOCK_BREAK_RE = re.compile(
    r"</(p|div|li|tr|h[1-6]|section|article|blockquote|pre)\s*>|<br\s*/?>",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"<[^>]+>")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_SPACES_RE = re.compile(r"[ \t]{2,}")


def extract_main_text(raw_html: str, max_chars: int) -> str:
    """Strip an HTML page down to its readable text, capped at ``max_chars``.

    Deliberately dependency-free (regex pipeline) — good enough for the
    "answer is on the page" use case; upgrade to a readability library
    only if live results prove insufficient (plan F2.1).
    """
    text = _COMMENT_RE.sub(" ", raw_html)
    text = _COOKIE_MODAL_RE.sub(" ", text)
    text = _DROP_BLOCKS_RE.sub(" ", text)
    text = _BLOCK_BREAK_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html_lib.unescape(text).replace("\xa0", " ")
    lines = [_SPACES_RE.sub(" ", ln).strip() for ln in text.splitlines()]
    text = "\n".join(ln for ln in lines if ln)
    text = _BLANK_LINES_RE.sub("\n\n", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0] + " …"
    return text


def _ip_is_public(ip_text: str) -> bool:
    try:
        return ipaddress.ip_address(ip_text).is_global
    except ValueError:
        return False


async def _resolve_ips(host: str) -> list[str]:
    """Resolve ``host`` to its IPs via the event-loop resolver."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None)
    return [info[4][0] for info in infos]


async def is_public_http_url(url: str) -> bool:
    """True when ``url`` is http(s) AND every resolved IP is globally
    routable (no loopback / RFC-1918 / link-local / reserved targets).

    Known residual risk (accepted, documented in the plan): a DNS
    rebinding between this check and the actual GET could flip the
    target — the URLs additionally passed the proxy's reachability
    guard moments earlier, and the stack is LAN-only behind Caddy.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        ips = await _resolve_ips(parts.hostname)
    except OSError:
        return False
    return bool(ips) and all(_ip_is_public(ip) for ip in ips)


def _looks_textual(content_type: str) -> bool:
    ct = (content_type or "").lower()
    return any(ct.startswith(t) for t in _TEXT_CONTENT_TYPES)


async def _fetch_one(url: str, *, max_chars: int, timeout: float) -> str | None:
    """GET one pre-validated URL; returns extracted text or None.

    Follows at most ``_MAX_REDIRECTS`` redirects, re-running the SSRF
    check on every hop target. Any failure is non-fatal (None).

    Cloudflare interstitial: Alza-class sites answer the
    first request from a fresh connection with a 403 challenge even
    when the browser-like headers are correct — the second request on
    the same connection succeeds. Retry once on 403/429 before giving
    up.
    """
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        if not await is_public_http_url(current):
            logger.info("web_content: SSRF guard rejected %r", current)
            return None
        resp = None
        for attempt in range(2):
            try:
                resp = await _client.get(
                    current, headers=_CONTENT_HEADERS, timeout=timeout, raise_on_error=False
                )
            except Exception as exc:
                logger.info("web_content: GET %r failed: %s", current, exc)
                return None
            if resp.status_code not in (403, 429):
                break
            if attempt == 0:
                await asyncio.sleep(0.3)

        if resp.status_code in _REDIRECT_STATUSES:
            location = (resp.headers.get("location") or "").strip()
            if not location:
                return None
            current = urljoin(current, location)
            continue

        if resp.status_code != 200:
            return None
        if not _looks_textual(resp.headers.get("content-type", "")):
            return None
        body = resp.body[:_MAX_BODY_BYTES]
        text = extract_main_text(body.decode("utf-8", errors="replace"), max_chars)
        return text or None

    logger.info("web_content: redirect limit exceeded for %r", url)
    return None


async def fetch_page_texts(
    urls: list[str],
    *,
    max_chars: int,
    timeout: float,
) -> list[tuple[str, str]]:
    """Fetch + extract text for each URL; returns ``[(url, text)]``.

    Failures are dropped silently (search snippets remain the fallback).
    Per-URL TTL cache shares extracted pages across users and queries.
    """

    async def _one(url: str) -> tuple[str, str] | None:
        key = make_key("web_content", url, max_chars)
        cached = cache_get(key)
        if cached is not None:
            return (url, cached) if cached else None
        async with _fetch_semaphore:
            text = await _fetch_one(url, max_chars=max_chars, timeout=timeout)
        cache_put(key, text or "")
        return (url, text) if text else None

    results = await asyncio.gather(*(_one(u) for u in urls), return_exceptions=True)
    pages: list[tuple[str, str]] = []
    for item in results:
        if isinstance(item, BaseException):
            logger.warning("web_content: fetch task crashed: %s", item)
            continue
        if item is not None:
            pages.append(item)
    return pages
