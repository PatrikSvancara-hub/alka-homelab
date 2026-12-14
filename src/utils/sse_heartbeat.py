from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator


async def heartbeat_wrap[T](
    source: AsyncGenerator[T] | AsyncIterator[T],
    *,
    interval_seconds: float,
) -> AsyncGenerator[T | None]:
    """Yield ``source``'s items, interleaving ``None`` when it stays silent.

    Races the next item from ``source`` against a timer. When the timer
    wins, yields ``None`` (the heartbeat sentinel) and keeps waiting on the
    same pending item — no item is ever skipped or duplicated. When
    ``source`` produces an item first, yields it immediately and starts
    timing the next one.

    ``interval_seconds <= 0`` disables the wrapper entirely (plain
    passthrough, no ``asyncio.wait`` overhead) — the safe default for
    callers that want a hard off-switch.

    Callers must treat ``None`` as "no real item" — safe here because none
    of this platform's streaming sources (``chat_stream``,
    ``chat_stream_full``, ``_filter_think``) ever yield ``None`` or an
    empty string themselves.
    """
    if interval_seconds <= 0:
        async for item in source:
            yield item
        return

    iterator = source.__aiter__()
    pending: asyncio.Task[T] = asyncio.ensure_future(iterator.__anext__())

    try:
        while True:
            done, _pending = await asyncio.wait({pending}, timeout=interval_seconds)

            if not done:
                yield None
                continue

            try:
                item = pending.result()
            except StopAsyncIteration:
                return

            yield item
            pending = asyncio.ensure_future(iterator.__anext__())
    finally:
        if not pending.done():
            pending.cancel()
