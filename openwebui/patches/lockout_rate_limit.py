"""
Alka-Homelab two-stage sign-in lockout for Open WebUI.

Mounted into the OWU container at:
    /app/backend/open_webui/utils/lockout_rate_limit.py

Wraps OWU's RateLimiter (rolling-window bucket counter) with a separate
Redis-backed lockout key, giving real two-stage semantics that OWU's
single-instance RateLimiter cannot express:

    1. Trigger    — N attempts within `fail_window` seconds (rolling)
    2. Lockout    — on trigger, set `signin:lockout:<key>` with TTL
                    `lockout_seconds` via Redis SETEX
    3. Block      — while the lockout key exists, is_limited() returns
                    True immediately, WITHOUT incrementing the trigger
                    counter (so attackers cannot extend post-unlock
                    blocking by hammering during lockout)
    4. Auto-unblock — Redis TTL expires → key disappears → unblocked

OWU >= 0.11.4 API: RateLimiter no longer takes a redis_client in
__init__; is_limited() is async and receives the Redis handle per call
(`request.app.state.redis` at the auths.py call site). This class mirrors
that signature so the patched call site needs no changes.

Counting semantics inherit from OWU: every signin attempt is counted —
successes too, not just failures — because the OWU `signin()` function
calls `is_limited()` before password validation. Normal users (1-2 logins
per day) never approach the limit; only retries during failed logins do.

Manual operator unlock from LAN:
    docker exec redis redis-cli DEL signin:lockout:<email>

Redis unavailable: falls through to trigger-only mode (OWU's RateLimiter
inherits an in-memory bucket fallback). Lockout cannot persist without
Redis, but the trigger still works per-process.
"""

from __future__ import annotations

from typing import Any

from open_webui.utils.rate_limit import RateLimiter


class LockoutRateLimiter:
    LOCKOUT_KEY_PREFIX = "signin:lockout:"

    def __init__(
        self,
        fail_limit: int,
        fail_window: int,
        lockout_seconds: int,
    ) -> None:
        self.trigger = RateLimiter(
            limit=fail_limit,
            window=fail_window,
        )
        self.lockout_seconds = lockout_seconds

    def _lockout_key(self, key: str) -> str:
        return f"{self.LOCKOUT_KEY_PREFIX}{key}"

    async def is_limited(self, redis: Any | None, key: str) -> bool:
        lockout_key = self._lockout_key(key)

        if redis is not None:
            try:
                if await redis.exists(lockout_key):
                    return True
            except Exception:
                pass

        if await self.trigger.is_limited(redis, key):
            if redis is not None:
                try:
                    await redis.setex(lockout_key, self.lockout_seconds, "1")
                except Exception:
                    pass
            return True

        return False
