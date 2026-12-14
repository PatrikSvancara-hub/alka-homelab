from enum import StrEnum


class IntegrationStatus(StrEnum):
    """Lifecycle status of a registered integration.

    - ``HEALTHY``  — probes pass.
    - ``DEGRADED`` — responding but with errors.
    - ``DOWN``     — not reachable at all.
    - ``UNKNOWN``  — not yet probed (initial state).
    """

    HEALTHY = "healthy"

    DEGRADED = "degraded"

    DOWN = "down"

    UNKNOWN = "unknown"
