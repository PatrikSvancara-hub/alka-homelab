# =============================================================================
# mlx/mlx_gateway/services/model_residency_service.py
#
# Confirmed one-model residency and safe recovery after backend failures.
# =============================================================================

from __future__ import annotations

import asyncio
import logging
import time

import httpx

from ..config import Config, Model
from ..exceptions import GatewayError
from ..interfaces.i_backend_process_service import IBackendProcessService
from ..interfaces.i_model_residency_service import IModelResidencyService
from ..models import ResidencyState
from ..utils.capability_contract import assert_model_capabilities_supported
from ..utils.model_installation import validate_model_installation

log = logging.getLogger("mlx.gateway.residency")


class ModelResidencyService(IModelResidencyService):
    """Load one registered model and retain only backend-confirmed state."""

    def __init__(
        self,
        config: Config,
        client: httpx.AsyncClient,
        backend: IBackendProcessService,
    ) -> None:
        self._config = config
        self._client = client
        self._backend = backend
        self._state = ResidencyState.UNLOADED
        self._loaded_alias: str | None = None
        self._backend_generation = backend.generation
        self._validated_aliases: set[str] = set()
        self._validated_capability_aliases: set[str] = set()

    @property
    def loaded_alias(self) -> str | None:
        if self._state is not ResidencyState.LOADED:
            return None

        return self._loaded_alias

    async def ensure_model(self, alias: str) -> Model:
        """Return after the requested model is confirmed as loaded."""

        model = self._config.models[alias]
        self._validate_capabilities(model)
        self._validate_installation(model)
        await self._backend.ensure_ready()
        self._synchronize_generation()

        if self._state is ResidencyState.LOADED and self._loaded_alias == alias:
            return model

        started = time.monotonic()

        if self._state is ResidencyState.LOADED and self._loaded_alias is not None:
            await self._control(
                "/v1/unload-model",
                self._config.models[self._loaded_alias],
            )
            self._state = ResidencyState.UNLOADED
            self._loaded_alias = None

        if self._state is ResidencyState.UNKNOWN:
            self._backend.invalidate()
            await self._backend.ensure_ready()
            self._synchronize_generation()

        await self._control("/v1/load-model", model)
        self._state = ResidencyState.LOADED
        self._loaded_alias = alias
        log.info(
            "model_ready alias=%s load_s=%.2f",
            alias,
            time.monotonic() - started,
        )

        return model

    async def unload_current(self) -> None:
        """Unload the confirmed resident model only after backend confirmation."""

        if self._state is ResidencyState.UNLOADED:
            return

        if self._state is ResidencyState.UNKNOWN or self._loaded_alias is None:
            return

        model = self._config.models[self._loaded_alias]

        try:
            await self._control("/v1/unload-model", model)
        except asyncio.CancelledError:
            self.invalidate()
            raise

        self._state = ResidencyState.UNLOADED
        self._loaded_alias = None

    def invalidate(self) -> None:
        """Discard unconfirmed residency and recycle the backend next time."""

        self._state = ResidencyState.UNKNOWN
        self._loaded_alias = None
        self._backend.invalidate()

    def _validate_installation(self, model: Model) -> None:
        if model.alias in self._validated_aliases:
            return

        validate_model_installation(model)
        self._validated_aliases.add(model.alias)

    def _validate_capabilities(self, model: Model) -> None:
        if model.alias in self._validated_capability_aliases:
            return

        assert_model_capabilities_supported(self._config, model)
        self._validated_capability_aliases.add(model.alias)

    def _synchronize_generation(self) -> None:
        if self._backend_generation == self._backend.generation:
            return

        self._backend_generation = self._backend.generation
        self._state = ResidencyState.UNLOADED
        self._loaded_alias = None

    async def _control(self, path: str, model: Model) -> None:
        try:
            response = await self._client.post(
                path,
                json={"model": model.backend_id},
                timeout=self._config.load_timeout_s,
            )
        except httpx.HTTPError as exc:
            self.invalidate()
            raise GatewayError(
                503,
                "BACKEND_UNAVAILABLE",
                "Model control request failed",
            ) from exc

        if not response.is_success:
            self.invalidate()
            log.error(
                "backend_control_failed path=%s alias=%s status=%d",
                path,
                model.alias,
                response.status_code,
            )
            raise GatewayError(
                503,
                "MODEL_SWITCH_FAILED",
                f"Backend rejected model switch ({response.status_code})",
            )

        try:
            state = response.json()["model"]
        except (ValueError, KeyError, TypeError) as exc:
            self.invalidate()
            raise GatewayError(
                503,
                "MODEL_SWITCH_FAILED",
                "Backend returned invalid model status",
            ) from exc

        expected_loaded = path == "/v1/load-model"

        if (
            not isinstance(state, dict)
            or state.get("id") != model.backend_id
            or state.get("loaded") is not expected_loaded
        ):
            self.invalidate()
            raise GatewayError(
                503,
                "MODEL_SWITCH_FAILED",
                "Backend did not confirm model state",
            )
