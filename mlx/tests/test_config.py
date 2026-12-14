# =============================================================================
# mlx/tests/test_config.py
#
# Schema-v2 validation matrix: typed backend runtime, exact argv generation
# and the cross-constraint checks that keep the single-resident contract.
# =============================================================================

from __future__ import annotations

import json
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import pytest
from mlx_gateway.config import (
    BackendRuntimeConfig,
    Model,
    ModelLoadPolicy,
    build_backend_argv,
    build_backend_env,
    load_config,
)
from mlx_gateway.exceptions import GatewayError
from mlx_gateway.utils.capability_contract import (
    CAP_EMBEDDED_PLE,
    CAP_EXPLICIT_MTP,
    CAP_LOAD_PLAN_V1,
    required_capabilities_for_model,
)
from mlx_gateway.utils.engine_attestation import (
    build_engine_manifest,
    validate_engine_attestation,
    write_engine_manifest,
)

REPO_MLX_JSON = Path(__file__).resolve().parents[1] / "mlx.json"
OPENCODE_PROFILE_NAMES = (
    "opencode.lan.json",
    "opencode.openai.json",
    "opencode.openai.playwright.json",
    "opencode.prod.json",
    "opencode.rental.json",
)


def base_config_json(tmp_path: Path) -> dict[str, Any]:
    models: dict[str, Any] = {}
    for alias, context in (("Qwen_3_8", 262144), ("Qwembedder_3", 40960)):
        model_path = tmp_path / alias
        model_path.mkdir(exist_ok=True)
        models[alias] = {
            "backend_id": f"org/{alias}",
            "path": str(model_path),
            "hf_id": f"org/{alias}",
            "revision": "a" * 40,
            "context": context,
        }
    return {
        "schema_version": 2,
        "host": "127.0.0.1",
        "port": 1235,
        "backend_host": "127.0.0.1",
        "backend_port": 11234,
        "backend_binary": str(tmp_path / "mlx-serve"),
        "model_dir": str(tmp_path),
        "backend_log": str(tmp_path / "backend.log"),
        "max_waiting": 8,
        "queue_timeout_s": 900,
        "load_timeout_s": 600,
        "request_timeout_s": 7200,
        "max_body_bytes": 50331648,
        "max_response_bytes": 67108864,
        "body_timeout_s": 120,
        "idle_evict_s": 28800,
        "gpu_wired_limit_mb": 118784,
        "backend_start_timeout_s": 60,
        "backend_stop_timeout_s": 15,
        "backend_kill_timeout_s": 5,
        "backend_health_timeout_s": 2,
        "backend_health_probe_interval_s": 30,
        "backend_restart_limit": 3,
        "backend_restart_window_s": 600,
        "graceful_shutdown_s": 90,
        "maintenance_stop_budget_s": 120,
        "backend_runtime": {
            "context_size": 262144,
            "max_concurrent": 1,
            "max_resident_models": 1,
            "max_resident_mem_gb": 115,
            "kv_quant": "off",
            "disable_decode_attn_quant": True,
            "stall_timeout_s": 1800,
            "prefill_chunk_tokens": 4096,
            "prefix_cache_mem_gb": 4,
            "prefix_cache_disk_gb": 1400,
            "log_level": "info",
            "disable_backend_log_file": True,
            "metrics": True,
        },
        "models": models,
    }


def write_config(tmp_path: Path, data: dict[str, Any]) -> Path:
    source = tmp_path / "mlx.json"
    source.write_text(json.dumps(data))
    return source


def test_runtime_config_v2_loads_and_generates_exact_backend_argv(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, base_config_json(tmp_path)))

    assert config.backend_runtime == BackendRuntimeConfig()
    assert config.max_response_bytes == 67_108_864
    assert config.maintenance_stop_budget_s == 120
    assert not hasattr(config, "backend_args")

    argv = build_backend_argv(config)
    assert argv == [
        str(tmp_path / "mlx-serve"),
        "--serve",
        "--host",
        "127.0.0.1",
        "--port",
        "11234",
        "--model-dir",
        str(tmp_path),
        "--ctx-size",
        "262144",
        "--max-concurrent",
        "1",
        "--max-resident-models",
        "1",
        "--max-resident-mem",
        "115GB",
        "--kv-quant",
        "off",
        "--no-decode-attn-quant",
        "--timeout",
        "1800",
        "--prefill-chunk",
        "4096",
        "--prefix-cache-mem",
        "4GB",
        "--prefix-cache-disk",
        "1400GB",
        "--log-level",
        "info",
        "--log-file",
        "off",
        "--metrics",
    ]
    assert "--idle-evict-secs" not in argv


def test_runtime_config_rejects_unknown_keys(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["backend_args"] = ["--ctx-size", "1"]
    with pytest.raises(ValueError, match="Unknown top-level keys"):
        load_config(write_config(tmp_path, data))

    data = base_config_json(tmp_path)
    data["backend_runtime"]["max_concurrent_requests"] = 1
    with pytest.raises(ValueError, match="Unknown backend_runtime keys"):
        load_config(write_config(tmp_path, data))

    data = base_config_json(tmp_path)
    data["models"]["Qwen_3_8"]["extra"] = True
    with pytest.raises(ValueError, match="Unknown model Qwen_3_8 keys"):
        load_config(write_config(tmp_path, data))


def test_runtime_config_requires_one_concurrent_and_one_resident_model(
    tmp_path: Path,
) -> None:
    data = base_config_json(tmp_path)
    data["backend_runtime"]["max_concurrent"] = 2
    with pytest.raises(ValueError, match="exactly one concurrent request"):
        load_config(write_config(tmp_path, data))

    data = base_config_json(tmp_path)
    data["backend_runtime"]["max_resident_models"] = 2
    with pytest.raises(ValueError, match="exactly one resident model"):
        load_config(write_config(tmp_path, data))


def test_runtime_config_rejects_prefill_larger_than_smallest_model_context(
    tmp_path: Path,
) -> None:
    data = base_config_json(tmp_path)
    data["backend_runtime"]["prefill_chunk_tokens"] = 40_961
    with pytest.raises(ValueError, match="Prefill chunk must fit"):
        load_config(write_config(tmp_path, data))


def test_runtime_config_allows_extended_model_context(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["backend_runtime"]["context_size"] = 327_680
    data["models"]["Qwen_3_8"]["context"] = 327_680

    config = load_config(write_config(tmp_path, data))

    assert config.backend_runtime.context_size == 327_680
    assert config.models["Qwen_3_8"].context == 327_680


def test_runtime_config_requires_gpu_headroom(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["gpu_wired_limit_mb"] = 115 * 1024
    with pytest.raises(ValueError, match="GPU wired-memory headroom"):
        load_config(write_config(tmp_path, data))


def test_runtime_config_rejects_invalid_shutdown_budget(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["graceful_shutdown_s"] = 110
    with pytest.raises(ValueError, match="Maintenance stop budget"):
        load_config(write_config(tmp_path, data))


def test_runtime_config_rejects_backend_stall_longer_than_gateway_request(
    tmp_path: Path,
) -> None:
    data = base_config_json(tmp_path)
    data["backend_runtime"]["stall_timeout_s"] = 7200
    with pytest.raises(ValueError, match="stall timeout must end before"):
        load_config(write_config(tmp_path, data))


def test_repository_mlx_json_loads_successfully() -> None:
    config = load_config(REPO_MLX_JSON)

    assert set(config.models) == {
        "Qwen_3_8_Flash_Next",
        "Qwembedder_3",
        "Muse_Glimmer_30B",
        "LTX_2_5",
        "Krea_2_Turbo",
        "Qwen_Image_21_Turbo",
        "Inkling_2_Mini",
        "Qwen4_35B_A3B",
    }
    assert config.backend_runtime.max_concurrent == 1
    assert config.backend_runtime.max_resident_models == 1
    assert config.graceful_shutdown_s == 90
    assert config.maintenance_stop_budget_s == 120
    argv = build_backend_argv(config)
    assert argv.count("--ctx-size") == 1
    assert argv.count("--max-concurrent") == 1
    assert "--idle-evict-secs" not in argv
    # Production registers no embedded-PLE-required model, so the serve-level flag
    # must never appear and the production argv stays byte-identical to its tail.
    assert "--embedded-ple-required" not in argv
    assert argv[-5:] == ["--log-level", "info", "--log-file", "off", "--metrics"]


def test_qwen4_context_matches_engine_limit() -> None:
    config = load_config(REPO_MLX_JSON)
    model = config.models["Qwen4_35B_A3B"]

    assert model.hf_id == "ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit"
    assert model.revision == "c52b29abfbdc0d25185529f6d19aa3808c6ea69e"
    assert model.context == config.backend_runtime.context_size == 716800


def test_qwen4_opencode_profiles_use_flash_settings() -> None:
    config = load_config(REPO_MLX_JSON)
    profile_dir = REPO_MLX_JSON.parent.parent / "opencode"
    rental = json.loads((profile_dir / "opencode.rental.json").read_text(encoding="utf-8"))
    flash = rental["providers"]["alka-mlx"]["models"]["Qwen 3.8 Flash Next"]
    for name in OPENCODE_PROFILE_NAMES:
        data = json.loads((profile_dir / name).read_text(encoding="utf-8"))
        models = data["providers"]["alka-mlx"]["models"]
        model = models["Qwen 4 35B"]
        assert model["disabled"] is False
        if name == "opencode.rental.json":
            assert models["Qwen 3.8 Flash Next"]["disabled"] is False
        else:
            assert "Qwen 3.8 Flash Next" not in models
        assert model["modelID"] == "Qwen4_35B_A3B"
        assert model["capabilities"] == flash["capabilities"]
        assert model["settings"] == flash["settings"]
        assert model["variants"] == [
            flash["variants"][0],
            {
                "id": "high",
                "settings": {"reasoningEffort": "high"},
                "body": {"reasoning_budget_tokens": 12288},
            },
            flash["variants"][2],
        ]
        assert model["body"] == {**flash["body"], "max_tokens": 131072}
        assert model["limit"] == {
            "context": 716800,
            "input": 585728,
            "output": 131072,
        }
        assert model["limit"]["context"] <= config.models["Qwen4_35B_A3B"].context
        assert model["limit"]["input"] + model["limit"]["output"] == model["limit"]["context"]
        agents = data["agents"]
        assert agents["pentest"]["model"] == "alka-mlx/Qwen 4 35B#xHigh"
        assert agents["qwen-high-sub"]["model"] == "alka-mlx/Qwen 4 35B#high"
        assert "qwen-medium-sub" not in agents
        for agent in agents.values():
            for rule in agent.get("permissions", []):
                assert rule.get("resource") != "qwen-medium-sub"
        for name_of_agent in ("build", "plan", "Coding", "pentest"):
            rules = [
                rule
                for rule in agents[name_of_agent]["permissions"]
                if rule.get("action") == "subagent"
                and rule.get("resource") in ("*", "qwen-high-sub")
            ]
            assert rules[-1]["resource"] == "qwen-high-sub"
            assert rules[-1]["effect"] == "allow"
        assert agents["qwen-xhigh-sub"]["model"] == "alka-mlx/Qwen 4 35B#xHigh"
        assert agents["title"]["model"] == "alka-mlx/Qwen 4 35B"
        assert all(
            "Qwen 3.8 Flash Next" not in str(agent.get("model", "")) for agent in agents.values()
        )
        if name == "opencode.openai.playwright.json":
            assert agents["playwright-tests"]["model"] == "alka-mlx/Qwen 4 35B#high"
        if name == "opencode.rental.json":
            assert all(not entry.get("disabled", False) for entry in models.values())


def test_inkling_opencode_profiles_fit_gateway_context() -> None:
    config = load_config(REPO_MLX_JSON)
    context = config.models["Inkling_2_Mini"].context
    assert context == 716800

    profile_dir = REPO_MLX_JSON.parent.parent / "opencode"
    for name in OPENCODE_PROFILE_NAMES:
        profile = profile_dir / name
        data = json.loads(profile.read_text(encoding="utf-8"))
        models = data.get("providers", {}).get("alka-mlx", {}).get("models", {})
        model = models["Inkling 2 Mini"]
        assert model["modelID"] == "Inkling_2_Mini"
        assert model["limit"] == {"context": 716800, "input": 585728, "output": 131072}
        assert model["limit"]["context"] <= context
        assert model["body"]["max_tokens"] == model["limit"]["output"]
        assert model["limit"]["input"] + model["limit"]["output"] == model["limit"]["context"]
        assert any(variant["id"] == "xHigh" for variant in model["variants"])
        agents = data["agents"]
        subagent = agents["inkling-xhigh-sub"]
        assert subagent["mode"] == "subagent"
        assert subagent["model"] == "alka-mlx/Inkling 2 Mini#xHigh"
        assert subagent["system"] == agents["qwen-xhigh-sub"]["system"]
        for action, effect in (
            ("alka_*", "deny"),
            ("alka-web-search_web_search", "allow"),
            ("shell", "ask"),
            ("webfetch", "allow"),
        ):
            assert {"action": action, "resource": "*", "effect": effect} in subagent["permissions"]
        for primary in ("build", "plan", "Coding", "pentest"):
            rules = [
                rule
                for rule in agents[primary]["permissions"]
                if rule.get("action") == "subagent"
                and rule.get("resource") in ("*", "inkling-xhigh-sub")
            ]
            assert rules[-1]["resource"] == "inkling-xhigh-sub"
            assert rules[-1]["effect"] == "allow"


@pytest.mark.parametrize("name", OPENCODE_PROFILE_NAMES)
def test_opencode_shell_requires_approval(name: str) -> None:
    profile = REPO_MLX_JSON.parent.parent / "opencode" / name
    data = json.loads(profile.read_text(encoding="utf-8"))
    shell_ask = {"action": "shell", "resource": "*", "effect": "ask"}
    assert [rule for rule in data["permissions"] if rule["action"] == "shell"] == [shell_ask]
    assert all(
        rule["action"] != "tool.use" or not rule["resource"].startswith("shell:")
        for rule in data["policies"]
    )
    assert "auto" not in data["agents"]
    for agent_name, agent in data["agents"].items():
        shell_rules = [rule for rule in agent.get("permissions", []) if rule["action"] == "shell"]
        assert len(shell_rules) <= 1, agent_name
        assert all(rule == shell_ask for rule in shell_rules), agent_name


@pytest.mark.parametrize("name", OPENCODE_PROFILE_NAMES)
def test_opencode_inherited_permissions(name: str) -> None:
    profile = REPO_MLX_JSON.parent.parent / "opencode" / name
    data = json.loads(profile.read_text(encoding="utf-8"))
    agents = data["agents"]
    edit_ask = {"action": "edit", "resource": "*", "effect": "ask"}
    browser_deny = {"action": "browser_*", "resource": "*", "effect": "deny"}
    is_playwright = name == "opencode.openai.playwright.json"

    assert data["permissions"].count(edit_ask) == 1
    assert browser_deny not in data["permissions"]

    def effect(agent: str, action: str) -> str:
        rules = [*data["permissions"], *agents[agent].get("permissions", [])]
        return next(
            (
                rule["effect"]
                for rule in reversed(rules)
                if fnmatchcase(action, rule["action"]) and fnmatchcase("*", rule["resource"])
            ),
            "allow",
        )

    for agent in (
        "build",
        "plan",
        "Coding",
        "pentest",
        "inkling-xhigh-sub",
        "qwen-high-sub",
        "qwen-xhigh-sub",
        "gpt-terra-middle-sub",
        "gpt-sol-xhigh-sub",
    ):
        if agent not in agents:
            continue
        rules = agents[agent]["permissions"]
        assert edit_ask not in rules, agent
        assert rules.count(browser_deny) == (1 if is_playwright else 0), agent
        assert effect(agent, "edit") == ("deny" if agent == "plan" else "ask"), agent
        assert effect(agent, "shell") == "ask", agent
        if is_playwright:
            assert effect(agent, "browser_snapshot") == "deny", agent

    if is_playwright:
        assert effect("playwright-tests", "browser_snapshot") == "allow"
        assert effect("playwright-tests", "browser_run_code_unsafe") == "ask"


def test_idle_evict_s_null_and_absent_disable_eviction(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["idle_evict_s"] = None
    assert load_config(write_config(tmp_path, data)).idle_evict_s is None

    data = base_config_json(tmp_path)
    del data["idle_evict_s"]
    assert load_config(write_config(tmp_path, data)).idle_evict_s is None


def test_idle_evict_s_zero_is_rejected(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["idle_evict_s"] = 0
    with pytest.raises(ValueError, match="idle_evict_s must be positive or null"):
        load_config(write_config(tmp_path, data))


def v3_config_json(tmp_path: Path) -> dict[str, Any]:
    data = base_config_json(tmp_path)
    data["schema_version"] = 3
    data["engine"] = {
        "kind": "ddalcu-mlx-serve",
        "contract": "legacy",
        "binary": data["backend_binary"],
        "manifest": str(tmp_path / ".mlx-gateway-engine.json"),
        "required_capabilities": [],
        "env_passthrough": [],
    }
    data["memory_policy"] = {
        "wired_limit_mib": data["gpu_wired_limit_mb"],
        "wired_safety_margin_mib": 1024,
        "engine_budget_mib": 117760,
        "require_engine_load_plan": False,
    }
    for model in data["models"].values():
        model["load_policy"] = {
            "embedded_ple": "forbidden",
            "resident_fallback": "allowed",
            "mtp": "auto",
            "external_drafter": "allowed",
            "vision": "auto",
            "manifest_schema_min": 1,
        }
    return data


def test_schema_v3_loads_engine_memory_policy_and_load_policy(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, v3_config_json(tmp_path)))

    assert config.engine.kind == "ddalcu-mlx-serve"
    assert config.engine.binary == config.backend_binary
    assert config.engine.required_capabilities == frozenset()
    assert config.memory_policy.engine_budget_mib == 117760
    assert config.memory_policy.wired_limit_mib == config.gpu_wired_limit_mb
    assert config.models["Qwen_3_8"].load_policy == ModelLoadPolicy()


def test_schema_v3_argv_is_byte_identical_to_v2(tmp_path: Path) -> None:
    v2 = load_config(write_config(tmp_path, base_config_json(tmp_path)))
    v3_source = tmp_path / "mlx-v3.json"
    v3_source.write_text(json.dumps(v3_config_json(tmp_path)))
    v3 = load_config(v3_source)

    assert build_backend_argv(v3) == build_backend_argv(v2)


def test_embedded_required_model_requires_operator_engine_capability(tmp_path: Path) -> None:
    # A model demanding the embedded PLE path is rejected at parse time unless the
    # operator declared the engine must attest the capability, so a config can
    # never emit --embedded-ple-required to an engine that does not know the flag.
    data = v3_config_json(tmp_path)
    data["models"]["Qwen_3_8"]["load_policy"]["embedded_ple"] = "required"
    with pytest.raises(ValueError, match="engine.required_capabilities"):
        load_config(write_config(tmp_path, data))


def test_embedded_required_model_appends_serve_flag_once(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    data["models"]["Qwen_3_8"]["load_policy"]["embedded_ple"] = "required"
    data["engine"]["required_capabilities"] = [CAP_EMBEDDED_PLE]
    config = load_config(write_config(tmp_path, data))

    argv = build_backend_argv(config)
    assert argv.count("--embedded-ple-required") == 1
    assert argv[-1] == "--embedded-ple-required"


def test_operator_capability_alone_does_not_enable_embedded_ple(tmp_path: Path) -> None:
    # Declaring the engine capability is an attestation precondition, not a
    # request to activate embedded PLE: with every model forbidden, no flag.
    data = v3_config_json(tmp_path)
    data["engine"]["required_capabilities"] = [CAP_EMBEDDED_PLE]
    config = load_config(write_config(tmp_path, data))

    assert "--embedded-ple-required" not in build_backend_argv(config)


def test_legacy_v2_profile_is_synthesized(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, base_config_json(tmp_path)))

    assert config.engine.contract == "legacy"
    assert config.engine.binary == config.backend_binary
    assert config.engine.required_capabilities == frozenset()
    assert config.memory_policy.wired_limit_mib == config.gpu_wired_limit_mb
    assert config.memory_policy.engine_budget_mib == 115 * 1024
    assert config.memory_policy.require_engine_load_plan is False


def test_schema_v3_requires_engine_and_memory_policy(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    del data["engine"]
    with pytest.raises(ValueError, match="Missing top-level keys"):
        load_config(write_config(tmp_path, data))

    data = v3_config_json(tmp_path)
    del data["memory_policy"]
    with pytest.raises(ValueError, match="Missing top-level keys"):
        load_config(write_config(tmp_path, data))


def test_engine_binary_must_match_backend_binary(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    data["engine"]["binary"] = str(tmp_path / "other-binary")
    with pytest.raises(ValueError, match="engine.binary must match backend_binary"):
        load_config(write_config(tmp_path, data))


def test_memory_policy_wired_limit_must_match_gpu_wired_limit(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    data["memory_policy"]["wired_limit_mib"] = 99999
    with pytest.raises(ValueError, match="wired_limit_mib must match gpu_wired_limit_mb"):
        load_config(write_config(tmp_path, data))


def test_unknown_schema_version_rejected(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    data["schema_version"] = 4
    with pytest.raises(ValueError, match="Unsupported gateway schema version"):
        load_config(write_config(tmp_path, data))


def test_build_backend_env_never_leaks_parent_vars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("HOME", "/Users/tester")
    monkeypatch.setenv("SECRET_TOKEN", "do-not-forward")
    monkeypatch.setenv("HF_TOKEN", "do-not-forward")
    monkeypatch.setenv("DYLD_INSERT_LIBRARIES", "/evil/lib.dylib")

    config = load_config(write_config(tmp_path, base_config_json(tmp_path)))
    env = build_backend_env(config)

    assert env["PATH"] == "/usr/bin"
    assert env["HOME"] == "/Users/tester"
    assert "SECRET_TOKEN" not in env
    assert "HF_TOKEN" not in env
    assert "DYLD_INSERT_LIBRARIES" not in env


def test_build_backend_env_forwards_only_declared_passthrough(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MY_ENGINE_VAR", "engine-value")
    monkeypatch.setenv("SECRET_TOKEN", "do-not-forward")
    data = v3_config_json(tmp_path)
    data["engine"]["env_passthrough"] = ["MY_ENGINE_VAR"]
    config = load_config(write_config(tmp_path, data))

    env = build_backend_env(config)
    assert env.get("MY_ENGINE_VAR") == "engine-value"
    assert "SECRET_TOKEN" not in env


def _model(tmp_path: Path, load_policy: ModelLoadPolicy) -> Model:
    return Model(
        alias="Qwen_3_8",
        backend_id="org/Qwen_3_8",
        path=tmp_path / "Qwen_3_8",
        hf_id="org/Qwen_3_8",
        revision="a" * 40,
        context=262144,
        load_policy=load_policy,
    )


def test_default_load_policy_requires_no_engine_capability(tmp_path: Path) -> None:
    assert required_capabilities_for_model(_model(tmp_path, ModelLoadPolicy())) == frozenset()


def test_load_policy_required_features_map_to_capabilities(tmp_path: Path) -> None:
    model = _model(
        tmp_path,
        ModelLoadPolicy(
            embedded_ple="required",
            mtp="required",
            manifest_schema_min=2,
        ),
    )

    assert required_capabilities_for_model(model) == frozenset(
        {CAP_EMBEDDED_PLE, CAP_EXPLICIT_MTP, CAP_LOAD_PLAN_V1}
    )


def test_allowed_or_forbidden_load_policy_requires_no_capability(tmp_path: Path) -> None:
    model = _model(
        tmp_path,
        ModelLoadPolicy(
            embedded_ple="allowed",
            mtp="forbidden",
            manifest_schema_min=1,
        ),
    )

    assert required_capabilities_for_model(model) == frozenset()


def test_validated_attestation_snapshot_reports_capabilities(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    binary = Path(data["backend_binary"])
    binary.write_text("#!/bin/sh\n")
    write_engine_manifest(
        Path(data["engine"]["manifest"]),
        build_engine_manifest(binary, capabilities=["embedded_safetensors_ple"]),
    )
    config = load_config(write_config(tmp_path, data))

    attestation = validate_engine_attestation(config)

    assert attestation.capabilities == frozenset({CAP_EMBEDDED_PLE})
    assert len(attestation.binary_sha256) == 64


def test_missing_attestation_fails_closed(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, base_config_json(tmp_path)))

    with pytest.raises(GatewayError) as exc:
        validate_engine_attestation(config)

    assert exc.value.code == "ENGINE_ATTESTATION_MISSING"


def test_env_passthrough_rejects_dyld_injection(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    data["engine"]["env_passthrough"] = ["DYLD_INSERT_LIBRARIES"]

    with pytest.raises(ValueError, match="Forbidden engine.env_passthrough"):
        load_config(write_config(tmp_path, data))


def test_load_policy_rejects_unknown_enum(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    data["models"]["Qwen_3_8"]["load_policy"]["mtp"] = "sometimes"

    with pytest.raises(ValueError, match="load_policy.mtp must be one of"):
        load_config(write_config(tmp_path, data))


def test_v3_model_requires_load_policy(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    del data["models"]["Qwen_3_8"]["load_policy"]

    with pytest.raises(ValueError, match="Missing model Qwen_3_8 keys"):
        load_config(write_config(tmp_path, data))


def test_v2_model_may_omit_load_policy(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, base_config_json(tmp_path)))

    assert config.models["Qwen_3_8"].load_policy == ModelLoadPolicy()


def test_relative_backend_binary_rejected(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["backend_binary"] = "mlx-serve"

    with pytest.raises(ValueError, match="backend_binary must be an absolute path"):
        load_config(write_config(tmp_path, data))


def test_require_engine_load_plan_rejected_in_phase1(tmp_path: Path) -> None:
    data = v3_config_json(tmp_path)
    data["memory_policy"]["require_engine_load_plan"] = True

    with pytest.raises(ValueError, match="not enforced in Phase 1"):
        load_config(write_config(tmp_path, data))


def test_v2_without_api_keys_block_defaults_to_disabled(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, base_config_json(tmp_path)))

    assert config.api_keys.enabled is False
    assert config.api_keys.store == Path("mlx/keys.json")


def test_v3_without_api_keys_block_defaults_to_disabled(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, v3_config_json(tmp_path)))

    assert config.api_keys.enabled is False


def test_v2_and_v3_accept_api_keys_block(tmp_path: Path) -> None:
    for builder in (base_config_json, v3_config_json):
        data = builder(tmp_path)
        data["api_keys"] = {"enabled": True, "store": str(tmp_path / "keys.json")}
        config = load_config(write_config(tmp_path, data))

        assert config.api_keys.enabled is True
        assert config.api_keys.store == tmp_path / "keys.json"


def test_api_keys_unknown_child_key_rejected(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["api_keys"] = {"enabled": True, "store": "mlx/keys.json", "hot_reload": False}

    with pytest.raises(ValueError, match="Unknown api_keys keys: hot_reload"):
        load_config(write_config(tmp_path, data))


def test_api_keys_missing_child_key_rejected(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["api_keys"] = {"enabled": True}

    with pytest.raises(ValueError, match="Missing api_keys keys: store"):
        load_config(write_config(tmp_path, data))


def test_api_keys_bad_types_rejected(tmp_path: Path) -> None:
    data = base_config_json(tmp_path)
    data["api_keys"] = {"enabled": "yes", "store": "mlx/keys.json"}

    with pytest.raises(ValueError, match="api_keys.enabled must be a boolean"):
        load_config(write_config(tmp_path, data))

    data["api_keys"] = {"enabled": True, "store": 5}

    with pytest.raises(ValueError, match="api_keys.store must be a string"):
        load_config(write_config(tmp_path, data))

    data["api_keys"] = "mlx/keys.json"

    with pytest.raises(ValueError, match="api_keys must be a JSON object"):
        load_config(write_config(tmp_path, data))
