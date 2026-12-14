# =============================================================================
# mlx/mlx_gateway/config.py
#
# Strict, secret-free configuration for the native macOS MLX gateway.
# Schema v2/v3: every runtime constraint is a typed, validated field. The raw
# backend argv is generated from those fields and never accepted as opaque
# strings. v3 adds engine attestation, memory policy and per-model load
# policy; v2 still loads through a synthesized legacy profile so rollback to
# schema v2 stays trivial.
# =============================================================================

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path

from .capabilities import CAP_EMBEDDED_PLE

_MODEL_ALIAS_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

_TOP_LEVEL_KEYS = {
    "schema_version",
    "host",
    "port",
    "backend_host",
    "backend_port",
    "backend_binary",
    "model_dir",
    "backend_log",
    "max_waiting",
    "queue_timeout_s",
    "load_timeout_s",
    "request_timeout_s",
    "max_body_bytes",
    "max_response_bytes",
    "body_timeout_s",
    "idle_evict_s",
    "gpu_wired_limit_mb",
    "backend_start_timeout_s",
    "backend_stop_timeout_s",
    "backend_kill_timeout_s",
    "backend_health_timeout_s",
    "backend_health_probe_interval_s",
    "backend_restart_limit",
    "backend_restart_window_s",
    "graceful_shutdown_s",
    "maintenance_stop_budget_s",
    "backend_runtime",
    "models",
    "api_keys",
}

_MODEL_KEYS = {"backend_id", "path", "hf_id", "revision", "context"}
_MODEL_OPTIONAL_KEYS = {"load_policy"}
_MAX_CONTEXT_TOKENS = 1_048_576

# v3 additionally requires engine attestation and memory policy at top level.
_TOP_LEVEL_KEYS_V3 = _TOP_LEVEL_KEYS | {"engine", "memory_policy"}

# ``idle_evict_s`` and ``api_keys`` are the only optional top-level keys:
# ``idle_evict_s`` absent or null disables gateway-owned idle eviction entirely
# (the resident model stays alive until an explicit switch or shutdown) and
# ``api_keys`` absent selects the disabled default (the gateway keeps today's
# no-auth behavior; Caddy remains the only gate). Every other top-level key
# stays mandatory.
_OPTIONAL_TOP_LEVEL_KEYS = frozenset({"idle_evict_s", "api_keys"})

_API_KEYS_KEYS = {"enabled", "store"}

_ENGINE_KEYS = {
    "kind",
    "contract",
    "binary",
    "manifest",
    "required_capabilities",
    "env_passthrough",
}
_MEMORY_POLICY_KEYS = {
    "wired_limit_mib",
    "wired_safety_margin_mib",
    "engine_budget_mib",
    "require_engine_load_plan",
}
_LOAD_POLICY_KEYS = {
    "embedded_ple",
    "resident_fallback",
    "mtp",
    "external_drafter",
    "vision",
    "manifest_schema_min",
}
_LOAD_POLICY_ENUMS = {
    "embedded_ple": {"required", "allowed", "forbidden"},
    "resident_fallback": {"allowed", "forbidden"},
    "mtp": {"required", "auto", "forbidden"},
    "external_drafter": {"allowed", "forbidden"},
    "vision": {"auto", "enabled", "disabled"},
}

# Explicit child-environment whitelist. Only these variables are ever forwarded
# to the engine child; the gateway's own environment is never inherited. No
# DYLD_* loader variable is ever forwarded: DYLD_INSERT_LIBRARIES is a direct
# library-injection vector and DYLD_LIBRARY_PATH / DYLD_FRAMEWORK_PATH would let
# the gateway environment redirect the attested binary's library lookup. The
# engine locates its bundled libraries via @loader_path, so it needs none of them.
_CHILD_ENV_WHITELIST = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
)

# Any of these prefixes in an operator-declared env_passthrough name is refused
# at load time and defensively dropped in build_backend_env.
_FORBIDDEN_CHILD_ENV_PREFIXES = ("DYLD_",)


@dataclass(frozen=True)
class ApiKeysConfig:
    """Per-user API key gate. Disabled by default so direct ``Config(...)``
    constructions and configs without an ``api_keys`` block keep the pre-key
    behavior; the store path points at the hash-only keys.json document."""

    enabled: bool = False
    store: Path = Path("mlx/keys.json")


@dataclass(frozen=True)
class Model:
    alias: str
    backend_id: str
    path: Path
    hf_id: str
    revision: str
    context: int
    load_policy: ModelLoadPolicy = field(default_factory=lambda: ModelLoadPolicy())


@dataclass(frozen=True)
class BackendRuntimeConfig:
    context_size: int = 262144
    max_concurrent: int = 1
    max_resident_models: int = 1
    max_resident_mem_gb: int = 115
    kv_quant: str = "off"
    disable_decode_attn_quant: bool = True
    stall_timeout_s: float = 1800
    prefill_chunk_tokens: int = 4096
    prefix_cache_mem_gb: int = 4
    prefix_cache_disk_gb: int = 1400
    log_level: str = "info"
    disable_backend_log_file: bool = True
    metrics: bool = True


@dataclass(frozen=True)
class EngineConfig:
    kind: str = "ddalcu-mlx-serve"
    contract: str = "legacy"
    binary: Path = Path(".")
    manifest: Path = Path(".")
    required_capabilities: frozenset[str] = frozenset()
    env_passthrough: frozenset[str] = frozenset()

    @staticmethod
    def legacy(backend_binary: Path) -> EngineConfig:
        return EngineConfig(
            kind="ddalcu-mlx-serve",
            contract="legacy",
            binary=backend_binary,
            manifest=backend_binary.parent / ".mlx-gateway-engine.json",
            required_capabilities=frozenset(),
            env_passthrough=frozenset(),
        )


@dataclass(frozen=True)
class MemoryPolicy:
    wired_limit_mib: int = 118_784
    wired_safety_margin_mib: int = 1_024
    engine_budget_mib: int = 115 * 1024
    require_engine_load_plan: bool = False

    @staticmethod
    def legacy(gpu_wired_limit_mb: int, max_resident_mem_gb: int) -> MemoryPolicy:
        engine_budget_mib = max_resident_mem_gb * 1024
        return MemoryPolicy(
            wired_limit_mib=gpu_wired_limit_mb,
            wired_safety_margin_mib=max(gpu_wired_limit_mb - engine_budget_mib, 0),
            engine_budget_mib=engine_budget_mib,
            require_engine_load_plan=False,
        )


@dataclass(frozen=True)
class ModelLoadPolicy:
    embedded_ple: str = "forbidden"
    resident_fallback: str = "allowed"
    mtp: str = "auto"
    external_drafter: str = "allowed"
    vision: str = "auto"
    manifest_schema_min: int = 1


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    backend_host: str
    backend_port: int
    backend_binary: Path
    model_dir: Path
    backend_log: Path
    max_waiting: int
    queue_timeout_s: float
    load_timeout_s: float
    request_timeout_s: float
    max_body_bytes: int
    models: dict[str, Model]
    gpu_wired_limit_mb: int = 118_784
    body_timeout_s: float = 120
    idle_evict_s: float | None = None
    backend_start_timeout_s: float = 60
    backend_stop_timeout_s: float = 15
    backend_kill_timeout_s: float = 5
    backend_health_timeout_s: float = 2
    backend_health_probe_interval_s: float = 30
    backend_restart_limit: int = 3
    backend_restart_window_s: float = 600
    graceful_shutdown_s: float = 90
    maintenance_stop_budget_s: float = 120
    max_response_bytes: int = 67_108_864
    backend_runtime: BackendRuntimeConfig = field(default_factory=BackendRuntimeConfig)
    engine: EngineConfig = field(default_factory=EngineConfig)
    memory_policy: MemoryPolicy = field(default_factory=MemoryPolicy)
    api_keys: ApiKeysConfig = field(default_factory=ApiKeysConfig)

    @property
    def backend_url(self) -> str:
        return f"http://{self.backend_host}:{self.backend_port}"


def requires_embedded_ple(config: Config) -> bool:
    """True when any registered model's load policy demands the embedded PLE path.

    ``--embedded-ple-required`` is a serve-level engine flag, so it is decided at
    spawn from the registered model set, not per request. It is a no-op for
    checkpoints without split n-gram parts, so a single required model only
    changes behavior for split-part checkpoints. This predicate is the single
    source of truth for argv generation, config cross-validation, and the runtime
    defense against an injected ``Config`` that bypassed ``_validate_config``.
    """

    return any(model.load_policy.embedded_ple == "required" for model in config.models.values())


_RUNTIME_KEYS = {f.name for f in fields(BackendRuntimeConfig)}


def load_config(path: str | Path | None = None) -> Config:
    """Load and validate the complete gateway configuration."""

    source = Path(path or os.environ.get("MLX_GATEWAY_CONFIG", "mlx/mlx.json"))
    data = json.loads(source.read_text())

    if not isinstance(data, dict):
        raise ValueError("Gateway config must be a JSON object")

    schema_version = data.get("schema_version")
    if schema_version not in (2, 3):
        raise ValueError("Unsupported gateway schema version")
    is_v3 = schema_version == 3

    _require_keys(
        data,
        _TOP_LEVEL_KEYS_V3 if is_v3 else _TOP_LEVEL_KEYS,
        "top-level",
        optional=_OPTIONAL_TOP_LEVEL_KEYS,
    )

    runtime = _read_runtime(data["backend_runtime"])
    models = _read_models(data["models"], is_v3=is_v3)
    _validate_models(models)

    backend_binary = Path(_as_str(data["backend_binary"], "backend_binary")).expanduser()

    if not backend_binary.is_absolute():
        raise ValueError("backend_binary must be an absolute path")

    if backend_binary.is_symlink():
        raise ValueError("backend_binary must not be a symlink")

    if is_v3:
        engine = _read_engine(data["engine"], backend_binary)
        memory_policy = _read_memory_policy(data["memory_policy"])
    else:
        engine = EngineConfig.legacy(backend_binary)
        memory_policy = MemoryPolicy.legacy(
            _as_int(data["gpu_wired_limit_mb"], "gpu_wired_limit_mb"),
            runtime.max_resident_mem_gb,
        )

    config = Config(
        host=_as_str(data["host"], "host"),
        port=_as_int(data["port"], "port"),
        backend_host=_as_str(data["backend_host"], "backend_host"),
        backend_port=_as_int(data["backend_port"], "backend_port"),
        backend_binary=backend_binary,
        model_dir=Path(_as_str(data["model_dir"], "model_dir")).expanduser(),
        backend_log=Path(_as_str(data["backend_log"], "backend_log")).expanduser(),
        max_waiting=_as_int(data["max_waiting"], "max_waiting"),
        queue_timeout_s=_as_float(data["queue_timeout_s"], "queue_timeout_s"),
        load_timeout_s=_as_float(data["load_timeout_s"], "load_timeout_s"),
        request_timeout_s=_as_float(data["request_timeout_s"], "request_timeout_s"),
        max_body_bytes=_as_int(data["max_body_bytes"], "max_body_bytes"),
        max_response_bytes=_as_int(data["max_response_bytes"], "max_response_bytes"),
        body_timeout_s=_as_float(data["body_timeout_s"], "body_timeout_s"),
        idle_evict_s=_as_float_or_none(data.get("idle_evict_s"), "idle_evict_s"),
        gpu_wired_limit_mb=_as_int(data["gpu_wired_limit_mb"], "gpu_wired_limit_mb"),
        backend_start_timeout_s=_as_float(
            data["backend_start_timeout_s"], "backend_start_timeout_s"
        ),
        backend_stop_timeout_s=_as_float(data["backend_stop_timeout_s"], "backend_stop_timeout_s"),
        backend_kill_timeout_s=_as_float(data["backend_kill_timeout_s"], "backend_kill_timeout_s"),
        backend_health_timeout_s=_as_float(
            data["backend_health_timeout_s"], "backend_health_timeout_s"
        ),
        backend_health_probe_interval_s=_as_float(
            data["backend_health_probe_interval_s"], "backend_health_probe_interval_s"
        ),
        backend_restart_limit=_as_int(data["backend_restart_limit"], "backend_restart_limit"),
        backend_restart_window_s=_as_float(
            data["backend_restart_window_s"], "backend_restart_window_s"
        ),
        graceful_shutdown_s=_as_float(data["graceful_shutdown_s"], "graceful_shutdown_s"),
        maintenance_stop_budget_s=_as_float(
            data["maintenance_stop_budget_s"], "maintenance_stop_budget_s"
        ),
        models=models,
        backend_runtime=runtime,
        engine=engine,
        memory_policy=memory_policy,
        api_keys=_read_api_keys(data.get("api_keys")),
    )
    _validate_config(config)

    return config


def build_backend_argv(config: Config) -> list[str]:
    """Generate the exact mlx-serve argv from validated typed settings."""

    runtime = config.backend_runtime
    argv = [
        str(config.backend_binary),
        "--serve",
        "--host",
        config.backend_host,
        "--port",
        str(config.backend_port),
        "--model-dir",
        str(config.model_dir),
        "--ctx-size",
        str(runtime.context_size),
        "--max-concurrent",
        str(runtime.max_concurrent),
        "--max-resident-models",
        str(runtime.max_resident_models),
        "--max-resident-mem",
        f"{runtime.max_resident_mem_gb}GB",
        "--kv-quant",
        runtime.kv_quant,
    ]
    if runtime.disable_decode_attn_quant:
        argv.append("--no-decode-attn-quant")
    argv.extend(
        [
            "--timeout",
            str(int(runtime.stall_timeout_s)),
            "--prefill-chunk",
            str(runtime.prefill_chunk_tokens),
            "--prefix-cache-mem",
            f"{runtime.prefix_cache_mem_gb}GB",
            "--prefix-cache-disk",
            f"{runtime.prefix_cache_disk_gb}GB",
            "--log-level",
            runtime.log_level,
        ]
    )
    if runtime.disable_backend_log_file:
        argv.extend(["--log-file", "off"])
    if runtime.metrics:
        argv.append("--metrics")
    if requires_embedded_ple(config):
        argv.append("--embedded-ple-required")
    return argv


def build_backend_env(config: Config) -> dict[str, str]:
    """Build the engine child's environment from an explicit whitelist.

    The gateway's own process environment is never inherited. Only variables in
    ``_CHILD_ENV_WHITELIST`` plus the operator-declared ``engine.env_passthrough``
    names that are present in the parent are forwarded. Anything else (secrets,
    CI tokens, unrelated shell state) is deliberately withheld from the child.
    """

    env: dict[str, str] = {}

    for name in (*_CHILD_ENV_WHITELIST, *config.engine.env_passthrough):
        if name.startswith(_FORBIDDEN_CHILD_ENV_PREFIXES):
            continue

        value = os.environ.get(name)

        if value is not None:
            env[name] = value

    return env


def _read_runtime(value: object) -> BackendRuntimeConfig:
    if not isinstance(value, dict):
        raise ValueError("backend_runtime must be a JSON object")
    _require_keys(value, _RUNTIME_KEYS, "backend_runtime")
    return BackendRuntimeConfig(
        context_size=_as_int(value["context_size"], "backend_runtime.context_size"),
        max_concurrent=_as_int(value["max_concurrent"], "backend_runtime.max_concurrent"),
        max_resident_models=_as_int(
            value["max_resident_models"], "backend_runtime.max_resident_models"
        ),
        max_resident_mem_gb=_as_int(
            value["max_resident_mem_gb"], "backend_runtime.max_resident_mem_gb"
        ),
        kv_quant=_as_str(value["kv_quant"], "backend_runtime.kv_quant"),
        disable_decode_attn_quant=_as_bool(
            value["disable_decode_attn_quant"], "backend_runtime.disable_decode_attn_quant"
        ),
        stall_timeout_s=_as_float(value["stall_timeout_s"], "backend_runtime.stall_timeout_s"),
        prefill_chunk_tokens=_as_int(
            value["prefill_chunk_tokens"], "backend_runtime.prefill_chunk_tokens"
        ),
        prefix_cache_mem_gb=_as_int(
            value["prefix_cache_mem_gb"], "backend_runtime.prefix_cache_mem_gb"
        ),
        prefix_cache_disk_gb=_as_int(
            value["prefix_cache_disk_gb"], "backend_runtime.prefix_cache_disk_gb"
        ),
        log_level=_as_str(value["log_level"], "backend_runtime.log_level"),
        disable_backend_log_file=_as_bool(
            value["disable_backend_log_file"], "backend_runtime.disable_backend_log_file"
        ),
        metrics=_as_bool(value["metrics"], "backend_runtime.metrics"),
    )


def _read_models(value: object, *, is_v3: bool) -> dict[str, Model]:
    if not isinstance(value, dict):
        raise ValueError("models must be a JSON object")
    models: dict[str, Model] = {}
    allowed = _MODEL_KEYS | {"load_policy"} if is_v3 else _MODEL_KEYS
    optional: frozenset[str] | set[str] = frozenset() if is_v3 else _MODEL_OPTIONAL_KEYS
    for alias, item in value.items():
        if not isinstance(item, dict):
            raise ValueError(f"Model {alias} must be a JSON object")
        _require_keys(item, allowed, f"model {alias}", optional=optional)
        models[alias] = Model(
            alias=alias,
            backend_id=_as_str(item["backend_id"], f"model {alias}.backend_id"),
            path=Path(_as_str(item["path"], f"model {alias}.path")).expanduser(),
            hf_id=_as_str(item["hf_id"], f"model {alias}.hf_id"),
            revision=_as_str(item["revision"], f"model {alias}.revision"),
            context=_as_int(item["context"], f"model {alias}.context"),
            load_policy=(
                _read_load_policy(item["load_policy"])
                if "load_policy" in item
                else ModelLoadPolicy()
            ),
        )
    return models


def _validate_passthrough_name(name: str) -> None:
    if not name or "=" in name or "\x00" in name:
        raise ValueError(f"Invalid engine.env_passthrough name: {name!r}")

    if name.startswith(_FORBIDDEN_CHILD_ENV_PREFIXES):
        raise ValueError(f"Forbidden engine.env_passthrough variable: {name}")


def _read_engine(value: object, backend_binary: Path) -> EngineConfig:
    if not isinstance(value, dict):
        raise ValueError("engine must be a JSON object")
    _require_keys(value, _ENGINE_KEYS, "engine")
    binary = Path(_as_str(value["binary"], "engine.binary")).expanduser()
    if binary != backend_binary:
        raise ValueError("engine.binary must match backend_binary")
    capabilities = value["required_capabilities"]
    if not isinstance(capabilities, list) or not all(
        isinstance(capability, str) for capability in capabilities
    ):
        raise ValueError("engine.required_capabilities must be a list of strings")
    passthrough = value["env_passthrough"]
    if not isinstance(passthrough, list) or not all(isinstance(name, str) for name in passthrough):
        raise ValueError("engine.env_passthrough must be a list of strings")
    for name in passthrough:
        _validate_passthrough_name(name)
    return EngineConfig(
        kind=_as_str(value["kind"], "engine.kind"),
        contract=_as_str(value["contract"], "engine.contract"),
        binary=binary,
        manifest=Path(_as_str(value["manifest"], "engine.manifest")).expanduser(),
        required_capabilities=frozenset(capabilities),
        env_passthrough=frozenset(passthrough),
    )


def _read_api_keys(value: object) -> ApiKeysConfig:
    if value is None:
        return ApiKeysConfig()

    if not isinstance(value, dict):
        raise ValueError("api_keys must be a JSON object")

    _require_keys(value, _API_KEYS_KEYS, "api_keys")
    store = Path(_as_str(value["store"], "api_keys.store")).expanduser()

    if not str(store):
        raise ValueError("api_keys.store must be a non-empty path")

    return ApiKeysConfig(
        enabled=_as_bool(value["enabled"], "api_keys.enabled"),
        store=store,
    )


def _read_memory_policy(value: object) -> MemoryPolicy:
    if not isinstance(value, dict):
        raise ValueError("memory_policy must be a JSON object")
    _require_keys(value, _MEMORY_POLICY_KEYS, "memory_policy")
    return MemoryPolicy(
        wired_limit_mib=_as_int(value["wired_limit_mib"], "memory_policy.wired_limit_mib"),
        wired_safety_margin_mib=_as_int(
            value["wired_safety_margin_mib"], "memory_policy.wired_safety_margin_mib"
        ),
        engine_budget_mib=_as_int(value["engine_budget_mib"], "memory_policy.engine_budget_mib"),
        require_engine_load_plan=_as_bool(
            value["require_engine_load_plan"], "memory_policy.require_engine_load_plan"
        ),
    )


def _read_load_policy(value: object) -> ModelLoadPolicy:
    if not isinstance(value, dict):
        raise ValueError("model load_policy must be a JSON object")
    _require_keys(value, _LOAD_POLICY_KEYS, "model load_policy")
    manifest_schema_min = _as_int(value["manifest_schema_min"], "load_policy.manifest_schema_min")
    if manifest_schema_min < 1:
        raise ValueError("load_policy.manifest_schema_min must be at least 1")
    return ModelLoadPolicy(
        embedded_ple=_as_enum(value, "embedded_ple", _LOAD_POLICY_ENUMS["embedded_ple"]),
        resident_fallback=_as_enum(
            value, "resident_fallback", _LOAD_POLICY_ENUMS["resident_fallback"]
        ),
        mtp=_as_enum(value, "mtp", _LOAD_POLICY_ENUMS["mtp"]),
        external_drafter=_as_enum(
            value, "external_drafter", _LOAD_POLICY_ENUMS["external_drafter"]
        ),
        vision=_as_enum(value, "vision", _LOAD_POLICY_ENUMS["vision"]),
        manifest_schema_min=manifest_schema_min,
    )


def _require_keys(
    obj: dict[str, object],
    allowed: set[str],
    where: str,
    optional: frozenset[str] | set[str] = frozenset(),
) -> None:
    unknown = sorted(set(obj) - allowed - set(optional))
    if unknown:
        raise ValueError(f"Unknown {where} keys: {', '.join(unknown)}")
    missing = sorted((allowed - set(optional)) - set(obj))
    if missing:
        raise ValueError(f"Missing {where} keys: {', '.join(missing)}")


def _as_int(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{where} must be an integer")
    return value


def _as_float(value: object, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} must be a number")
    return float(value)


def _as_float_or_none(value: object, where: str) -> float | None:
    if value is None:
        return None
    return _as_float(value, where)


def _as_bool(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{where} must be a boolean")
    return value


def _as_str(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{where} must be a string")
    return value


def _as_enum(obj: dict[str, object], key: str, allowed: set[str]) -> str:
    value = _as_str(obj[key], f"load_policy.{key}")

    if value not in allowed:
        raise ValueError(f"load_policy.{key} must be one of {sorted(allowed)}")

    return value


def _validate_models(models: dict[str, Model]) -> None:
    if not models:
        raise ValueError("At least one model must be configured")

    if len({model.backend_id for model in models.values()}) != len(models):
        raise ValueError("Backend model IDs must be unique")

    for model in models.values():
        if _MODEL_ALIAS_PATTERN.fullmatch(model.alias) is None:
            raise ValueError(f"Invalid model alias {model.alias}")

        if not model.path.is_absolute() or not 1024 <= model.context <= _MAX_CONTEXT_TOKENS:
            raise ValueError(f"Invalid path or context for {model.alias}")

        if len(model.revision) != 40 or not all(
            character in "0123456789abcdef" for character in model.revision
        ):
            raise ValueError(f"Unpinned Hugging Face revision for {model.alias}")


def _validate_config(config: Config) -> None:
    if config.host != "127.0.0.1" or config.backend_host != "127.0.0.1":
        raise ValueError("Gateway and backend must bind to loopback")

    if config.port == config.backend_port:
        raise ValueError("Gateway and backend ports must differ")

    for port in (config.port, config.backend_port):
        if not 1024 <= port <= 65535:
            raise ValueError("Ports must be valid and unprivileged")

    if config.max_waiting < 0:
        raise ValueError("Invalid queue limit")

    positive = {
        "queue_timeout_s": config.queue_timeout_s,
        "load_timeout_s": config.load_timeout_s,
        "request_timeout_s": config.request_timeout_s,
        "body_timeout_s": config.body_timeout_s,
        "backend_start_timeout_s": config.backend_start_timeout_s,
        "backend_stop_timeout_s": config.backend_stop_timeout_s,
        "backend_kill_timeout_s": config.backend_kill_timeout_s,
        "backend_health_timeout_s": config.backend_health_timeout_s,
        "backend_restart_window_s": config.backend_restart_window_s,
        "graceful_shutdown_s": config.graceful_shutdown_s,
        "maintenance_stop_budget_s": config.maintenance_stop_budget_s,
    }
    for name, value in positive.items():
        if value <= 0:
            raise ValueError(f"{name} must be positive")

    if config.idle_evict_s is not None and config.idle_evict_s <= 0:
        raise ValueError("idle_evict_s must be positive or null")

    if config.backend_restart_limit < 1:
        raise ValueError("backend_restart_limit must be at least 1")

    if config.backend_health_probe_interval_s < 0:
        raise ValueError("backend_health_probe_interval_s must not be negative")

    if config.max_body_bytes < 1024:
        raise ValueError("Invalid body limit")

    if config.max_response_bytes < 1024 * 1024:
        raise ValueError("max_response_bytes must be at least 1 MiB")

    if (
        config.graceful_shutdown_s + config.backend_stop_timeout_s + config.backend_kill_timeout_s
        > config.maintenance_stop_budget_s - 5
    ):
        raise ValueError("Maintenance stop budget does not fit the shutdown chain")

    runtime = config.backend_runtime
    if runtime.max_concurrent != 1:
        raise ValueError("Backend must allow exactly one concurrent request")
    if runtime.max_resident_models != 1:
        raise ValueError("Backend must keep exactly one resident model")
    if runtime.kv_quant != "off":
        raise ValueError("KV quantization must stay off")
    if not runtime.disable_decode_attn_quant:
        raise ValueError("Decode attention quantization must stay disabled")
    if runtime.context_size < 1024:
        raise ValueError("Backend context size must be at least 1024")
    if runtime.stall_timeout_s >= config.request_timeout_s:
        raise ValueError("Backend stall timeout must end before the gateway deadline")
    if runtime.prefix_cache_mem_gb >= runtime.max_resident_mem_gb:
        raise ValueError("Hot prefix cache must stay below the resident memory cap")
    if runtime.prefix_cache_disk_gb <= 0:
        raise ValueError("SSD prefix cache budget must be positive")
    if runtime.max_resident_mem_gb * 1024 > config.gpu_wired_limit_mb - 1024:
        raise ValueError("Resident memory cap exceeds the GPU wired-memory headroom")

    contexts = [model.context for model in config.models.values()]
    if max(contexts) > runtime.context_size:
        raise ValueError("Model context exceeds the backend context size")
    if not 0 < runtime.prefill_chunk_tokens <= min(contexts):
        raise ValueError("Prefill chunk must fit the smallest model context")

    memory_policy = config.memory_policy
    if memory_policy.engine_budget_mib <= 0:
        raise ValueError("memory_policy.engine_budget_mib must be positive")
    if memory_policy.wired_safety_margin_mib < 0:
        raise ValueError("memory_policy.wired_safety_margin_mib must not be negative")
    if memory_policy.wired_limit_mib != config.gpu_wired_limit_mb:
        raise ValueError("memory_policy.wired_limit_mib must match gpu_wired_limit_mb")
    if (
        memory_policy.engine_budget_mib + memory_policy.wired_safety_margin_mib
        > memory_policy.wired_limit_mib
    ):
        raise ValueError("memory_policy engine budget plus safety margin exceeds wired limit")
    if memory_policy.require_engine_load_plan:
        raise ValueError(
            "memory_policy.require_engine_load_plan is not enforced in Phase 1; keep it false"
        )

    if (
        requires_embedded_ple(config)
        and CAP_EMBEDDED_PLE not in config.engine.required_capabilities
    ):
        raise ValueError(
            "An embedded-PLE-required model requires engine.required_capabilities "
            f"to include {CAP_EMBEDDED_PLE}"
        )
