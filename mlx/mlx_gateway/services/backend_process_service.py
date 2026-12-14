# =============================================================================
# mlx/mlx_gateway/services/backend_process_service.py
#
# Lifecycle supervision for one native mlx-serve child process.
# =============================================================================

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import socket
import subprocess
import time
from collections import deque
from typing import BinaryIO

import httpx

from ..capabilities import CAP_EMBEDDED_PLE
from ..config import Config, build_backend_argv, build_backend_env, requires_embedded_ple
from ..exceptions import GatewayError
from ..interfaces.i_backend_process_service import IBackendProcessService
from ..models import BackendState
from ..utils.engine_attestation import read_engine_manifest, validate_engine_attestation

log = logging.getLogger("mlx.gateway.backend")

_SIGKILL_NUMBER = int(signal.SIGKILL)


def _classify_exit(returncode: int | None) -> tuple[str | None, int | None, str]:
    """Map a Python returncode to (signal_name, exit_code, oom_status).

    Python reports a signal death as a negative returncode (for example -11 is
    SIGSEGV, -9 is SIGKILL); the shell-style 139 is a different representation
    and must never be conflated with -11. A SIGKILL is only ever ``suspected_oom``
    because without correlated memory telemetry its cause is not established.
    """

    if returncode is None:
        return None, None, "unknown"

    if returncode < 0:
        sig = -returncode

        try:
            name = signal.Signals(sig).name
        except ValueError:
            name = f"signal{sig}"

        oom_status = "suspected_oom" if sig == _SIGKILL_NUMBER else "not_oom"
        return name, None, oom_status

    return None, returncode, "not_oom"


class BackendProcessService(IBackendProcessService):
    """
    Own the native backend process and enforce bounded restart behavior.

    Not responsible for model loading, inference requests or HTTP responses.
    """

    def __init__(
        self,
        config: Config,
        client: httpx.AsyncClient,
        *,
        manage_backend: bool = True,
    ) -> None:
        self._config = config
        self._client = client
        self._manage_backend = manage_backend
        self._process: subprocess.Popen[bytes] | None = None
        self._log_file: BinaryIO | None = None
        self._restart_times: deque[float] = deque()
        self._lifecycle_lock = asyncio.Lock()
        self._generation = 0
        self._state = BackendState.STOPPED
        self._last_health_probe: float | None = None
        self._started_at: float | None = None
        self._engine_build_id: str = "unknown"
        self._exit_recorded_key: tuple[int, int] | None = None

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def state(self) -> BackendState:
        return self._state

    async def ensure_ready(self) -> None:
        """Return only after the owned backend is healthy."""

        if not self._manage_backend:
            self._state = BackendState.READY
            return

        async with self._lifecycle_lock:
            if await self._owned_process_is_healthy():
                self._state = BackendState.READY
                return

            if self._process is not None and self._process.poll() is None:
                await self._stop_process()

            self._state = BackendState.STOPPED

            if self._port_in_use():
                raise GatewayError(
                    503,
                    "PORT_CONFLICT",
                    "Backend port belongs to another process",
                )

            self._validate_runtime()
            self._register_restart()
            await self._start_process()

    def _has_exited(self, process: subprocess.Popen[bytes]) -> bool:
        """Detect a dead child and record the unexpected exit exactly once.

        Centralizes death detection so no liveness path (observe_state, probe or
        the ensure_ready health check) can drop a child without an exit record.
        """

        if process.poll() is None:
            return False

        if self._state is not BackendState.STOPPED:
            self._record_backend_exit(process, expected_exit=False)

        return True

    def observe_state(self) -> BackendState:
        """Refresh state from child liveness only; never probe or start."""

        if not self._manage_backend:
            return self._state

        process = self._process

        if process is None:
            return BackendState.STOPPED

        if self._has_exited(process) and self._state is not BackendState.STOPPED:
            self._state = BackendState.UNHEALTHY

        return self._state

    async def probe_owned_ready(self) -> bool:
        """Probe /health only for a live owned process; never start a backend."""

        if not self._manage_backend:
            try:
                response = await self._client.get(
                    "/health",
                    timeout=self._config.backend_health_timeout_s,
                )
            except httpx.HTTPError:
                self._state = BackendState.UNHEALTHY
                return False

            self._state = BackendState.READY if response.is_success else BackendState.UNHEALTHY
            return response.is_success

        process = self._process

        if process is None:
            return False

        if self._has_exited(process):
            if self._state is not BackendState.STOPPED:
                self._state = BackendState.UNHEALTHY
            return False

        try:
            response = await self._client.get(
                "/health",
                timeout=self._config.backend_health_timeout_s,
            )
        except httpx.HTTPError:
            self._state = BackendState.UNHEALTHY
            return False

        if response.is_success:
            self._state = BackendState.READY
            return True

        self._state = BackendState.UNHEALTHY
        return False

    def invalidate(self) -> None:
        """Mark the current process unhealthy after a transport failure."""

        if self._state is BackendState.READY:
            self._state = BackendState.UNHEALTHY

        self._last_health_probe = None

    async def close(self) -> None:
        """Stop the owned child and close its log descriptor."""

        async with self._lifecycle_lock:
            await self._stop_process()
            self._state = BackendState.STOPPED

            if self._log_file is not None:
                self._log_file.close()
                self._log_file = None

    async def _owned_process_is_healthy(self) -> bool:
        process = self._process

        if process is None:
            return False

        if self._has_exited(process):
            return False

        if self._state is BackendState.UNHEALTHY:
            return False

        interval = self._config.backend_health_probe_interval_s
        now = time.monotonic()

        if (
            self._state is BackendState.READY
            and self._last_health_probe is not None
            and now - self._last_health_probe < interval
        ):
            return True

        try:
            response = await self._client.get(
                "/health",
                timeout=self._config.backend_health_timeout_s,
            )
        except httpx.HTTPError:
            self._state = BackendState.UNHEALTHY
            self._last_health_probe = None
            return False

        if response.is_success:
            self._state = BackendState.READY
            self._last_health_probe = time.monotonic()
            return True

        self._state = BackendState.UNHEALTHY
        self._last_health_probe = None
        return False

    def _port_in_use(self) -> bool:
        with socket.socket() as sock:
            sock.settimeout(0.3)
            return sock.connect_ex((self._config.backend_host, self._config.backend_port)) == 0

    def _validate_runtime(self) -> None:
        if not self._config.backend_binary.is_file() or not self._config.model_dir.is_dir():
            raise GatewayError(
                503,
                "BACKEND_NOT_READY",
                "Backend binary or model registry is missing",
            )

        # Defense for a Config injected via ``create_app(config=...)`` that
        # bypassed ``_validate_config``: an embedded-required model must never
        # spawn with ``--embedded-ple-required`` unless the operator declared the
        # engine capability, because the flag is serve-level and an engine that
        # does not know it dies on spawn (taking every model down). The manifest
        # attestation below still verifies the declared capability before spawn.
        if (
            requires_embedded_ple(self._config)
            and CAP_EMBEDDED_PLE not in self._config.engine.required_capabilities
        ):
            raise GatewayError(
                503,
                "ENGINE_CAPABILITY_UNSUPPORTED",
                "An embedded-PLE-required model requires the operator-declared "
                f"{CAP_EMBEDDED_PLE} engine capability",
            )

        validate_engine_attestation(self._config)

    def _register_restart(self) -> None:
        now = time.monotonic()

        while (
            self._restart_times
            and now - self._restart_times[0] > self._config.backend_restart_window_s
        ):
            self._restart_times.popleft()

        if len(self._restart_times) >= self._config.backend_restart_limit:
            raise GatewayError(
                503,
                "BACKEND_CRASH_LOOP",
                "Backend restart limit reached",
            )

        self._restart_times.append(now)

    async def _start_process(self) -> None:
        self._state = BackendState.STARTING
        self._last_health_probe = None
        opened_log_file_here = False

        try:
            self._config.backend_log.parent.mkdir(parents=True, exist_ok=True)

            if self._log_file is None:
                self._log_file = self._config.backend_log.open("ab", buffering=0)
                opened_log_file_here = True

            self._process = subprocess.Popen(
                self._process_arguments(),
                stdin=subprocess.DEVNULL,
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
                close_fds=True,
                env=build_backend_env(self._config),
            )
        except OSError as exc:
            self._state = BackendState.UNHEALTHY

            if opened_log_file_here and self._log_file is not None:
                with contextlib.suppress(OSError):
                    self._log_file.close()

                self._log_file = None

            raise GatewayError(
                503,
                "BACKEND_START_FAILED",
                "Backend process could not be started",
            ) from exc

        self._generation += 1
        self._started_at = time.monotonic()
        self._engine_build_id = self._compute_engine_build_id()

        deadline = time.monotonic() + self._config.backend_start_timeout_s

        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                self._record_backend_exit(self._process, expected_exit=False)
                self._state = BackendState.UNHEALTHY
                raise GatewayError(
                    503,
                    "BACKEND_EXITED",
                    "Backend exited during startup",
                )

            try:
                response = await self._client.get(
                    "/health",
                    timeout=self._config.backend_health_timeout_s,
                )
            except httpx.HTTPError:
                response = None

            if response is not None and response.is_success:
                self._state = BackendState.READY
                self._last_health_probe = time.monotonic()
                log.info(
                    "backend_ready generation=%d pid=%d",
                    self._generation,
                    self._process.pid,
                )
                return

            await asyncio.sleep(0.5)

        await self._stop_process()
        self._state = BackendState.UNHEALTHY
        raise GatewayError(
            503,
            "BACKEND_START_TIMEOUT",
            "Backend health check timed out",
        )

    async def _stop_process(self) -> None:
        process = self._process

        if process is None:
            return

        cleanup = asyncio.ensure_future(self._terminate_and_reap(process))

        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise

    async def _terminate_and_reap(self, process: subprocess.Popen[bytes]) -> None:
        initiated = process.poll() is None

        if initiated:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()

            if not await self._reap_within(process, self._config.backend_stop_timeout_s):
                with contextlib.suppress(ProcessLookupError):
                    process.kill()

                if not await self._reap_within(
                    process,
                    self._config.backend_kill_timeout_s,
                ):
                    self._state = BackendState.UNHEALTHY
                    raise GatewayError(
                        503,
                        "BACKEND_REAP_FAILED",
                        "Backend child could not be reaped after SIGKILL",
                    )

        self._record_backend_exit(process, expected_exit=initiated)
        self._process = None

    async def _reap_within(self, process: subprocess.Popen[bytes], timeout_s: float) -> bool:
        try:
            await asyncio.wait_for(asyncio.to_thread(process.wait), timeout_s)
        except TimeoutError:
            return False

        return True

    def _compute_engine_build_id(self) -> str:
        manifest = read_engine_manifest(self._config.engine.manifest)

        if manifest is not None:
            entry = manifest.get("binary")

            if isinstance(entry, dict):
                digest = entry.get("sha256")

                if isinstance(digest, str) and digest:
                    return digest[:12]

        return "unknown"

    def _record_backend_exit(
        self,
        process: subprocess.Popen[bytes],
        *,
        expected_exit: bool,
    ) -> None:
        """Emit one structured exit record per process death (idempotent)."""

        pid = process.pid
        returncode = process.returncode
        key = (pid, self._generation)

        if self._exit_recorded_key == key:
            return

        self._exit_recorded_key = key

        signal_name, exit_code, oom_status = _classify_exit(returncode)
        uptime_s = time.monotonic() - self._started_at if self._started_at is not None else None

        message = (
            "backend_exit "
            f"pid={pid} generation={self._generation} "
            f"engine_build_id={self._engine_build_id} "
            f"expected_exit={'true' if expected_exit else 'false'} "
            f"returncode={'none' if returncode is None else returncode} "
            f"signal_name={'none' if signal_name is None else signal_name} "
            f"exit_code={'none' if exit_code is None else exit_code} "
            f"uptime_s={'none' if uptime_s is None else f'{uptime_s:.3f}'} "
            f"oom_status={oom_status} "
            "last_mlx_active_bytes=none last_mlx_peak_bytes=none "
            "last_memory_pressure_state=none loaded_model=none"
        )

        if expected_exit:
            log.info(message)
        else:
            log.error(message)

    def _process_arguments(self) -> list[str]:
        return build_backend_argv(self._config)
