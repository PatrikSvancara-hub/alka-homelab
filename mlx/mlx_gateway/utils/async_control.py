# =============================================================================
# mlx/mlx_gateway/utils/async_control.py
#
# Stateless cancellation and deadline control for one asynchronous operation.
# =============================================================================

import asyncio
from collections.abc import Awaitable

from ..exceptions import GatewayError


async def wait_for_operation[T](
    operation: Awaitable[T],
    disconnected: asyncio.Event,
    *,
    timeout_s: float,
) -> T:
    """Race work against client disconnect and a fixed deadline."""

    operation_task = asyncio.ensure_future(operation)
    disconnect_task = asyncio.create_task(disconnected.wait())

    try:
        done, _ = await asyncio.wait(
            {operation_task, disconnect_task},
            timeout=timeout_s,
            return_when=asyncio.FIRST_COMPLETED,
        )

        if operation_task in done:
            return operation_task.result()

        if disconnect_task in done:
            raise GatewayError(
                499,
                "CLIENT_DISCONNECTED",
                "Client disconnected",
            )

        raise GatewayError(
            504,
            "BACKEND_TIMEOUT",
            "Backend did not respond in time",
        )
    finally:
        for task in (operation_task, disconnect_task):
            if not task.done():
                task.cancel()

        await asyncio.gather(
            operation_task,
            disconnect_task,
            return_exceptions=True,
        )
