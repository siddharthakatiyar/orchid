import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from config.loader import ConfigError, load_configuration, load_yaml_primitives
from config.schema import (
    AuthenticationConfig,
    AuthenticationKind,
    BillingMode,
    CandidateActivation,
    Capability,
    EngineKind,
    EnvironmentValueType,
    ExhaustedBehavior,
    FallbackCondition,
    FutureRoutingFeature,
    IndependenceFloor,
    LogicalRole,
    ProviderFamily,
    QualificationStatus,
    ReloadFailureBehavior,
    RetryableFailureKind,
    RuntimeLimits,
    ShadowCostBasis,
    TaskRisk,
    to_primitive,
    validate_alias,
)


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "config" / "control-plane.yaml"


@pytest.mark.parametrize(
    ("enum_type", "values"),
    [
        (LogicalRole, {"parent_orchestrator", "domain_orchestrator", "implementation_worker", "test_worker", "standard_reviewer", "critical_reviewer", "integration_investigator", "release_manager"}),
        (Capability, {"orchestration_complex", "orchestration_standard", "backend_standard", "backend_complex", "frontend_simple", "frontend_complex", "mechanical", "documentation", "test_generation", "debugging", "migration_sensitive", "concurrency_sensitive", "security_sensitive", "infrastructure_standard", "infrastructure_sensitive"}),
        (EngineKind, {"mock", "codex_cli", "claude_code", "opencode", "direct_api"}),
        (ProviderFamily, {"openai", "anthropic", "deepseek", "local_mock", "other"}),
        (BillingMode, {"subscription", "api"}),
        (AuthenticationKind, {"none", "local_account", "environment"}),
        (TaskRisk, {"ordinary", "high_risk"}),
        (ShadowCostBasis, {"per_execution", "per_active_minute", "per_active_hour"}),
        (QualificationStatus, {"unassessed", "provisional", "qualified", "disqualified"}),
        (CandidateActivation, {"normal", "fallback_only", "escalation_only"}),
        (FallbackCondition, {"disabled", "unavailable", "misconfigured", "cooldown", "circuit_open", "transient_failure", "timeout", "capacity_exhausted", "billing_unavailable", "qualification_unavailable", "adapter_unavailable", "project_disallowed", "risk_disallowed", "capability_mismatch", "independence_conflict", "engine_provider_mismatch", "billing_mode_unsupported"}),
        (RetryableFailureKind, {"provider_transient", "timeout"}),
        (ExhaustedBehavior, {"provider_wait", "block", "escalate"}),
        (EnvironmentValueType, {"string", "integer", "number", "boolean", "string_array"}),
        (ReloadFailureBehavior, {"pause_new_dispatch"}),
    ],
)
def test_closed_enums(enum_type, values):
    assert {item.value for item in enum_type} == values
    with pytest.raises(ValueError):
        enum_type("not_a_member")


@pytest.mark.parametrize("alias", ["a", "mock_a", "a0", "a" * 64])
def test_alias_accepts_safe_internal_names(alias):
    assert validate_alias(alias) == alias


@pytest.mark.parametrize("alias", ["", "A", "mock-a", "a.b", "../x", "a/b", "with space", "a" * 65, "0start"])
def test_alias_rejects_unsafe_names(alias):
    with pytest.raises(ValueError):
        validate_alias(alias)


def test_authentication_invariants():
    assert AuthenticationConfig(AuthenticationKind.NONE, ()).credential_env_refs == ()
    assert AuthenticationConfig(AuthenticationKind.LOCAL_ACCOUNT, ()).credential_env_refs == ()
    assert AuthenticationConfig(AuthenticationKind.ENVIRONMENT, ["DEEPSEEK_API_KEY"]).credential_env_refs == ("DEEPSEEK_API_KEY",)
    with pytest.raises(ValueError):
        AuthenticationConfig(AuthenticationKind.NONE, ["TOKEN"])
    with pytest.raises(ValueError):
        AuthenticationConfig(AuthenticationKind.LOCAL_ACCOUNT, ["TOKEN"])
    with pytest.raises(ValueError):
        AuthenticationConfig(AuthenticationKind.ENVIRONMENT, [])
    with pytest.raises(ValueError):
        AuthenticationConfig(AuthenticationKind.ENVIRONMENT, ["bad-name"])


def test_numeric_bounds_and_review_floor_are_constructor_invariants():
    with pytest.raises(ValueError):
        RuntimeLimits(0, 1, 1, 1, 1, 1)
    with pytest.raises(ValueError):
        RuntimeLimits(2, 1, 1, 1, 1, 1)
    with pytest.raises(ValueError):
        IndependenceFloor(False)


def test_future_routing_cannot_be_enabled_in_version_one():
    with pytest.raises(ValueError):
        FutureRoutingFeature(True, None, None)


def test_loaded_configuration_is_deeply_immutable_and_detached():
    raw = load_yaml_primitives(BASE)
    loaded = load_configuration(BASE, environment={}, runtime_override_path=None)
    raw["runtime"]["concurrency"]["global"] = 999
    assert loaded.config.runtime.concurrency.global_limit == 4
    with pytest.raises(TypeError):
        loaded.config.models["new"] = loaded.config.models["mock_model_a"]
    with pytest.raises(FrozenInstanceError):
        loaded.config.runtime.reload.enabled = True
    with pytest.raises(AttributeError):
        loaded.config.roles[LogicalRole.PARENT_ORCHESTRATOR].selection.candidate_order.append("x")


def test_capabilities_have_no_implicit_hierarchy(tmp_path):
    raw = load_yaml_primitives(BASE)
    raw["models"]["mock_model_b"]["capabilities"].remove("backend_standard")
    path = tmp_path / "control-plane.yaml"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        load_configuration(path, environment={}, runtime_override_path=None)
    assert error.value.code == "CFG_CAPABILITY_MISMATCH"


def test_serialization_is_json_compatible_and_secret_value_free():
    loaded = load_configuration(BASE, profile_name="mock_a", environment={}, runtime_override_path=None)
    serialized = to_primitive(loaded)
    encoded = json.dumps(serialized, sort_keys=True, allow_nan=False)
    assert "mappingproxy" not in encoded
    assert "mock_a" in encoded
