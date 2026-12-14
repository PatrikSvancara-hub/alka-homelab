"""Coverage for ``src.utils.sse_heartbeat.heartbeat_wrap``.

Root cause recap (bugs/plan_sse_heartbeat_cf_timeout.md): the Cloudflare
tunnel cancels a stream that stays silent for ~100s even after its first
byte — a large-context gateway prefill can go quiet that long on its own.
``heartbeat_wrap`` races the next item from a source generator against a
timer and yields ``None`` (the heartbeat sentinel) whenever the timer wins,
without ever skipping or duplicating a real item.
"""

from __future__ import annotations

import asyncio

import pytest

from src.utils.sse_heartbeat import heartbeat_wrap


async def _instant_source(items: list[str]):
    """Yields items with no delay — models a fast, already-buffered stream."""
    for item in items:
        yield item


async def _delayed_source(items: list[tuple[float, str]]):
    """Yields ``(delay, item)`` pairs, sleeping ``delay`` seconds before each."""
    for delay, item in items:
        await asyncio.sleep(delay)
        yield item


async def _raising_source(exc: Exception):
    if False:
        yield None
    raise exc


@pytest.mark.asyncio
async def test_fast_source_yields_no_heartbeats() -> None:
    """Source items arrive well within the interval — no ``None`` interleaved."""
    out = [
        item
        async for item in heartbeat_wrap(_instant_source(["a", "b", "c"]), interval_seconds=5.0)
    ]
    assert out == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_slow_source_interleaves_heartbeats() -> None:
    """A source that stays silent past the interval yields ``None`` first."""
    out = [
        item
        async for item in heartbeat_wrap(
            _delayed_source([(0.25, "slow-item")]), interval_seconds=0.05
        )
    ]
    assert out[-1] == "slow-item"
    assert out.count(None) >= 2
    assert all(item in (None, "slow-item") for item in out)


@pytest.mark.asyncio
async def test_multiple_items_each_timed_independently() -> None:
    """Heartbeats only appear before the SPECIFIC item that is slow."""
    out = [
        item
        async for item in heartbeat_wrap(
            _delayed_source([(0.0, "fast"), (0.2, "slow")]),
            interval_seconds=0.05,
        )
    ]
    fast_index = out.index("fast")
    slow_index = out.index("slow")
    assert fast_index < slow_index
    assert None not in out[:fast_index]
    assert None in out[fast_index + 1 : slow_index]


@pytest.mark.asyncio
async def test_empty_source_yields_nothing() -> None:
    out = [item async for item in heartbeat_wrap(_instant_source([]), interval_seconds=5.0)]
    assert out == []


@pytest.mark.asyncio
async def test_source_exception_propagates() -> None:
    """A real error from the source must surface to the caller, not be swallowed."""
    with pytest.raises(RuntimeError, match="boom"):
        async for _ in heartbeat_wrap(_raising_source(RuntimeError("boom")), interval_seconds=5.0):
            pass


@pytest.mark.asyncio
async def test_interval_zero_disables_wrapper() -> None:
    """``interval_seconds <= 0`` is plain passthrough — never yields ``None``."""
    out = [
        item
        async for item in heartbeat_wrap(
            _delayed_source([(0.05, "slow-item")]), interval_seconds=0.0
        )
    ]
    assert out == ["slow-item"]


@pytest.mark.asyncio
async def test_negative_interval_disables_wrapper() -> None:
    out = [item async for item in heartbeat_wrap(_instant_source(["a"]), interval_seconds=-1.0)]
    assert out == ["a"]


@pytest.mark.asyncio
async def test_early_close_cancels_pending_task_cleanly() -> None:
    """Closing the wrapper mid-stream must not leak the pending ``anext`` task."""
    gen = heartbeat_wrap(_delayed_source([(10.0, "never-arrives")]), interval_seconds=0.05)
    first = await gen.__anext__()
    assert first is None

    await gen.aclose()

    await asyncio.sleep(0)
