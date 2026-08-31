from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from config import (
    ExecutionRoutingRequest,
    LifecycleRole,
    RetryContext,
    SelectedExecutionTarget,
    canonical_json_bytes,
    load_persisted_execution_snapshot,
    resolve_execution_target,
    sha256_hex,
    verify_execution_snapshot,
)
from config.schema import LogicalRole, TaskRisk
from execution.process import LocalProcessRunner
from providers import DeterministicMockProvider
from state import StateStore
from supervisor.demo import create_demo_fixture


EXPECTED = {
    "mock_a": {
        "parent": ("mock_a_provider", "mock_group_a", "mock_model_a", "mock-a"),
        "implementation": (
            "mock_b_provider",
            "mock_group_b",
            "mock_model_b",
            "mock-b",
        ),
        "review": ("mock_c_provider", "mock_group_c", "mock_model_c", "mock-c"),
    },
    "mock_b": {
        "parent": ("mock_c_provider", "mock_group_c", "mock_model_c", "mock-c"),
        "implementation": (
            "mock_a_provider",
            "mock_group_a",
            "mock_model_a",
            "mock-a",
        ),
        "review": ("mock_b_provider", "mock_group_b", "mock_model_b", "mock-b"),
    },
}
SECRET_VALUES = (
    "FAKE_OPENAI_SECRET",
    "FAKE_ANTHROPIC_SECRET",
    "FAKE_DEEPSEEK_SECRET",
    "FAKE_AWS_SECRET",
    "UNRELATED_SECRET",
)
AMBIENT = {
    "OPENAI_API_KEY": SECRET_VALUES[0],
    "ANTHROPIC_API_KEY": SECRET_VALUES[1],
    "DEEPSEEK_API_KEY": SECRET_VALUES[2],
    "AWS_SECRET_ACCESS_KEY": SECRET_VALUES[3],
    "UNRELATED_SECRET_NAME": SECRET_VALUES[4],
    "PATH": "/fake/provider/path",
    "LANG": "C.UTF-8",
}


def _git(repo: Path, *args: str) -> str:
    import subprocess

    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.stdout.strip()


def _run_profile(root: Path, profile: str):
    fixture = create_demo_fixture(root)
    calls = []
    requests = []
    results = []
    environments = []
    runner = LocalProcessRunner(fixture.artifacts / "profile-provider-logs")

    class CapturingAdapter:
        def __init__(self, identity, plan):
            self.delegate = DeterministicMockProvider(
                identity.provider_alias,
                identity.independence_group,
                identity.native_model_id,
                process_runner=runner,
                plan=plan,
            )

        def identity(self):
            return self.delegate.identity()

        def preflight(self):
            return self.delegate.preflight()

        def invoke_raw_with_environment(self, request, cancellation, environment):
            calls.append((request.worker.role, request.provider_name))
            requests.append(repr(request))
            environments.append(dict(environment))
            result = self.delegate.invoke_raw_with_environment(
                request, cancellation, environment
            )
            results.append(repr(result))
            return result

    supervisor = fixture.configured_supervisor(
        profile=profile,
        process_environment=AMBIENT,
        adapter_factory=CapturingAdapter,
    )
    service = supervisor.configured_execution
    parent_request = ExecutionRoutingRequest(
        routing_request_version=1,
        execution_id=f"parent-{profile}",
        project_id="truth-slice-demo",
        logical_role=LogicalRole.PARENT_ORCHESTRATOR,
        lifecycle_role=LifecycleRole.IMPLEMENT,
        risk=TaskRisk.ORDINARY,
        required_capabilities=frozenset(),
        contributors=(),
        prior_failures=(),
        escalation_authorized=False,
        retry_context=RetryContext({}, 0, 0),
    )
    parent = resolve_execution_target(
        service.resolved.config,
        parent_request,
        service.availability,
        service.adapter_capabilities,
    )
    assert isinstance(parent, SelectedExecutionTarget)
    outcome = supervisor.run(fixture.ticket)
    return fixture, service, outcome, parent, calls, requests, results, environments


def _assert_snapshot(store, execution, profile, expected_role, expected):
    metadata = execution["metadata"]
    snapshot = verify_execution_snapshot(metadata["configuration_snapshot"])
    persisted = load_persisted_execution_snapshot(store, snapshot.snapshot_id)
    artifact = store.get_artifact(snapshot.snapshot_id)
    assert persisted == snapshot
    assert artifact is not None
    assert artifact["sha256"] == metadata["configuration_snapshot_artifact_hash"]
    assert metadata["configuration_snapshot_artifact"]["sha256"] == artifact["sha256"]
    assert snapshot.resolved_config_hash == metadata["resolved_config_hash"]
    assert snapshot.selected_profile == profile
    assert snapshot.logical_role == expected_role
    assert snapshot.lifecycle_role == execution["role"]
    assert snapshot.selection["engine_alias"] == "mock_local"
    assert (
        snapshot.selection["provider_alias"],
        snapshot.selection["independence_group"],
        snapshot.selection["model_alias"],
        snapshot.selection["native_model_id"],
    ) == expected
    assert snapshot.selection["billing_mode"] == "subscription"
    assert snapshot.selection["candidate_alias"] == (
        "mock_implementation" if expected_role == "implementation_worker" else "mock_reviewer"
    )
    assert len(snapshot.candidate_evaluation) == 1
    assert snapshot.candidate_evaluation[0]["outcome"] == "selected"
    assert all(snapshot.availability[name]["status"] == "ready" for name in snapshot.availability)
    assert snapshot.retry_context["total_invocation_count"] == 0
    assert snapshot.retry_context["candidate_switch_count"] == 0
    assert snapshot.retry_context["prior_failures"] == ()
    assert snapshot.selection["credential_env_refs"] == ()
    return snapshot


def _product_evidence(fixture, outcome):
    store = StateStore(fixture.database)
    tests = [
        {
            "stage": item["stage"],
            "test_id": item["test_id"],
            "command": item["command"],
            "status": item["status"],
            "exit_code": item["exit_code"],
        }
        for item in store.list_test_results("TS-0001")
    ]
    review = store.list_reviews("TS-0001")[-1]
    integration = store.get_integration_result("TS-0001")
    return {
        "diff": _git(fixture.repo, "diff", fixture.base_sha, outcome.integrated_sha),
        "tests": tests,
        "review": (review["verdict"], review["blocking_count"], review["findings"]),
        "integration": {
            "tests_passed": integration["tests_passed"],
            "fast_forwarded": integration["fast_forwarded"],
            "default_head_verified": integration["default_head_verified"],
        },
        "exact_sha": (
            outcome.candidate_sha == outcome.integrated_sha
            == _git(fixture.repo, "rev-parse", "refs/heads/main")
        ),
        "tree": _git(fixture.repo, "rev-parse", "refs/heads/main^{tree}"),
    }


def test_two_profile_truth_slice_has_identical_lifecycle_and_product_evidence(tmp_path):
    runs = {
        profile: _run_profile(tmp_path / profile, profile)
        for profile in ("mock_a", "mock_b")
    }
    evidence = {}
    selected_identities = {}
    for profile, (
        fixture,
        service,
        outcome,
        parent,
        calls,
        requests,
        results,
        environments,
    ) in runs.items():
        expected = EXPECTED[profile]
        store = StateStore(fixture.database)
        assert outcome.state == "DONE"
        transitions = [
            event["to_state"]
            for event in store.list_events(task_id="TS-0001")
            if event["event_type"] in {"task_transitioned", "task_claimed"}
        ]
        assert transitions == [
            "READY",
            "RUNNING",
            "SELF_TEST",
            "REVIEW",
            "INTEGRATION",
            "DONE",
        ]
        assert (
            parent.provider_alias,
            parent.independence_group,
            parent.model_alias,
            parent.native_model_id,
        ) == expected["parent"]
        executions = store.list_executions("TS-0001")
        assert [item["role"] for item in executions] == ["implement", "review"]
        implementation = _assert_snapshot(
            store,
            executions[0],
            profile,
            "implementation_worker",
            expected["implementation"],
        )
        review = _assert_snapshot(
            store,
            executions[1],
            profile,
            "standard_reviewer",
            expected["review"],
        )
        assert review.review_constraints["contributor_snapshot_ids"] == (
            implementation.snapshot_id,
        )
        assert calls == [
            ("implement", expected["implementation"][0]),
            ("review", expected["review"][0]),
        ]
        assert all(
            set(environment)
            == {
                "ORCHID_EXECUTION_ID",
                "ORCHID_INVOCATION_ROLE",
                "ORCHID_SELECTED_SNAPSHOT_ID",
            }
            for environment in environments
        )
        assert len(calls) == 2
        selected_identities[profile] = (
            executions[0]["provider"],
            executions[0]["model"],
            executions[1]["provider"],
            executions[1]["model"],
        )
        evidence[profile] = _product_evidence(fixture, outcome)

        exposed = json.dumps(
            {
                "ticket": fixture.ticket,
                "task": store.get_task("TS-0001"),
                "executions": executions,
                "artifacts": store.list_artifacts("TS-0001"),
                "events": store.list_events(task_id="TS-0001"),
                "tests": store.list_test_results("TS-0001"),
                "reviews": store.list_reviews("TS-0001"),
                "integration": store.get_integration_result("TS-0001"),
                "provider_requests": requests,
                "provider_results": results,
            },
            sort_keys=True,
            default=str,
        )
        artifact_bytes = b"".join(
            path.read_bytes()
            for path in fixture.artifacts.rglob("*")
            if path.is_file()
        )
        for secret in SECRET_VALUES:
            assert secret not in exposed
            assert secret.encode() not in artifact_bytes

    left_ticket = dict(runs["mock_a"][0].ticket)
    right_ticket = dict(runs["mock_b"][0].ticket)
    left_ticket.pop("repo_path")
    right_ticket.pop("repo_path")
    assert left_ticket == right_ticket
    assert runs["mock_a"][0].worker_plan == runs["mock_b"][0].worker_plan
    assert runs["mock_a"][0].review_plan == runs["mock_b"][0].review_plan
    assert evidence["mock_a"] == evidence["mock_b"]
    assert selected_identities["mock_a"] != selected_identities["mock_b"]


def test_normal_factory_defaults_explicitly_to_mock_a_and_legacy_wrapper_is_isolated(tmp_path):
    normal_fixture = create_demo_fixture(tmp_path / "normal")
    normal = normal_fixture.supervisor()
    assert normal.configured_execution is not None
    assert normal.configured_execution.resolved.selected_profile == "mock_a"
    normal_outcome = normal.run(normal_fixture.ticket)
    assert normal_outcome.state == "DONE"
    assert StateStore(normal_fixture.database).list_executions("TS-0001")[0][
        "provider"
    ] == "mock_b_provider"

    legacy_fixture = create_demo_fixture(tmp_path / "legacy")
    legacy = legacy_fixture.legacy_supervisor()
    assert legacy.configured_execution is None
    legacy_outcome = legacy.run(legacy_fixture.ticket)
    assert legacy_outcome.state == "DONE"
    legacy_executions = StateStore(legacy_fixture.database).list_executions("TS-0001")
    assert [item["provider"] for item in legacy_executions] == [
        "mock-worker",
        "mock-reviewer",
    ]
    assert all("configuration_snapshot" not in item["metadata"] for item in legacy_executions)


def test_both_profiles_reject_same_group_review_without_invocation_or_integration(tmp_path):
    for profile in ("mock_a", "mock_b"):
        fixture = create_demo_fixture(tmp_path / profile)
        calls = []
        runner = LocalProcessRunner(fixture.artifacts / "same-group-provider-logs")

        class CountingAdapter:
            def __init__(self, identity, plan):
                self.delegate = DeterministicMockProvider(
                    identity.provider_alias,
                    identity.independence_group,
                    identity.native_model_id,
                    process_runner=runner,
                    plan=plan,
                )

            def identity(self):
                return self.delegate.identity()

            def preflight(self):
                return self.delegate.preflight()

            def invoke_raw_with_environment(self, request, cancellation, environment):
                calls.append((request.worker.role, request.provider_name))
                return self.delegate.invoke_raw_with_environment(
                    request, cancellation, environment
                )

        supervisor = fixture.configured_supervisor(
            profile=profile, adapter_factory=CountingAdapter
        )
        service = supervisor.configured_execution
        config = service.resolved.config
        implementation_candidate = config.roles[
            LogicalRole.IMPLEMENTATION_WORKER
        ].candidates["mock_implementation"]
        review_candidate = config.roles[LogicalRole.STANDARD_REVIEWER].candidates[
            "mock_reviewer"
        ]
        implementation_provider = config.models[implementation_candidate.model].provider
        review_provider = config.models[review_candidate.model].provider
        providers = dict(config.providers)
        providers[review_provider] = replace(
            providers[review_provider],
            independence_group=providers[implementation_provider].independence_group,
        )
        same_group_config = replace(config, providers=providers)
        service.resolved = replace(
            service.resolved,
            config=same_group_config,
            resolved_config_hash=sha256_hex(canonical_json_bytes(same_group_config)),
        )

        outcome = supervisor.run(fixture.ticket)
        store = StateStore(fixture.database)

        assert outcome.state == "BLOCKED"
        assert calls == [("implement", implementation_provider)]
        assert [item["role"] for item in store.list_executions("TS-0001")] == [
            "implement"
        ]
        assert store.list_reviews("TS-0001") == []
        assert store.get_integration_result("TS-0001") is None
        assert store.get_task("TS-0001")["state"] != "DONE"
