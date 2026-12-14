# =============================================================================
# mlx/mlx_gateway/capabilities.py
#
# Engine capability names, dependency-free so both the config layer and the
# attestation/capability contract can import them without a cycle. A capability
# is attested by the engine's validated manifest and demanded by a model's load
# policy; the names are the single source of truth shared by argv generation,
# config cross-validation, and the runtime capability gate.
# =============================================================================

from __future__ import annotations

CAP_EMBEDDED_PLE = "embedded_safetensors_ple"
CAP_EXPLICIT_MTP = "explicit_mtp_policy"
CAP_LOAD_PLAN_V1 = "model_load_plan_v1"
