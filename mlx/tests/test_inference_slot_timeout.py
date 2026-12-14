"""K12 — queue timeout / slot release regression tests.

Production value stays 3600 s until a shorter value is approved; these
tests pin the MECHANICS with sub-second timeouts so the window change is
a one-line config edit, never a behavioural unknown.
"""

from __future__ import annotations

import asyncio

import pytest
from mlx_gateway.exceptions import GatewayError
from mlx_gateway.services.inference_slot_service import InferenceSlotService


@pytest.mark.asyncio
async def test_waiter_times_out_with_queue_timeout() -> None:
    svc = InferenceSlotService(max_waiting=8, queue_timeout_s=0.1)
    admission = svc.reserve()
    lease = await svc.acquire(asyncio.Event())
    try:
        with pytest.raises(GatewayError) as excinfo:
            await svc.acquire(asyncio.Event())
        assert excinfo.value.status == 503
        assert excinfo.value.code == "QUEUE_TIMEOUT"
        assert svc.active  # timed-out waiter did NOT steal the slot
    finally:
        await lease.close()
        await admission.close()


@pytest.mark.asyncio
async def test_queue_full_at_bound_without_timeout_wait() -> None:
    svc = InferenceSlotService(max_waiting=2, queue_timeout_s=30)
    admissions = [svc.reserve() for _ in range(3)]  # max_waiting + 1 admitted
    with pytest.raises(GatewayError) as excinfo:
        svc.reserve()
    assert excinfo.value.code == "QUEUE_FULL"
    for a in admissions:
        await a.close()


@pytest.mark.asyncio
async def test_queue_full_when_slot_busy_and_waiting_bound_reached() -> None:
    svc = InferenceSlotService(max_waiting=1, queue_timeout_s=5)
    lease = await svc.acquire(asyncio.Event())
    waiter = asyncio.create_task(svc.acquire(asyncio.Event()))
    await asyncio.sleep(0.05)
    assert svc.waiting == 1
    with pytest.raises(GatewayError) as excinfo:
        await svc.acquire(asyncio.Event())
    assert excinfo.value.code == "QUEUE_FULL"
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    # cancelled waiter must return its queue capacity AND never leak the
    # slot: after the holder releases, a fresh acquire succeeds immediately.
    assert svc.waiting == 0
    await lease.close()
    fresh = await asyncio.wait_for(svc.acquire(asyncio.Event()), timeout=2)
    assert svc.active
    await fresh.close()


@pytest.mark.asyncio
async def test_waiting_lease_released_when_holder_releases() -> None:
    svc = InferenceSlotService(max_waiting=8, queue_timeout_s=5)
    holder = await svc.acquire(asyncio.Event())
    waiter = asyncio.create_task(svc.acquire(asyncio.Event()))
    await asyncio.sleep(0.05)
    await holder.close()
    second = await asyncio.wait_for(waiter, timeout=2)
    assert svc.active
    await second.close()


@pytest.mark.asyncio
async def test_disconnect_while_waiting_is_499_not_timeout() -> None:
    svc = InferenceSlotService(max_waiting=8, queue_timeout_s=5)
    holder = await svc.acquire(asyncio.Event())
    disconnected = asyncio.Event()

    async def _leave() -> None:
        await asyncio.sleep(0.05)
        disconnected.set()

    leaver = asyncio.create_task(_leave())
    with pytest.raises(GatewayError) as excinfo:
        await svc.acquire(disconnected)
    assert excinfo.value.status == 499
    assert excinfo.value.code == "CLIENT_DISCONNECTED"
    await leaver
    await holder.close()


@pytest.mark.asyncio
async def test_active_inference_unaffected_by_waiter_timeout() -> None:
    svc = InferenceSlotService(max_waiting=8, queue_timeout_s=0.1)
    holder = await svc.acquire(asyncio.Event())
    for _ in range(3):
        with pytest.raises(GatewayError):
            await svc.acquire(asyncio.Event())
    assert svc.active
    released = asyncio.Event()

    def _mark() -> None:
        released.set()

    _mark()
    await holder.close()
    assert not svc.active
    assert released.is_set()
