# =============================================================================
# mlx/mlx_gateway/controllers/__init__.py
#
# Endpoint controllers for the native MLX gateway. Each module exposes a thin
# ``APIRouter`` that delegates to ``IGatewayService``; registration lives in
# the local ``routers`` table, not here. No eager imports by design.
# =============================================================================
