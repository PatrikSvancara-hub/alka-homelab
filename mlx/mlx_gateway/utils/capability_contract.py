# =============================================================================
# mlx/mlx_gateway/utils/capability_contract.py
#
# Capability contract between the gateway and the engine. The engine's supported
# capabilities come from its VALIDATED attestation manifest (there is no live
# /capabilities endpoint on the current mlx-serve), so a legacy engine attests an
# empty set. A model may only be loaded when every capability its load policy
# demands is attested by a manifest whose binary and libraries still verify; the
# gate re-validates rather than trusting a raw manifest file, so a model is never
# partially enabled and a corrupt attestation is reported as ENGINE_ATTESTATION_*
# rather than mislabelled ENGINE_CAPABILITY_UNSUPPORTED.
# =============================================================================

from __future__ import annotations

from ..capabilities import (
    CAP_EMBEDDED_PLE,
    CAP_EXPLICIT_MTP,
    CAP_LOAD_PLAN_V1,
)
from ..config import Config, Model
from ..exceptions import GatewayError
from .engine_attestation import validate_engine_attestation

__all__ = [
    "CAP_EMBEDDED_PLE",
    "CAP_EXPLICIT_MTP",
    "CAP_LOAD_PLAN_V1",
    "required_capabilities_for_model",
    "assert_model_capabilities_supported",
]


def required_capabilities_for_model(model: Model) -> frozenset[str]:
    """Capabilities a model's load policy demands of the engine."""

    policy = model.load_policy
    required: set[str] = set()

    if policy.embedded_ple == "required":
        required.add(CAP_EMBEDDED_PLE)

    if policy.mtp == "required":
        required.add(CAP_EXPLICIT_MTP)

    if policy.manifest_schema_min >= 2:
        required.add(CAP_LOAD_PLAN_V1)

    return frozenset(required)


def assert_model_capabilities_supported(config: Config, model: Model) -> None:
    """Fail closed before load unless the validated engine attests every capability.

    Models that require nothing (the entire current fleet) return immediately; the
    engine attestation in ``ensure_ready`` still runs for them. A model that does
    require a capability forces a fresh, full attestation (binary + every library
    re-hashed) before the capability subset is judged, so a swapped or edited
    manifest cannot enable a gated model without the engine being re-verified.
    """

    required = required_capabilities_for_model(model)

    if not required:
        return

    attestation = validate_engine_attestation(config, required_capabilities=required)

    if model.load_policy.manifest_schema_min >= 2:
        supported = attestation.supported_model_manifest_schema_versions

        if supported and model.load_policy.manifest_schema_min not in supported:
            raise GatewayError(
                503,
                "ENGINE_CAPABILITY_UNSUPPORTED",
                f"Engine attests no model manifest schema {model.load_policy.manifest_schema_min}",
            )
