"""Validate candidate URLs from the SearXNG proxy.

``validate_urls`` probes candidates in parallel and checks each redirect
hop before connecting. It accepts a successful HTTP response only when
the final host matches the original host.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from collections import OrderedDict
from urllib.parse import urljoin, urlsplit

from src.common.enums.api.header_type import HeaderType
from src.core.api.http_api_client import HeaderMap, HttpApiClient
from src.core.config import settings
from src.exceptions.http_api_exceptions import HttpApiError, HttpTimeoutError

logger = logging.getLogger(__name__)

_url_probe = HttpApiClient(
    timeout=5.0,
    follow_redirects=False,
    name="url-probe",
)


_TRAILING_PUNCT: str = ".,;:!?"


DEFAULT_VALIDATE_TIMEOUT_S: float = 3.0

DEFAULT_VALIDATE_CONCURRENCY: int = 16

_VALIDATE_USER_AGENT: str = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


def _normalize_url(url: str) -> str:
    """Canonical form for set comparison.

    Lowercases scheme + host (both are case-insensitive on the wire) but
    preserves path / query bytes — many sites are case-sensitive there.
    Strips trailing slash and the sentence-punctuation suffixes that are
    never part of a URL.
    """
    cleaned = url.strip()

    while cleaned and cleaned[-1] in _TRAILING_PUNCT:
        cleaned = cleaned[:-1]

    cleaned = cleaned.rstrip("/")

    parts = cleaned.split("/", 3)
    if len(parts) >= 3 and parts[0].lower() in ("http:", "https:"):
        parts[0] = parts[0].lower()
        parts[2] = parts[2].lower()
        cleaned = "/".join(parts)

    return cleaned


def _host_of(url: str) -> str:
    """Return the lowercase host of ``url`` without port.

    Used to detect typo-squat / parked-domain redirects: a HEAD on
    ``gybeam.cz`` that follows redirects to ``parkingcrew.net`` is not
    a valid citation for ``gybeam.cz``.
    """
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    return host


def _hosts_match(original: str, final: str) -> bool:
    """True when ``final`` belongs to the same site as ``original``.

    Accepts exact match, ``www.``/``m.`` add/strip (mobile variants:
    Alza-class shops serve ``m.<domain>`` and the guard's
    bare-subdomain rule rejected ``m.alza.sk`` as cross-site, dropping
    perfectly good results), and any host that ends in
    ``.<original-registrable-host>`` so subdomain redirects (e.g.
    ``gymbeam.cz → www.gymbeam.cz`` or ``shop.gymbeam.cz``) still pass.
    Cross-domain redirects (``gybeam.cz → parkingcrew.net``) fail.
    """
    if not original or not final:
        return False
    if original == final:
        return True

    def _bare(h: str) -> str:
        for prefix in ("www.", "m."):
            if h.startswith(prefix):
                return h[len(prefix) :]
        return h

    if _bare(original) == _bare(final):
        return True

    return _bare(final).endswith("." + _bare(original)) or _bare(original).endswith(
        "." + _bare(final)
    )


_MAX_PROBE_HOPS: int = 6

_MAX_PROBE_BODY_BYTES: int = 2 * 1024 * 1024

_EXTRA_BLOCKED_NETS = [
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"),
]


def _now() -> float:
    """Monotonic clock seam (tests fake this to exercise budgets/expiry)."""
    return time.monotonic()


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True only for globally-routable unicast addresses.

    Blocks (P8): loopback (::1/127.8), RFC-1918, CGNAT 100.64/10 and other
    ``is_private`` ranges, link-local incl. the 169.254.169.254 cloud
    metadata endpoint, IPv6 ULA fc00::/7, reserved, multicast, unspecified.
    IPv4-mapped IPv6 (::ffff:x) is unrolled so a mapped literal cannot
    smuggle a blocked v4 address past the checks.
    """
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.version == 4 and any(ip in net for net in _EXTRA_BLOCKED_NETS):
        return False
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


async def _resolve_ips(
    host: str, port: int = 80
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve ``host`` to deduplicated IPs; DNS failure → empty list.

    Runs in a worker thread (stdlib resolver is blocking). Tests stub
    this function directly to simulate internal / flipping DNS.
    """
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return []

    out: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    seen: set[str] = set()
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if raw not in seen:
            seen.add(raw)
            out.append(ip)
    return out


async def _target_is_public(host: str, port: int) -> tuple[bool, list]:
    """(allowed, resolved_ips) — IP literals checked directly, hostnames
    via DNS; ANY non-public answer (or DNS failure) rejects the hop."""
    if _is_ip_literal(host):
        try:
            ips = [ipaddress.ip_address(host)]
        except ValueError:
            return False, []
    else:
        ips = await _resolve_ips(host, port)
    if not ips or not all(_ip_is_public(ip) for ip in ips):
        return False, ips
    return True, ips


async def _probe(
    url: str,
    timeout: float,
    deadline: float | None = None,
) -> tuple[bool, str]:
    """Return ``(ok, reason)`` for one URL reachability probe.

    ``reason`` is a short metric label (``''`` on success, else one of
    ``scheme/host/ssrf/timeout/fetch/rebind/status/size/mismatch/budget/
    hops``) used for the per-batch reject tally.

    HEAD first — fast and bandwidth-cheap. Some servers reject HEAD
    with 405/501; we then retry with a partial GET (``Range: bytes=0-0``)
    which is light enough to be safe but exercises the same routing /
    redirect chain the user's browser would.

    P8 security model — redirects are walked hop by hop:
      * every hop target (IP literal or every DNS answer) must be a
        globally-routable public address BEFORE its request is sent,
      * after each response the host is re-resolved and the address sets
        compared — a TTL-0 rebinding flip (public at check time, private
        at connect time) is rejected when the re-resolve no longer
        intersects,
      * the chain is capped at ``_MAX_PROBE_HOPS`` and the terminal body
        at ``_MAX_PROBE_BODY_BYTES``.
    P11: ``deadline`` is a monotonic end-to-end budget shared by the
    whole batch — checked before every await that can block (resolve,
    HEAD, GET) so worst-case wall time does not scale with hop count.
    Residual (documented): the check-vs-connect window inside one hop is
    millisecond-scale and the probe leaks no response body to the
    caller, so a rebinding race yields at most a blind internal request;
    ``getaddrinfo`` runs in a worker thread and cannot be cancelled —
    the deadline only prevents its RESULT from spawning further work.
    """
    original_host = _host_of(url)
    if not original_host:
        return False, "host"

    headers: HeaderMap = {
        HeaderType.USER_AGENT: _VALIDATE_USER_AGENT,
        HeaderType.ACCEPT: "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "cs,sk,en,de,fr;q=0.9,*;q=0.5",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
    }

    current = url
    for _hop in range(_MAX_PROBE_HOPS):
        if deadline is not None and _now() >= deadline:
            return False, "budget"
        parsed = urlsplit(current)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return False, "scheme"
        host = (parsed.hostname or "").lower()
        if not host:
            return False, "host"
        port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)

        allowed, pre_ips = await _target_is_public(host, port)
        if not allowed:
            logger.info(
                "url_guard: SSRF gate rejected hop %s://%s:%s (non-public address)",
                scheme,
                host,
                port,
            )
            return False, "ssrf"

        hop_timeout = timeout
        if deadline is not None:
            left = deadline - _now()
            if left < 0.25:
                return False, "budget"
            hop_timeout = min(timeout, left)

        try:
            resp = await _url_probe.head(
                current,
                headers=headers,
                timeout=hop_timeout,
                raise_on_error=False,
            )
            if resp.status_code in (405, 501) or resp.status_code >= 400:
                if deadline is not None:
                    left = deadline - _now()
                    if left < 0.25:
                        return False, "budget"
                    get_timeout = min(timeout, left)
                else:
                    get_timeout = timeout
                resp = await _url_probe.get(
                    current,
                    headers={**headers, "Range": "bytes=0-0"},
                    timeout=get_timeout,
                    raise_on_error=False,
                )
        except HttpTimeoutError as exc:
            logger.debug("url_guard: probe timed out for %s — %s", current, exc)
            return False, "timeout"
        except HttpApiError as exc:
            logger.debug("url_guard: probe failed for %s — %s", current, exc)
            return False, "fetch"

        if not _is_ip_literal(host):
            if deadline is not None and _now() >= deadline:
                return False, "budget"
            post_ips = await _resolve_ips(host, port)
            if not (set(post_ips) & set(pre_ips)):
                logger.info(
                    "url_guard: DNS rebinding suspected on %s — rejected",
                    host,
                )
                return False, "rebind"

        location = resp.headers.get("location")
        if 300 <= resp.status_code < 400 and location:
            current = urljoin(current, location)
            continue

        if not (200 <= resp.status_code < 400):
            return False, "status"

        try:
            declared = int(resp.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        body = getattr(resp, "body", b"") or b""
        if declared > _MAX_PROBE_BODY_BYTES or len(body) > _MAX_PROBE_BODY_BYTES:
            logger.info("url_guard: response too large at %s — rejected", current)
            return False, "size"

        final_host = _host_of(resp.final_url)
        if not _hosts_match(original_host, final_host):
            logger.info(
                "url_guard: host mismatch after redirect — %s → %s (rejected)",
                original_host,
                final_host,
            )
            return False, "mismatch"

        return True, ""

    logger.info("url_guard: redirect chain too long for %s — rejected", url)
    return False, "hops"


class _VerdictCache:
    """Normalized-URL → ``(verdict, expires_at)`` LRU cache (P10, #453).

    Invariants (P8 audit, Terra Fáza 10):
      * a cache hit means ZERO I/O — no DNS resolve, no HEAD, no GET;
        the cache never justifies a network call outside :func:`_probe`,
      * negative verdicts live longer (a reject only ever tightens
        security, and re-probing rejects was the B6 loop), positive ones
        a conservative TTL — a cached ALLOW skips the fresh DNS/SSRF
        gate for its duration, a documented trust trade-off,
      * TTL <= 0 disables caching for that polarity (rollback knob).

    Every operation is synchronous, so the asyncio event loop can never
    interleave a partial read/write — no locking is needed. Two parallel
    probes of the same URL (within one batch) may both run; the last
    verdict simply overwrites — no state can be corrupted.
    """

    def __init__(self) -> None:
        self._entries: OrderedDict[str, tuple[bool, float]] = OrderedDict()
        self.hits_positive = 0
        self.hits_negative = 0
        self.misses = 0
        self.expired = 0

    @staticmethod
    def _ttl(verdict: bool) -> float:
        if verdict:
            return float(settings.web_searxng_proxy_url_guard_cache_ttl_positive_s)
        return float(settings.web_searxng_proxy_url_guard_cache_ttl_negative_s)

    def get(self, key: str) -> bool | None:
        entry = self._entries.get(key)
        if entry is None:
            self.misses += 1
            return None
        verdict, expires_at = entry
        if self._ttl(verdict) <= 0:
            self._entries.pop(key, None)
            self.misses += 1
            return None
        if _now() >= expires_at:
            self._entries.pop(key, None)
            self.expired += 1
            return None
        if verdict:
            self.hits_positive += 1
        else:
            self.hits_negative += 1
        self._entries.move_to_end(key)
        return verdict

    def set(self, key: str, verdict: bool) -> None:
        max_entries = int(settings.web_searxng_proxy_url_guard_cache_max_entries)
        if max_entries <= 0:
            self._entries.clear()
            return
        ttl = self._ttl(verdict)
        if ttl <= 0:
            return
        self._entries[key] = (verdict, _now() + ttl)
        self._entries.move_to_end(key)
        while len(self._entries) > max_entries:
            self._entries.popitem(last=False)

    def clear(self) -> None:
        self._entries.clear()
        self.hits_positive = self.hits_negative = self.misses = self.expired = 0


_verdict_cache = _VerdictCache()


async def validate_urls(
    urls: list[str],
    *,
    timeout: float = DEFAULT_VALIDATE_TIMEOUT_S,
    concurrency: int = DEFAULT_VALIDATE_CONCURRENCY,
    budget: float | None = None,
) -> set[str]:
    """Validate ``urls`` in parallel; return the set of normalized survivors.

    The caller checks membership in the returned set using
    ``_normalize_url(candidate) in survivors``. Bounded concurrency
    keeps the load reasonable when SearXNG returns the full max-results
    page; the shared :data:`_url_probe` client uses httpx default
    connection-pool limits (100 max, 20 keepalive) which comfortably
    cover the typical SearXNG max-results batches.

    P11: ``budget`` is one monotonic deadline (default: config) shared
    by every URL of the call — worst-case wall time of a batch is the
    budget, not budget × hops. Per-batch reject metrics (reason tally,
    probe count, elapsed) are logged.

    Verdicts are cached per normalized URL (:class:`_VerdictCache`): a
    hit answers with zero I/O, which also ends the B6 re-probe loop on
    SearXNG fetch-cache hits. The key class is as wide as the Layer-2
    allowlist class (trailing ``.``/``/`` variants share one verdict) —
    by design, since those variants are interchangeable for the caller.
    """
    if not urls:
        return set()

    if budget is None:
        budget = float(settings.web_searxng_proxy_url_guard_budget_s)
    deadline = _now() + budget

    sem = asyncio.Semaphore(concurrency)
    before = (
        _verdict_cache.hits_positive,
        _verdict_cache.hits_negative,
        _verdict_cache.misses,
        _verdict_cache.expired,
    )
    started = _now()

    async def _one(url: str) -> tuple[str, bool, str, bool]:
        key = _normalize_url(url)
        cached = _verdict_cache.get(key)
        if cached is not None:
            return url, cached, "", False
        async with sem:
            try:
                ok, reason = await _probe(url, timeout=timeout, deadline=deadline)
            except Exception:
                logger.warning(
                    "url_guard: probe crashed for %r — rejected individually",
                    url,
                    exc_info=True,
                )
                return url, False, "crash", True
        if reason == "budget":
            return url, False, reason, True
        _verdict_cache.set(key, ok)
        return url, ok, reason, True

    results = await asyncio.gather(
        *(_one(u) for u in urls),
        return_exceptions=False,
    )

    survivors: set[str] = set()
    rejects: dict[str, int] = {}
    probed = 0
    for url, ok, reason, was_probed in results:
        if was_probed:
            probed += 1
        if ok:
            survivors.add(_normalize_url(url))
        elif was_probed:
            rejects[reason or "unknown"] = rejects.get(reason or "unknown", 0) + 1

    pos_hits = _verdict_cache.hits_positive - before[0]
    neg_hits = _verdict_cache.hits_negative - before[1]
    elapsed_ms = int((_now() - started) * 1000)
    line = (
        "url_guard: batch urls=%d probed=%d survivors=%d rejects=%s "
        "elapsed=%dms cache_pos=%d cache_neg=%d"
    )
    if rejects:
        logger.info(
            line,
            len(urls),
            probed,
            len(survivors),
            rejects,
            elapsed_ms,
            pos_hits,
            neg_hits,
        )
    else:
        logger.debug(
            line,
            len(urls),
            probed,
            len(survivors),
            rejects,
            elapsed_ms,
            pos_hits,
            neg_hits,
        )

    return survivors
