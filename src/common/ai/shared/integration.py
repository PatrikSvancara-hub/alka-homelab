from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from src.common.enums.ai.integration_status import IntegrationStatus


@dataclass
class Integration:
    """Descriptor for a single registered client integration.

    Fields:

    - ``name`` — unique key, e.g. ``"openwebui"``.
    - ``display_name`` — human-readable label shown in status pages.
    - ``protocol`` — wire shape: ``"openai_chat"`` or ``"openai_responses"``.
    - ``base_path`` — FastAPI route prefix the integration is mounted under.
    - ``required_endpoints`` — paths that must return 2xx for the probe to
      consider the integration healthy.
    - ``probe_fn`` — optional async callable that returns the latest health
      bool; called by the lifecycle scheduler.
    """

    name: str

    display_name: str

    protocol: str

    base_path: str

    required_endpoints: list[str]

    status: IntegrationStatus = field(default=IntegrationStatus.UNKNOWN)

    last_probe: float = field(default=0.0)

    error_count: int = field(default=0)

    probe_fn: Callable[[], Awaitable[bool]] | None = field(default=None)
