# =============================================================================
# mlx/mlx_gateway/exceptions.py
#
# Domain failures raised by gateway services and mapped to HTTP in app.py.
# =============================================================================

from dataclasses import dataclass


@dataclass
class GatewayError(Exception):
    """Failure with a stable API status and machine-readable code."""

    status: int
    code: str
    message: str
