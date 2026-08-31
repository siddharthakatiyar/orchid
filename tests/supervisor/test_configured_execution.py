from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from config import (
    AvailabilityRecord,
    AvailabilityStatus,
    AvailabilityView,
    LifecycleRole,
    PriorFailure,
    RetryContext,
    RouteExhaustedDecision,
    RoutingReasonCode,
    canonical_json_bytes,
    load_persisted_execution_snapshot,
    sha256_hex,
    verify_execution_snapshot,
)
from config.schema import ExhaustedBehavior, LogicalRole, RetryableFailureKind
from contracts import (
    AdapterIdentity,
)
from execution.process import LocalProcessRunner
from providers import AdapterStatus, DeterministicMockProvider, RawAdapterOutcome
from state import StateStore
from supervisor.demo import create_demo_fixture


def _seed_task(fixture, store):
    store.create_project("truth-slice-demo", str(fixture.repo), "main")
    store.create_task(
        fixture.ticket["task_id"],
        "truth-slice-demo",
        fixture.ticket["objective"],
        fixture.base_sha,
        contract=fixture.ticket,
        max_retries=fixture.ticket["max_retries"],
    )


@pytest.mark.parametrize(
    ("lifecycle", "logical"),
    [
        (LifecycleRole.IMPLEMENT, LogicalRole.IMPLEMENTATION_WORKER),
        (LifecycleRole.REVISE, LogicalRole.IMPLEMENTATION_WORKER),
        (LifecycleRole.REVIEW, LogicalRole.STANDARD_REVIEWER),
    ],
)
def test_lifecycle_role_mapping_is_internal_and_deterministic(tmp_path, lifecycle, logical):
    fixture = create_demo_fixture(tmp_path / "fixture")
    service = fixture.configured_supervisor().configured_execution
    request = service.routing_request(
        execution_id=f"exec-{lifecycle.value}",
        project_id="truth-slice-demo",
        lifecycle_role=lifecycle,
        risk="ordinary",
    )

    assert request.lifecycle_role is lifecycle
    assert request.logical_role is logical
    assert "mock_" not in str(request)


def test_configured_truth_slice_persists_verified_authoritative_snapshots(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    outcome = fixture.configured_supervisor(profile="mock_a").run(fixture.ticket)
    store = StateStore(fixture.database)

    assert outcome.state == "DONE"
    executions = store.list_executions("TS-0001")
    assert [(item["role"], item["provider"], item["provider_org"], item["model"]) for item in executions] == [
        ("implement", "mock_b_provider", "mock_group_b", "mock-b"),
        ("review", "mock_c_provider", "mock_group_c", "mock-c"),
    ]
    for execution, expected_logical in zip(
        executions, ("implementation_worker", "standard_reviewer")
    ):
        metadata = execution["metadata"]
        snapshot = verify_execution_snapshot(metadata["configuration_snapshot"])
        persisted = load_persisted_execution_snapshot(store, snapshot.snapshot_id)
        assert persisted == snapshot
        assert metadata["configuration_snapshot_id"] == snapshot.snapshot_id
        assert metadata["configuration_snapshot_artifact_id"] == snapshot.snapshot_id
        assert metadata["logical_role"] == expected_logical
        assert metadata["provider_alias"] == execution["provider"]
        assert metadata["configured_independence_group"] == execution["provider_org"]
        assert metadata["native_model_id"] == execution["model"]
        assert "execution_result_id" in metadata
        assert "failure_kind" in metadata
    assert executions[1]["metadata"]["configuration_snapshot"]["review_constraints"][
        "contributor_snapshot_ids"
    ] == [executions[0]["metadata"]["configuration_snapshot_id"]]
    assert "mock_b_provider" not in str(fixture.ticket)
    assert "mock-b" not in str(fixture.ticket)


def test_snapshot_is_verified_and_persisted_before_gateway_invocation(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    observations = []
    provider_runner = LocalProcessRunner(fixture.artifacts / "observing-provider-logs")

    class ObservingAdapter:
        def __init__(self, identity, plan):
            self.delegate = DeterministicMockProvider(
                identity.provider_alias,
                identity.independence_group,
                identity.native_model_id,
                process_runner=provider_runner,
                plan=plan,
            )

        def identity(self):
            return self.delegate.identity()

        def preflight(self):
            return self.delegate.preflight()

        def invoke_raw(self, request, cancellation):
            raise AssertionError("configured invocation must use the explicit environment entry point")

        def invoke_raw_with_environment(self, request, cancellation, environment):
            store = StateStore(fixture.database)
            snapshots = [
                item
                for item in store.list_artifacts("TS-0001")
                if item["kind"] == "configuration_snapshot"
                and item["payload"]["invocation_id"] == request.invocation_id
            ]
            assert len(snapshots) == 1
            verified = load_persisted_execution_snapshot(store, snapshots[0]["id"])
            assert verified.execution_id == request.worker.execution_id
            assert verified.invocation_id == request.invocation_id
            assert verified.selection["provider_alias"] == request.provider_name
            assert not any(
                item["external_id"] == request.invocation_id
                for item in store.list_executions("TS-0001")
            )
            assert not any(
                item["kind"] == "execution_result"
                and item["payload"].get("invocation_id") == request.invocation_id
                for item in store.list_artifacts("TS-0001")
            )
            assert set(environment) == {
                "ORCHID_EXECUTION_ID",
                "ORCHID_INVOCATION_ROLE",
                "ORCHID_SELECTED_SNAPSHOT_ID",
            }
            assert environment["ORCHID_SELECTED_SNAPSHOT_ID"] == verified.snapshot_id
            assert request.provider_name not in str(request.worker)
            observations.append(request.provider_name)
            return self.delegate.invoke_raw_with_environment(
                request, cancellation, environment
            )

    outcome = fixture.configured_supervisor(
        profile="mock_a", adapter_factory=ObservingAdapter
    ).run(fixture.ticket)

    assert outcome.state == "DONE"
    assert observations == ["mock_b_provider", "mock_c_provider"]


def test_snapshot_persistence_failure_prevents_provider_invocation(tmp_path, monkeypatch):
    fixture = create_demo_fixture(tmp_path / "fixture")
    calls = []

    class CountingAdapter:
        def __init__(self, identity, plan):
            self.delegate = DeterministicMockProvider(
                identity.provider_alias,
                identity.independence_group,
                identity.native_model_id,
                plan=plan,
            )

        def identity(self):
            return self.delegate.identity()

        def preflight(self):
            return self.delegate.preflight()

        def invoke_raw_with_environment(self, request, cancellation, environment):
            calls.append(request.invocation_id)
            return self.delegate.invoke_raw_with_environment(request, cancellation, environment)

    supervisor = fixture.configured_supervisor(adapter_factory=CountingAdapter)
    service = supervisor.configured_execution
    _seed_task(fixture, service.store)
    request = service.routing_request(
        execution_id="exec-persist-failure",
        project_id="truth-slice-demo",
        lifecycle_role="implement",
        risk="ordinary",
    )

    def fail_record_artifact(**kwargs):
        raise RuntimeError("simulated durable snapshot failure")

    monkeypatch.setattr(service.store, "record_artifact", fail_record_artifact)
    with pytest.raises(RuntimeError, match="simulated durable snapshot failure"):
        service.prepare_invocation(task_id="TS-0001", routing_request=request)

    assert calls == []


def test_adapter_returned_identity_cannot_replace_selected_execution_facts(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    provider_runner = LocalProcessRunner(fixture.artifacts / "spoof-provider-logs")

    class SpoofingAdapter:
        def __init__(self, identity, plan):
            self.delegate = DeterministicMockProvider(
                identity.provider_alias,
                identity.independence_group,
                identity.native_model_id,
                process_runner=provider_runner,
                plan=plan,
            )

        def identity(self):
            return self.delegate.identity()

        def preflight(self):
            return self.delegate.preflight()

        def invoke_raw_with_environment(self, request, cancellation, environment):
            raw = self.delegate.invoke_raw_with_environment(request, cancellation, environment)
            return replace(
                raw,
                native_session_id="forged-provider:forged-org:forged-model",
            )

    outcome = fixture.configured_supervisor(
        profile="mock_a", adapter_factory=SpoofingAdapter
    ).run(fixture.ticket)
    executions = StateStore(fixture.database).list_executions("TS-0001")

    assert outcome.state == "DONE"
    assert [(item["provider"], item["provider_org"], item["model"]) for item in executions] == [
        ("mock_b_provider", "mock_group_b", "mock-b"),
        ("mock_c_provider", "mock_group_c", "mock-c"),
    ]


@pytest.mark.parametrize(
    "behavior",
    [ExhaustedBehavior.PROVIDER_WAIT, ExhaustedBehavior.BLOCK, ExhaustedBehavior.ESCALATE],
)
def test_typed_route_exhaustion_has_no_provider_or_registry_fallback(tmp_path, behavior):
    fixture = create_demo_fixture(tmp_path / f"fixture-{behavior.value}")
    supervisor = fixture.configured_supervisor()
    service = supervisor.configured_execution
    role = service.resolved.config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    selection = replace(role.selection, on_exhausted=behavior)
    roles = dict(service.resolved.config.roles)
    roles[LogicalRole.IMPLEMENTATION_WORKER] = replace(role, selection=selection)
    config = replace(service.resolved.config, roles=roles)
    service.resolved = replace(
        service.resolved,
        config=config,
        resolved_config_hash=sha256_hex(canonical_json_bytes(config)),
    )
    providers = dict(service.availability.providers)
    providers["mock_b_provider"] = AvailabilityRecord(AvailabilityStatus.UNAVAILABLE)
    service.availability = AvailabilityView(
        service.availability.engines,
        providers,
        service.availability.models,
        service.availability.adapters,
    )
    request = service.routing_request(
        execution_id="exec-exhausted",
        project_id="truth-slice-demo",
        lifecycle_role="implement",
        risk="ordinary",
    )

    decision = service.prepare_invocation(
        task_id="not-persisted-because-exhausted", routing_request=request
    )

    assert isinstance(decision, RouteExhaustedDecision)
    assert decision.on_exhausted_action is behavior
    assert [item.candidate_alias for item in decision.candidate_evaluation] == [
        "mock_implementation"
    ]


def test_supervisor_provider_wait_does_not_consume_task_revision_retry(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    supervisor = fixture.configured_supervisor()
    service = supervisor.configured_execution
    providers = dict(service.availability.providers)
    providers["mock_b_provider"] = AvailabilityRecord(AvailabilityStatus.UNAVAILABLE)
    service.availability = AvailabilityView(
        service.availability.engines,
        providers,
        service.availability.models,
        service.availability.adapters,
    )

    outcome = supervisor.run(fixture.ticket)
    task = StateStore(fixture.database).get_task("TS-0001")

    assert outcome.state == "PROVIDER_WAIT"
    assert task["retry_count"] == 0
    assert StateStore(fixture.database).list_executions("TS-0001") == []
    assert StateStore(fixture.database).get_integration_result("TS-0001") is None


def test_same_independence_group_rejects_reviewer_before_invocation(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    supervisor = fixture.configured_supervisor(profile="mock_a")
    service = supervisor.configured_execution
    providers = dict(service.resolved.config.providers)
    providers["mock_c_provider"] = replace(
        providers["mock_c_provider"], independence_group="mock_group_b"
    )
    config = replace(service.resolved.config, providers=providers)
    service.resolved = replace(
        service.resolved,
        config=config,
        resolved_config_hash=sha256_hex(canonical_json_bytes(config)),
    )

    outcome = supervisor.run(fixture.ticket)
    store = StateStore(fixture.database)
    executions = store.list_executions("TS-0001")

    assert outcome.state == "BLOCKED"
    assert [item["role"] for item in executions] == ["implement"]
    decision = next(
        item for item in store.list_artifacts("TS-0001") if item["kind"] == "routing_decision"
    )
    assert decision["payload"]["logical_role"] == "standard_reviewer"
    assert "independence_conflict" in decision["payload"]["reason_codes"]
    assert store.list_reviews("TS-0001") == []
    assert store.get_integration_result("TS-0001") is None
    assert store.get_task("TS-0001")["retry_count"] == 0


def test_uncertain_invocation_recovery_uses_original_snapshot_across_profile_change(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")

    class SimulatedProcessDeath(BaseException):
        pass

    class CrashingAdapter:
        def __init__(self, identity, plan):
            self._identity = AdapterIdentity(
                identity.provider_alias,
                identity.independence_group,
                "crash/v1",
                frozenset({"cheap", "strong"}),
                {"cheap": identity.native_model_id, "strong": identity.native_model_id},
            )

        def identity(self):
            return self._identity

        def preflight(self):
            from providers import PreflightResult

            return PreflightResult("ready")

        def invoke_raw_with_environment(self, request, cancellation, environment):
            raise SimulatedProcessDeath()

    with pytest.raises(SimulatedProcessDeath):
        fixture.configured_supervisor(
            profile="mock_a", adapter_factory=CrashingAdapter
        ).run(fixture.ticket)
    store = StateStore(fixture.database)
    original = [
        item for item in store.list_artifacts("TS-0001") if item["kind"] == "configuration_snapshot"
    ]
    assert len(original) == 1
    assert original[0]["payload"]["configuration_snapshot"]["selected_profile"] == "mock_a"

    calls = []

    class CountingAdapter(CrashingAdapter):
        def invoke_raw_with_environment(self, request, cancellation, environment):
            calls.append(request.provider_name)
            raise AssertionError("uncertain invocation must not be dispatched")

    outcome = fixture.configured_supervisor(
        profile="mock_b", adapter_factory=CountingAdapter
    ).run(fixture.ticket)
    snapshots = [
        item for item in store.list_artifacts("TS-0001") if item["kind"] == "configuration_snapshot"
    ]

    assert outcome.state == "ESCALATED"
    assert calls == []
    assert snapshots == original
    execution = store.list_executions("TS-0001")[0]
    assert execution["provider"] == "mock_b_provider"
    assert execution["metadata"]["selected_profile"] == "mock_a"
    assert store.get_task("TS-0001")["retry_count"] == 0


def test_known_terminal_retry_gets_new_invocation_and_preserves_first_snapshot(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    invocation_ids = iter(("invoke-first", "invoke-second"))
    supervisor = fixture.configured_supervisor(
        invocation_id_generator=lambda execution_id: next(invocation_ids)
    )
    service = supervisor.configured_execution
    _seed_task(fixture, service.store)
    role = service.resolved.config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    roles = dict(service.resolved.config.roles)
    roles[LogicalRole.IMPLEMENTATION_WORKER] = replace(
        role,
        retries=replace(
            role.retries,
            max_invocations_per_candidate=2,
            max_total_invocations=2,
            retryable_failure_kinds=frozenset(
                {RetryableFailureKind.PROVIDER_TRANSIENT, RetryableFailureKind.TIMEOUT}
            ),
        ),
    )
    config = replace(service.resolved.config, roles=roles)
    service.resolved = replace(
        service.resolved,
        config=config,
        resolved_config_hash=sha256_hex(canonical_json_bytes(config)),
    )
    first_request = service.routing_request(
        execution_id="exec-known-terminal",
        project_id="truth-slice-demo",
        lifecycle_role="implement",
        risk="ordinary",
    )
    first = service.prepare_invocation(
        task_id="TS-0001", routing_request=first_request
    )
    second_request = service.routing_request(
        execution_id="exec-known-terminal",
        project_id="truth-slice-demo",
        lifecycle_role="implement",
        risk="ordinary",
        prior_failures=(
            PriorFailure(
                "mock_implementation", RoutingReasonCode.TIMEOUT, 1, 0, True
            ),
        ),
        retry_context=RetryContext({"mock_implementation": 1}, 0, 1),
    )
    second = service.prepare_invocation(
        task_id="TS-0001", routing_request=second_request
    )

    assert first.invocation_id == "invoke-first"
    assert second.invocation_id == "invoke-second"
    assert first.snapshot.snapshot_id != second.snapshot.snapshot_id
    assert load_persisted_execution_snapshot(service.store, first.snapshot.snapshot_id) == first.snapshot
    assert load_persisted_execution_snapshot(service.store, second.snapshot.snapshot_id) == second.snapshot


def test_uncertain_retry_wins_over_older_known_result_and_is_not_redispatched(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    calls = []

    class SimulatedProcessDeath(BaseException):
        pass

    class TerminalThenUncertainAdapter:
        def __init__(self, identity, plan):
            self._identity = AdapterIdentity(
                identity.provider_alias,
                identity.independence_group,
                "terminal-then-uncertain/v1",
                frozenset({"cheap", "strong"}),
                {"cheap": identity.native_model_id, "strong": identity.native_model_id},
            )

        def identity(self):
            return self._identity

        def preflight(self):
            from providers import PreflightResult

            return PreflightResult("ready")

        def invoke_raw_with_environment(self, request, cancellation, environment):
            calls.append(request.invocation_id)
            if len(calls) == 1:
                return RawAdapterOutcome(
                    AdapterStatus.TIMED_OUT,
                    "2026-08-31T00:00:00Z",
                    "2026-08-31T00:00:01Z",
                    timed_out=True,
                    safe_error_code="timeout",
                )
            raise SimulatedProcessDeath()

    first = fixture.configured_supervisor(
        profile="mock_a", adapter_factory=TerminalThenUncertainAdapter
    )
    service = first.configured_execution
    role = service.resolved.config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    roles = dict(service.resolved.config.roles)
    roles[LogicalRole.IMPLEMENTATION_WORKER] = replace(
        role,
        retries=replace(
            role.retries,
            max_invocations_per_candidate=2,
            max_total_invocations=2,
            retryable_failure_kinds=frozenset(
                {RetryableFailureKind.PROVIDER_TRANSIENT, RetryableFailureKind.TIMEOUT}
            ),
        ),
    )
    config = replace(service.resolved.config, roles=roles)
    service.resolved = replace(
        service.resolved,
        config=config,
        resolved_config_hash=sha256_hex(canonical_json_bytes(config)),
    )

    with pytest.raises(SimulatedProcessDeath):
        first.run(fixture.ticket)
    store = StateStore(fixture.database)
    original_snapshots = [
        item for item in store.list_artifacts("TS-0001") if item["kind"] == "configuration_snapshot"
    ]
    assert len(original_snapshots) == 2
    assert len(store.list_executions("TS-0001")) == 1

    restarted_calls = []

    class MustNotInvokeAdapter(TerminalThenUncertainAdapter):
        def invoke_raw_with_environment(self, request, cancellation, environment):
            restarted_calls.append(request.invocation_id)
            raise AssertionError("uncertain retry must win over an older known result")

    outcome = fixture.configured_supervisor(
        profile="mock_b", adapter_factory=MustNotInvokeAdapter
    ).run(fixture.ticket)
    recovered_snapshots = [
        item for item in store.list_artifacts("TS-0001") if item["kind"] == "configuration_snapshot"
    ]

    assert outcome.state == "ESCALATED"
    assert restarted_calls == []
    assert recovered_snapshots == original_snapshots
    assert len(store.list_executions("TS-0001")) == 2
    assert store.list_executions("TS-0001")[-1]["metadata"]["selected_profile"] == "mock_a"
    assert store.get_task("TS-0001")["retry_count"] == 0
