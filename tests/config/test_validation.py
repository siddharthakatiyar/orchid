import json
from dataclasses import replace
from pathlib import Path

import pytest

from config import (
    AdapterCapabilityView,
    AvailabilityStatus,
    ExecutionRoutingRequest,
    LifecycleRole,
    RetryContext,
    RoutingReasonCode,
    build_preflight_plan,
    build_ready_availability_view,
    load_configuration,
    resolve_execution_target,
    to_primitive,
    validate_cross_catalog,
    validate_operational_readiness,
)
from config.loader import ConfigError, load_yaml_primitives
from config.schema import CandidateActivation, Capability, LogicalRole, TaskRisk


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "config" / "control-plane.yaml"
PROFILES = ("codex_heavy", "claude_max_active", "deepseek_economy", "mock_a", "mock_b")
MOCK_ADAPTERS = AdapterCapabilityView(frozenset({"deterministic_mock_v1"}))


def _config(profile="mock_a"):
    return load_configuration(
        BASE, profile_name=profile, environment={}, runtime_override_path=None
    ).config


def _replace_role(config, role, policy):
    roles = dict(config.roles)
    roles[role] = policy
    return replace(config, roles=roles)


def _replace_model(config, alias, model):
    models = dict(config.models)
    models[alias] = model
    return replace(config, models=models)


def _replace_provider(config, alias, provider):
    providers = dict(config.providers)
    providers[alias] = provider
    return replace(config, providers=providers)


def _request(role=LogicalRole.IMPLEMENTATION_WORKER):
    return ExecutionRoutingRequest(
        routing_request_version=1,
        execution_id="exec-validation",
        project_id="truth-slice-demo",
        logical_role=role,
        lifecycle_role=(
            LifecycleRole.REVIEW
            if role in {LogicalRole.STANDARD_REVIEWER, LogicalRole.CRITICAL_REVIEWER}
            else LifecycleRole.IMPLEMENT
        ),
        risk=TaskRisk.ORDINARY,
        required_capabilities=frozenset(),
        contributors=(),
        prior_failures=(),
        escalation_authorized=False,
        retry_context=RetryContext({}, 0, 0),
    )


@pytest.mark.parametrize("profile", (None, *PROFILES))
def test_all_committed_base_and_profile_files_pass_complete_validation(profile):
    loaded = load_configuration(
        BASE, profile_name=profile, environment={}, runtime_override_path=None
    )
    assert validate_cross_catalog(loaded.config) == ()


def test_cross_reference_errors_have_stable_codes_paths_and_complete_order():
    config = _config()
    model = replace(config.models["mock_model_a"], provider="missing_provider")
    config = _replace_model(config, "mock_model_a", model)
    concurrency = replace(
        config.runtime.concurrency,
        per_engine={**config.runtime.concurrency.per_engine, "missing_engine": 1},
    )
    config = replace(config, runtime=replace(config.runtime, concurrency=concurrency))
    first = validate_cross_catalog(config)
    second = validate_cross_catalog(config)
    assert first == second
    assert [(item.path, item.code, item.message) for item in first] == sorted(
        (item.path, item.code, item.message) for item in first
    )
    assert ("$.models.mock_model_a.provider", "CFG_MODEL_PROVIDER") in {
        (item.path, item.code) for item in first
    }
    assert (
        "$.runtime.concurrency.per_engine.missing_engine",
        "CFG_CONCURRENCY_REFERENCE",
    ) in {(item.path, item.code) for item in first}


def test_loader_retains_complete_cross_catalog_error_set(tmp_path):
    raw = load_yaml_primitives(BASE)
    raw["models"]["mock_model_a"]["provider"] = "missing_provider"
    raw["runtime"]["concurrency"]["per_engine"]["missing_engine"] = 1
    path = tmp_path / "control-plane.yaml"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_configuration(path, environment={}, runtime_override_path=None)
    assert len(caught.value.errors) >= 2
    assert caught.value.code == caught.value.errors[0].code
    assert caught.value.path == caught.value.errors[0].path


def test_candidate_order_duplicate_is_reported_without_using_mapping_order():
    config = _config()
    role = config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    selection = replace(
        role.selection,
        candidate_order=("mock_implementation", "mock_implementation"),
    )
    config = _replace_role(
        config,
        LogicalRole.IMPLEMENTATION_WORKER,
        replace(role, selection=selection),
    )
    errors = validate_cross_catalog(config)
    assert (
        "$.roles.implementation_worker.selection.candidate_order",
        "CFG_CANDIDATE_ORDER_DUPLICATE",
    ) in {(item.path, item.code) for item in errors}


def test_active_candidate_catalog_and_compatibility_errors_are_collected():
    config = _config()
    role = config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    candidate = replace(
        role.candidates["mock_implementation"],
        engine="missing_engine",
        model="missing_model",
    )
    config = _replace_role(
        config,
        LogicalRole.IMPLEMENTATION_WORKER,
        replace(role, candidates={"mock_implementation": candidate}),
    )
    errors = validate_cross_catalog(config)
    assert {
        "CFG_CANDIDATE_ENGINE",
        "CFG_CANDIDATE_MODEL",
    }.issubset({item.code for item in errors})


def test_committed_capability_risk_and_timeout_satisfiability_are_validated():
    config = _config()
    role = config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    candidate = replace(
        role.candidates["mock_implementation"],
        allowed_risks=frozenset({TaskRisk.HIGH_RISK}),
        timeout_seconds=config.runtime.limits.provider_timeout_seconds_max + 1,
    )
    model = config.models["mock_model_b"]
    capabilities = model.capabilities - {Capability.BACKEND_STANDARD}
    config = _replace_model(config, "mock_model_b", replace(model, capabilities=capabilities))
    config = _replace_role(
        config,
        LogicalRole.IMPLEMENTATION_WORKER,
        replace(role, candidates={"mock_implementation": candidate}),
    )
    codes = {item.code for item in validate_cross_catalog(config)}
    assert {"CFG_CAPABILITY_MISMATCH", "CFG_RISK_MISMATCH", "CFG_TIMEOUT_BOUND"}.issubset(codes)


def test_required_reviewer_needs_potentially_independent_committed_route():
    config = _config("mock_a")
    role = config.roles[LogicalRole.STANDARD_REVIEWER]
    candidate = replace(role.candidates["mock_reviewer"], model="mock_model_b")
    config = _replace_role(
        config,
        LogicalRole.STANDARD_REVIEWER,
        replace(role, candidates={"mock_reviewer": candidate}),
    )
    assert "CFG_REVIEW_NO_INDEPENDENT_ROUTE" in {
        item.code for item in validate_cross_catalog(config)
    }


def test_required_startup_role_cannot_rely_only_on_escalation_activation():
    config = _config()
    role = config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    candidate = replace(
        role.candidates["mock_implementation"],
        activation=CandidateActivation.ESCALATION_ONLY,
    )
    config = _replace_role(
        config,
        LogicalRole.IMPLEMENTATION_WORKER,
        replace(role, candidates={"mock_implementation": candidate}),
    )
    assert "CFG_ROLE_NO_CANDIDATE" in {
        item.code for item in validate_cross_catalog(config)
    }


def test_unused_optional_real_providers_and_adapters_are_excluded_from_mock_plan():
    plan = build_preflight_plan(_config())
    assert plan.adapters == ("deterministic_mock_v1",)
    assert plan.engines == ("mock_local",)
    assert {route.provider_alias for route in plan.provider_routes} == {
        "mock_a_provider",
        "mock_b_provider",
        "mock_c_provider",
    }
    encoded = json.dumps(to_primitive(plan), sort_keys=True)
    for unused in (
        "openai_primary",
        "anthropic_primary",
        "deepseek_primary",
        "codex_cli_v1",
        "claude_code_v1",
        "opencode_v1",
        "direct_api_future_v1",
    ):
        assert unused not in encoded


def test_inactive_candidate_is_inert_and_excluded_from_preflight_plan():
    config = _config()
    for logical_role, role in tuple(config.roles.items()):
        if logical_role is not LogicalRole.PARENT_ORCHESTRATOR:
            config = _replace_role(config, logical_role, replace(role, enabled=False))
    parent = config.roles[LogicalRole.PARENT_ORCHESTRATOR]
    candidates = dict(parent.candidates)
    candidates["inert_candidate"] = replace(
        candidates["mock_parent"], model="mock_model_c"
    )
    config = _replace_role(config, LogicalRole.PARENT_ORCHESTRATOR, replace(parent, candidates=candidates))
    plan = build_preflight_plan(config)
    assert [route.provider_alias for route in plan.provider_routes] == ["mock_a_provider"]


def test_disabled_provider_is_excluded_from_preflight_plan():
    config = _config()
    provider = replace(config.providers["mock_a_provider"], enabled=False)
    config = _replace_provider(config, "mock_a_provider", provider)
    plan = build_preflight_plan(config)
    assert "mock_a_provider" not in {route.provider_alias for route in plan.provider_routes}


def test_preflight_plan_order_is_deterministic_and_required_roles_are_exact():
    config = _config()
    first = build_preflight_plan(config)
    second = build_preflight_plan(config)
    assert first == second
    assert first.required_startup_roles == (
        LogicalRole.IMPLEMENTATION_WORKER,
        LogicalRole.STANDARD_REVIEWER,
    )
    assert tuple(route.provider_alias for route in first.provider_routes) == tuple(
        sorted(route.provider_alias for route in first.provider_routes)
    )


def test_absent_mock_adapter_produces_stable_required_readiness_failure():
    config = _config()
    availability = build_ready_availability_view(config, MOCK_ADAPTERS)
    report = validate_operational_readiness(
        config,
        replace(availability, adapters={}),
        AdapterCapabilityView(frozenset()),
    )
    assert report.ready is False
    assert [item.code for item in report.errors] == [
        "CFG_READINESS_ROLE_UNAVAILABLE",
        "CFG_READINESS_ROLE_UNAVAILABLE",
    ]
    required = [role for role in report.roles if role.required_at_startup]
    assert all(
        RoutingReasonCode.ADAPTER_UNAVAILABLE
        in role.candidate_evaluation[0].reason_codes
        for role in required
    )


def test_required_startup_route_failure_does_not_hide_other_role_readiness():
    config = _config()
    availability = build_ready_availability_view(config, MOCK_ADAPTERS)
    providers = dict(availability.providers)
    providers["mock_b_provider"] = replace(
        providers["mock_b_provider"], status=AvailabilityStatus.UNAVAILABLE
    )
    report = validate_operational_readiness(
        config, replace(availability, providers=providers), MOCK_ADAPTERS
    )
    by_role = {item.logical_role: item for item in report.roles}
    assert report.ready is False
    assert by_role[LogicalRole.IMPLEMENTATION_WORKER].available is False
    assert by_role[LogicalRole.STANDARD_REVIEWER].available is True


def test_non_required_role_unavailability_does_not_fail_unrelated_required_roles():
    config = _config()
    availability = build_ready_availability_view(config, MOCK_ADAPTERS)
    providers = dict(availability.providers)
    providers["mock_a_provider"] = replace(
        providers["mock_a_provider"], status=AvailabilityStatus.UNAVAILABLE
    )
    report = validate_operational_readiness(
        config, replace(availability, providers=providers), MOCK_ADAPTERS
    )
    by_role = {item.logical_role: item for item in report.roles}
    assert report.ready is True
    assert by_role[LogicalRole.PARENT_ORCHESTRATOR].available is False
    assert by_role[LogicalRole.IMPLEMENTATION_WORKER].available is True
    assert by_role[LogicalRole.STANDARD_REVIEWER].available is True


def test_credential_reference_names_may_be_planned_but_values_are_never_read_or_exposed(caplog):
    fake_values = {
        "OPENAI_API_KEY": "FAKE_OPENAI_SECRET",
        "ANTHROPIC_API_KEY": "FAKE_ANTHROPIC_SECRET",
        "DEEPSEEK_API_KEY": "FAKE_DEEPSEEK_SECRET",
        "UNRELATED_SECRET": "UNRELATED_SECRET_VALUE",
    }
    loaded = load_configuration(
        BASE,
        profile_name="deepseek_economy",
        environment=fake_values,
        runtime_override_path=None,
    )
    config = loaded.config
    plan = build_preflight_plan(config)
    assert "DEEPSEEK_API_KEY" in {
        name for route in plan.provider_routes for name in route.credential_env_refs
    }

    mock_config = _config()
    availability = build_ready_availability_view(mock_config, MOCK_ADAPTERS)
    request = _request()
    result = resolve_execution_target(
        mock_config, request, availability, MOCK_ADAPTERS
    )
    validation_errors = validate_cross_catalog(config)
    readiness = validate_operational_readiness(
        mock_config, availability, MOCK_ADAPTERS
    )
    serialized = json.dumps(
        to_primitive(
            {
                "loaded": loaded,
                "request": request,
                "result": result,
                "validation_errors": validation_errors,
                "plan": plan,
                "readiness": readiness,
            }
        ),
        sort_keys=True,
    )
    for secret in fake_values.values():
        assert secret not in serialized
        assert secret not in caplog.text


def test_planning_and_readiness_never_construct_registry_or_invoke_provider(monkeypatch):
    import providers.registry
    from providers.mock import DeterministicMockProvider

    def forbidden(*args, **kwargs):
        raise AssertionError("provider construction or invocation is forbidden")

    monkeypatch.setattr(providers.registry.ProviderRegistry, "__init__", forbidden)
    monkeypatch.setattr(DeterministicMockProvider, "invoke_raw", forbidden)
    config = _config()
    availability = build_ready_availability_view(config, MOCK_ADAPTERS)
    assert build_preflight_plan(config).adapters == ("deterministic_mock_v1",)
    assert validate_operational_readiness(config, availability, MOCK_ADAPTERS).ready is True
