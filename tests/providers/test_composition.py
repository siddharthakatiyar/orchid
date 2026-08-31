from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from config import (
    AdapterCapabilityView,
    ExecutionRoutingRequest,
    LifecycleRole,
    RetryContext,
    RouteExhaustedDecision,
    build_ready_availability_view,
    build_resolved_control_plane_config,
    load_configuration,
    resolve_execution_target,
)
from config.schema import LogicalRole, TaskRisk
from contracts import (
    AdapterIdentity,
    NormalizedOutcome,
    WorkerInput,
    WorkerOutput,
)
from providers import (
    AdapterArtifact,
    AdapterStatus,
    CompositionError,
    DeterministicMockProvider,
    PreflightResult,
    ProviderRegistry,
    RawAdapterOutcome,
    build_mock_composition,
    deterministic_mock_factory,
    invoke_selected_target,
)


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "config" / "control-plane.yaml"
ADAPTERS = AdapterCapabilityView(frozenset({"deterministic_mock_v1"}))
PLANS = {
    "mock_a_provider": {"summary": "Explicit mock A plan."},
    "mock_b_provider": {"summary": "Explicit mock B plan."},
    "mock_c_provider": {"summary": "Explicit mock C plan."},
}
SECRETS = (
    "FAKE_OPENAI_SECRET",
    "FAKE_ANTHROPIC_SECRET",
    "FAKE_DEEPSEEK_SECRET",
    "UNRELATED_SECRET",
)


def _loaded(profile="mock_a", environment=None):
    return load_configuration(
        BASE,
        profile_name=profile,
        environment={} if environment is None else environment,
        runtime_override_path=None,
    )


def _resolved(profile="mock_a", config=None):
    loaded = _loaded(profile)
    if config is not None:
        loaded = replace(loaded, config=config)
    return build_resolved_control_plane_config(
        loaded, reload_generation=1, repository_root=ROOT
    )


def _request(role=LogicalRole.IMPLEMENTATION_WORKER, contributors=()):
    return ExecutionRoutingRequest(
        routing_request_version=1,
        execution_id=f"exec-{role.value}",
        project_id="truth-slice-demo",
        logical_role=role,
        lifecycle_role=(
            LifecycleRole.REVIEW
            if role in {LogicalRole.STANDARD_REVIEWER, LogicalRole.CRITICAL_REVIEWER}
            else LifecycleRole.IMPLEMENT
        ),
        risk=TaskRisk.ORDINARY,
        required_capabilities=frozenset(),
        contributors=tuple(contributors),
        prior_failures=(),
        escalation_authorized=False,
        retry_context=RetryContext({}, 0, 0),
    )


def _selected(resolved, role=LogicalRole.IMPLEMENTATION_WORKER, contributors=()):
    availability = build_ready_availability_view(resolved.config, ADAPTERS)
    return resolve_execution_target(
        resolved.config, _request(role, contributors), availability, ADAPTERS
    )


def _composition(profile="mock_a", **kwargs):
    resolved = kwargs.pop("resolved", _resolved(profile))
    return build_mock_composition(
        resolved,
        adapter_factories=kwargs.pop(
            "adapter_factories", {"deterministic_mock_v1": deterministic_mock_factory}
        ),
        mock_plans=kwargs.pop("mock_plans", PLANS),
        **kwargs,
    )


def _worker(tmp_path, *, role="implement", candidate_sha=None):
    return WorkerInput(
        execution_id=f"worker-{role}",
        task={"contract_version": "1", "task_id": "CP-composition"},
        repository_path=tmp_path,
        worktree_path=tmp_path,
        context_packet={"purpose": "provider-neutral fixture"},
        permitted_tools=(),
        timeout_seconds=1,
        maximum_attempts=1,
        role=role,
        input_sha="a" * 40,
        candidate_sha=candidate_sha,
    )


@pytest.mark.parametrize(
    ("profile", "implementation", "reviewer"),
    [
        ("mock_a", ("mock_b_provider", "mock_group_b", "mock_model_b", "mock-b"), ("mock_c_provider", "mock_group_c", "mock_model_c", "mock-c")),
        ("mock_b", ("mock_a_provider", "mock_group_a", "mock_model_a", "mock-a"), ("mock_b_provider", "mock_group_b", "mock_model_b", "mock-b")),
    ],
)
def test_mock_profiles_compose_exact_selected_provider_independence_and_model(
    profile, implementation, reviewer
):
    resolved = _resolved(profile)
    composition = _composition(resolved=resolved)
    selected_impl = _selected(resolved)
    selected_review = _selected(resolved, LogicalRole.STANDARD_REVIEWER)
    assert composition.registry.names() == (
        "mock_a_provider",
        "mock_b_provider",
        "mock_c_provider",
    )
    assert (
        selected_impl.provider_alias,
        selected_impl.independence_group,
        selected_impl.model_alias,
        selected_impl.native_model_id,
    ) == implementation
    assert (
        selected_review.provider_alias,
        selected_review.independence_group,
        selected_review.model_alias,
        selected_review.native_model_id,
    ) == reviewer


def test_each_provider_is_constructed_once_in_deterministic_order():
    calls = []

    def factory(identity, plan):
        calls.append((identity.provider_alias, identity.model_alias, plan["summary"]))
        return deterministic_mock_factory(identity, plan)

    composition = _composition(
        adapter_factories={"deterministic_mock_v1": factory},
        mock_plans=dict(reversed(tuple(PLANS.items()))),
    )
    assert [call[0] for call in calls] == [
        "mock_a_provider",
        "mock_b_provider",
        "mock_c_provider",
    ]
    assert len(composition.active_routes) == 8


def test_unknown_required_adapter_fails_without_factory_order_fallback():
    loaded = _loaded()
    engines = dict(loaded.config.engines)
    engines["mock_local"] = replace(
        engines["mock_local"], adapter="unknown_mock_v1"
    )
    resolved = _resolved(config=replace(loaded.config, engines=engines))
    with pytest.raises(CompositionError) as error:
        _composition(resolved=resolved)
    assert error.value.code == "COMPOSITION_ADAPTER_UNKNOWN"


def test_missing_required_mock_plan_fails_explicitly_without_inventing_success():
    plans = dict(PLANS)
    del plans["mock_b_provider"]
    with pytest.raises(CompositionError) as error:
        _composition(mock_plans=plans)
    assert error.value.code == "COMPOSITION_MOCK_PLAN_MISSING"
    assert "mock_b_provider" in error.value.path


def test_inactive_candidate_and_unused_real_adapter_never_construct():
    loaded = _loaded()
    role = loaded.config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    inactive = replace(
        role.candidates["mock_implementation"],
        engine="codex_cli",
        model="openai_general",
    )
    candidates = dict(role.candidates)
    candidates["inactive_real"] = inactive
    roles = dict(loaded.config.roles)
    roles[LogicalRole.IMPLEMENTATION_WORKER] = replace(role, candidates=candidates)
    config = replace(loaded.config, roles=roles)
    calls = []

    def mock_factory(identity, plan):
        calls.append(identity.adapter_alias)
        return deterministic_mock_factory(identity, plan)

    composition = _composition(
        resolved=_resolved(config=config),
        adapter_factories={"deterministic_mock_v1": mock_factory},
    )
    assert calls == ["deterministic_mock_v1"] * 3
    assert "codex_cli_v1" not in calls
    assert composition.registry.get("openai_primary") is None


def test_disabled_real_providers_and_missing_optional_real_factories_do_not_affect_mock():
    composition = _composition(
        adapter_factories={"deterministic_mock_v1": deterministic_mock_factory}
    )
    assert composition.registry.names() == (
        "mock_a_provider",
        "mock_b_provider",
        "mock_c_provider",
    )
    assert composition.registry.get("openai_primary") is None
    assert composition.registry.get("anthropic_primary") is None
    assert composition.registry.get("deepseek_primary") is None


def test_registry_and_factory_mapping_order_have_no_effect():
    first = _composition(
        adapter_factories={
            "unused_last": lambda identity, plan: None,
            "deterministic_mock_v1": deterministic_mock_factory,
        }
    )
    second = _composition(
        adapter_factories={
            "deterministic_mock_v1": deterministic_mock_factory,
            "unused_first": lambda identity, plan: None,
        }
    )
    assert first.registry.names() == second.registry.names()
    assert dict(first.adapter_identities) == dict(second.adapter_identities)
    assert dict(first.active_routes) == dict(second.active_routes)


def test_same_independence_group_reviewer_remains_rejected():
    loaded = _loaded()
    implementation = _selected(_resolved())
    from config import ContributorIdentity

    contributor = ContributorIdentity.from_selected_target("cfgsnap-v1-" + "1" * 64, implementation)
    reviewer_role = loaded.config.roles[LogicalRole.STANDARD_REVIEWER]
    reviewer_candidate = reviewer_role.candidates["mock_reviewer"]
    candidates = dict(reviewer_role.candidates)
    candidates["mock_reviewer"] = replace(reviewer_candidate, model="mock_model_b")
    roles = dict(loaded.config.roles)
    roles[LogicalRole.STANDARD_REVIEWER] = replace(reviewer_role, candidates=candidates)
    config = replace(loaded.config, roles=roles)
    availability = build_ready_availability_view(config, ADAPTERS)
    result = resolve_execution_target(
        config,
        _request(LogicalRole.STANDARD_REVIEWER, (contributor,)),
        availability,
        ADAPTERS,
    )
    assert isinstance(result, RouteExhaustedDecision)
    assert "independence_conflict" in {
        reason.value
        for evaluation in result.candidate_evaluation
        for reason in evaluation.reason_codes
    }


class _ConfiguredIdentityAdapter:
    def __init__(self, configured, *, raises=False, capture=None):
        self.configured = configured
        self.raises = raises
        self.capture = capture

    def identity(self):
        return AdapterIdentity(
            self.configured.provider_alias,
            self.configured.independence_group,
            "test/v1",
            frozenset({"cheap"}),
            {"cheap": self.configured.native_model_id},
        )

    def preflight(self):
        return PreflightResult("ready")

    def invoke_raw(self, request, cancellation):
        if self.capture is not None:
            self.capture.append(request)
        if self.raises:
            raise RuntimeError("secret-free fixture failure")
        output = WorkerOutput(
            execution_id=request.worker.execution_id,
            task_id=request.worker.task_id,
            role=request.worker.role,
            status="completed",
            summary="configured composition fixture",
            input_sha=request.worker.input_sha,
            head_sha=request.worker.candidate_sha or "b" * 40,
            commit_shas=() if request.worker.role == "review" else ("b" * 40,),
            findings=(),
        )
        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        request.output_path.write_text(json.dumps(output.to_dict()), encoding="utf-8")
        return RawAdapterOutcome(
            AdapterStatus.COMPLETED,
            "2026-08-31T00:00:00Z",
            "2026-08-31T00:00:01Z",
            exit_code=0,
            structured_output_artifact=AdapterArtifact(request.output_path),
        )


def test_gateway_result_identity_cannot_override_selected_configuration(tmp_path):
    captured = []

    def factory(configured, plan):
        return _ConfiguredIdentityAdapter(configured, capture=captured)

    resolved = _resolved()
    composition = _composition(
        resolved=resolved,
        adapter_factories={"deterministic_mock_v1": factory},
    )
    selected = _selected(resolved)
    worker = _worker(tmp_path)
    result = invoke_selected_target(
        composition,
        selected,
        worker,
        invocation_id="invoke-composition",
    )
    assert result.outcome is NormalizedOutcome.SUCCESS
    assert result.audit.provider == selected.provider_alias
    assert result.audit.provider_org == selected.independence_group
    assert result.audit.model == selected.native_model_id
    assert captured[0].provider_name == selected.provider_alias
    assert captured[0].model_class == "cheap"
    assert captured[0].worker.task == worker.task
    assert captured[0].worker.context_packet == worker.context_packet
    assert selected.native_model_id not in str(worker)
    assert selected.model_alias not in str(worker)


def test_gateway_exception_becomes_uncertain_without_native_exception_leak(tmp_path):
    composition = _composition(
        adapter_factories={
            "deterministic_mock_v1": lambda configured, plan: _ConfiguredIdentityAdapter(
                configured, raises=True
            )
        }
    )
    result = invoke_selected_target(
        composition,
        _selected(_resolved()),
        _worker(tmp_path),
        invocation_id="invoke-failure",
    )
    assert result.outcome is NormalizedOutcome.NEEDS_HUMAN
    assert result.failure_reason == "adapter_invocation_error"
    assert "RuntimeError" not in result.failure_reason


def test_factory_identity_disagreement_fails_before_invocation():
    def bad_factory(configured, plan):
        return DeterministicMockProvider(
            name=configured.provider_alias,
            provider_org="forged_group",
            model=configured.native_model_id,
            plan=plan,
        )

    with pytest.raises(CompositionError) as error:
        _composition(adapter_factories={"deterministic_mock_v1": bad_factory})
    assert error.value.code == "COMPOSITION_IDENTITY_MISMATCH"


def test_malformed_factory_identity_is_normalized_without_native_exception():
    class MalformedAdapter:
        def identity(self):
            return None

        def preflight(self):
            return PreflightResult("ready")

        def invoke_raw(self, request, cancellation):  # pragma: no cover - build must refuse it
            raise AssertionError("malformed adapter must not be invoked")

    with pytest.raises(CompositionError) as error:
        _composition(
            adapter_factories={
                "deterministic_mock_v1": lambda configured, plan: MalformedAdapter()
            }
        )
    assert error.value.code == "COMPOSITION_FACTORY_ERROR"
    assert "AttributeError" not in str(error.value)


def test_selected_target_must_exactly_match_composed_identity(tmp_path):
    resolved = _resolved()
    selected = _selected(resolved)
    forged = replace(selected, independence_group="forged_group")
    with pytest.raises(CompositionError) as error:
        invoke_selected_target(
            _composition(resolved=resolved),
            forged,
            _worker(tmp_path),
            invocation_id="invoke-forged-target",
        )
    assert error.value.code == "COMPOSITION_SELECTED_TARGET_MISMATCH"


def test_existing_registry_apis_remain_backward_compatible():
    registry = ProviderRegistry()
    adapter = DeterministicMockProvider()
    registry.register("legacy-mock", adapter)
    assert registry.get("legacy-mock") is adapter
    assert registry.get("missing") is None
    assert registry.names() == ("legacy-mock",)


def test_ambient_credentials_are_never_read_or_exposed_in_diagnostics():
    class GuardedEnvironment(dict):
        def get(self, key, default=None):
            if key in self and key != "ORCHID_CONFIG_PROFILE":
                raise AssertionError(f"credential access forbidden: {key}")
            return super().get(key, default)

        def __getitem__(self, key):
            if key in self:
                raise AssertionError(f"credential access forbidden: {key}")
            return super().__getitem__(key)

    environment = GuardedEnvironment({secret: f"value-{secret}" for secret in SECRETS})
    loaded = _loaded(environment=environment)
    resolved = build_resolved_control_plane_config(loaded, reload_generation=0)
    composition = _composition(resolved=resolved)
    encoded = str((composition.registry.names(), dict(composition.active_routes)))
    for secret in SECRETS:
        assert secret not in encoded

    with pytest.raises(CompositionError) as error:
        build_mock_composition(
            resolved,
            adapter_factories={},
            mock_plans=PLANS,
        )
    for secret in SECRETS:
        assert secret not in str(error.value)
