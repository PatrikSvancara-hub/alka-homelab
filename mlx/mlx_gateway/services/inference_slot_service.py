# =============================================================================
# mlx/mlx_gateway/services/inference_slot_service.py
#
# Bounded FIFO admission and deterministic ownership of one inference slot.
# =============================================================================

from __future__ import annotations

import asyncio
from collections.abc import Callable

from ..exceptions import GatewayError
from ..interfaces.i_inference_slot_service import (
    IInferenceAdmission,
    IInferenceLease,
    IInferenceSlotService,
)


class InferenceLease(IInferenceLease):
    """Idempotent ownership token for the single inference lock."""

    def __init__(
        self,
        lock: asyncio.Lock,
        on_release: Callable[[], None] | None = None,
    ) -> None:
        self._lock = lock
        self._on_release = on_release
        self._closed = False

    async def close(self) -> None:
        if self._closed:
            return

        self._closed = True

        if self._lock.locked():
            self._lock.release()

        if self._on_release is not None:
            self._on_release()


class InferenceAdmission(IInferenceAdmission):
    """
    One reserved body-reading and queueing capacity.

    The capacity transfers to the lease on a successful acquire. Every other
    outcome must close the admission to return the capacity.
    """

    def __init__(
        self,
        service: InferenceSlotService,
        on_release: Callable[[], None],
    ) -> None:
        self._service = service
        self._on_release = on_release
        self._consumed = False

    async def acquire(self, disconnected: asyncio.Event) -> IInferenceLease:
        try:
            lease = await self._service.acquire_with_release(
                disconnected,
                self._on_release,
            )
        except BaseException:
            self._consumed = True
            self._on_release()
            raise

        self._consumed = True
        return lease

    async def close(self) -> None:
        if self._consumed:
            return

        self._consumed = True
        self._on_release()


class InferenceSlotService(IInferenceSlotService):
    """
    Serialize inference and reject excess waiting work.

    The asyncio lock is FIFO. Disconnect and timeout races always cancel and
    await their internal tasks before the method returns.
    """

    def __init__(self, *, max_waiting: int, queue_timeout_s: float) -> None:
        self._max_waiting = max_waiting
        self._queue_timeout_s = queue_timeout_s
        self._lock = asyncio.Lock()
        self._waiting = 0
        self._admitted = 0

    @property
    def waiting(self) -> int:
        return self._waiting

    @property
    def active(self) -> bool:
        return self._lock.locked()

    def reserve(self) -> IInferenceAdmission:
        """Bound body readers, waiters and active work to max_waiting + 1."""

        if self._admitted >= self._max_waiting + 1:
            raise GatewayError(503, "QUEUE_FULL", "All model request slots are busy")

        self._admitted += 1

        def release() -> None:
            self._admitted -= 1

        return InferenceAdmission(self, release)

    async def acquire(self, disconnected: asyncio.Event) -> IInferenceLease:
        """Acquire the only slot or fail when the client leaves or times out."""

        return await self.acquire_with_release(disconnected, None)

    async def acquire_with_release(
        self,
        disconnected: asyncio.Event,
        on_release: Callable[[], None] | None,
    ) -> IInferenceLease:
        if self._lock.locked() and self._waiting >= self._max_waiting:
            raise GatewayError(503, "QUEUE_FULL", "All model request slots are busy")

        self._waiting += 1
        acquire_task = asyncio.create_task(self._lock.acquire())
        disconnect_task = asyncio.create_task(disconnected.wait())
        lease_transferred = False

        try:
            done, _ = await asyncio.wait(
                {acquire_task, disconnect_task},
                timeout=self._queue_timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if acquire_task in done and acquire_task.result():
                if disconnected.is_set():
                    self._lock.release()
                    raise GatewayError(
                        499,
                        "CLIENT_DISCONNECTED",
                        "Client disconnected while waiting",
                    )

                lease_transferred = True
                return InferenceLease(self._lock, on_release)

            if disconnect_task in done:
                raise GatewayError(
                    499,
                    "CLIENT_DISCONNECTED",
                    "Client disconnected while waiting",
                )

            raise GatewayError(
                503,
                "QUEUE_TIMEOUT",
                "Waiting for the model timed out",
            )
        finally:
            self._waiting -= 1

            for task in (acquire_task, disconnect_task):
                if not task.done():
                    task.cancel()

            await asyncio.gather(
                acquire_task,
                disconnect_task,
                return_exceptions=True,
            )

            if (
                not lease_transferred
                and acquire_task.done()
                and not acquire_task.cancelled()
                and acquire_task.exception() is None
                and acquire_task.result()
                and self._lock.locked()
            ):
                self._lock.release()
