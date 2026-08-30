from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from config import (
    AdapterCapabilityView,
    ExecutionRoutingRequest,
    LifecycleRole,
    RetryContext,
    build_execution_snapshot,
    build_ready_availability_view,
    build_resolved_control_plane_config,
    canonical_json_bytes,
    contributor_identity_from_snapshot,
    load_configuration,
    load_persisted_execution_snapshot,
    persist_execution_snapshot,
    resolve_execution_target,
    snapshot_to_primitive,
    verify_execution_snapshot,
)
from config.schema import LogicalRole, SelectedExecutionTarget, TaskRisk
from contracts import NormalizedOutcome, WorkerInput
from providers import (
    build_mock_composition,
    deterministic_mock_factory,
    invoke_selected_target,
)
from state import StateStore


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "config" / "control-plane.yaml"
ADAPTERS = AdapterCapabilityView(frozenset({"deterministic_mock_v1"}))
SECRET_NAMES = (
    "FAKE_OPENAI_SECRET",
    "FAKE_ANTHROPIC_SECRET",
    "FAKE_DEEPSEEK_SECRET",
    "UNRELATED_SECRET",
)


class GuardedEnvironment(dict):
    def __init__(self):
        super().__init__({name: f"value-for-{name}" for name in SECRET_NAMES})
        self.value_accesses = []

    def get(self, key, default=None):
        self.value_accesses.append(key)
        if key in SECRET_NAMES:
            raise AssertionError(f"credential value access forbidden: {key}")
        return super().get(key, default)

    def __getitem__(self, key):
        self.value_accesses.append(key)
        if key in SECRET_NAMES:
            raise AssertionError(f"credential value access forbidden: {key}")
        return super().__getitem__(key)


def _git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.stdout.strip()


def _repository(path: Path) -> tuple[str, str]:
    path.mkdir()
    _git(path, "init", "--initial-branch=main")
    _git(path, "config", "user.name", "Configured Mock Test")
    _git(path, "config", "user.email", "configured-mock@example.invalid")
    (path / "baseline.txt").write_text("baseline\n", encoding="utf-8")
    _git(path, "add", "baseline.txt")
    _git(path, "commit", "-m", "baseline")
    base_sha = _git(path, "rev-parse", "HEAD")
    (path / "candidate.txt").write_text("configured candidate\n", encoding="utf-8")
    _git(path, "add", "candidate.txt")
    _git(path, "commit", "-m", "configured candidate")
    return base_sha, _git(path, "rev-parse", "HEAD")


def _request(execution_id: str, role: LogicalRole, contributors=()):
    return ExecutionRoutingRequest(
        routing_request_version=1,
        execution_id=execution_id,
        project_id="truth-slice-demo",
        logical_role=role,
        lifecycle_role=(
            LifecycleRole.REVIEW
            if role is LogicalRole.STANDARD_REVIEWER
            else LifecycleRole.IMPLEMENT
        ),
        risk=TaskRisk.ORDINARY,
        required_capabilities=frozenset(),
        contributors=tuple(contributors),
        prior_failures=(),
        escalation_authorized=False,
        retry_context=RetryContext({}, 0, 0),
    )


def _worker(
    repository: Path,
    *,
    execution_id: str,
    role: str,
    input_sha: str,
    candidate_sha: str | None = None,
):
    return WorkerInput(
        execution_id=execution_id,
        task={
            "contract_version": "1",
            "task_id": "CP-configured-proof",
            "requirements": ["Prove configured mock execution."],
        },
        repository_path=repository,
        worktree_path=repository,
        context_packet={"proof": "configuration-driven"},
        permitted_tools=(),
        timeout_seconds=1,
        maximum_attempts=1,
        role=role,
        input_sha=input_sha,
        candidate_sha=candidate_sha,
    )


@pytest.mark.parametrize(
    ("profile", "expected_implementation", "expected_reviewer"),
    [
        (
            "mock_a",
            ("mock_b_provider", "mock_group_b", "mock_model_b", "mock-b"),
            ("mock_c_provider", "mock_group_c", "mock_model_c", "mock-c"),
        ),
        (
            "mock_b",
            ("mock_a_provider", "mock_group_a", "mock_model_a", "mock-a"),
            ("mock_b_provider", "mock_group_b", "mock_model_b", "mock-b"),
        ),
    ],
)
def test_configured_mock_execution_chain_before_supervisor(
    tmp_path, profile, expected_implementation, expected_reviewer
):
    environment = GuardedEnvironment()
    loaded = load_configuration(
        BASE,
        profile_name=profile,
        environment=environment,
        runtime_override_path=None,
    )
    resolved = build_resolved_control_plane_config(
        loaded, reload_generation=1, repository_root=ROOT
    )
    availability = build_ready_availability_view(loaded.config, ADAPTERS)
    implementation_request = _request(
        f"exec-{profile}-implementation", LogicalRole.IMPLEMENTATION_WORKER
    )
    implementation_target = resolve_execution_target(
        loaded.config, implementation_request, availability, ADAPTERS
    )
    assert isinstance(implementation_target, SelectedExecutionTarget)
    assert (
        implementation_target.provider_alias,
        implementation_target.independence_group,
        implementation_target.model_alias,
        implementation_target.native_model_id,
    ) == expected_implementation

    implementation_snapshot = build_execution_snapshot(
        resolved,
        implementation_request,
        implementation_target,
        availability,
        invocation_id=f"invoke-{profile}-implementation",
        created_at="2026-08-31T12:00:00Z",
    )
    store = StateStore(tmp_path / "state.db")
    task_id = f"CP-{profile}"
    store.create_project("configured-proof", str(tmp_path), "main")
    store.create_task(
        task_id,
        "configured-proof",
        f"Configured proof {profile}",
        "a" * 40,
        contract={"contract_version": "1", "task_id": task_id},
    )
    implementation_artifact = persist_execution_snapshot(
        store, task_id=task_id, snapshot=implementation_snapshot
    )
    assert store.get_artifact(implementation_snapshot.snapshot_id) == implementation_artifact

    plans = {
        alias: {"summary": f"Explicit inert plan for {alias}."}
        for alias in ("mock_a_provider", "mock_b_provider", "mock_c_provider")
    }
    plans[implementation_target.provider_alias] = {
        "summary": f"Configured implementation through {profile}.",
        "requirements_addressed": ["Prove configured mock execution."],
    }
    plans[expected_reviewer[0]] = {
        "summary": f"Configured independent review through {profile}.",
        "findings": [],
    }
    composition = build_mock_composition(
        resolved,
        adapter_factories={"deterministic_mock_v1": deterministic_mock_factory},
        mock_plans=plans,
    )
    repository = tmp_path / "repository"
    base_sha, candidate_sha = _repository(repository)
    implementation_worker = _worker(
        repository,
        execution_id=implementation_request.execution_id,
        role="implement",
        input_sha=base_sha,
    )
    implementation_result = invoke_selected_target(
        composition,
        implementation_target,
        implementation_worker,
        invocation_id=implementation_snapshot.invocation_id,
    )
    assert implementation_result.outcome is NormalizedOutcome.SUCCESS
    assert (
        implementation_result.audit.provider,
        implementation_result.audit.provider_org,
        implementation_target.model_alias,
        implementation_result.audit.model,
    ) == expected_implementation
    assert implementation_target.native_model_id not in str(implementation_worker)
    assert implementation_target.model_alias not in str(implementation_worker)

    persisted_implementation = load_persisted_execution_snapshot(
        store, implementation_snapshot.snapshot_id
    )
    contributor = contributor_identity_from_snapshot(persisted_implementation)
    review_request = _request(
        f"exec-{profile}-review",
        LogicalRole.STANDARD_REVIEWER,
        contributors=(contributor,),
    )
    review_target = resolve_execution_target(
        loaded.config, review_request, availability, ADAPTERS
    )
    assert isinstance(review_target, SelectedExecutionTarget)
    assert review_target.independence_group != contributor.independence_group
    assert (
        review_target.provider_alias,
        review_target.independence_group,
        review_target.model_alias,
        review_target.native_model_id,
    ) == expected_reviewer
    review_snapshot = build_execution_snapshot(
        resolved,
        review_request,
        review_target,
        availability,
        invocation_id=f"invoke-{profile}-review",
        created_at="2026-08-31T12:01:00Z",
    )
    review_artifact = persist_execution_snapshot(
        store, task_id=task_id, snapshot=review_snapshot
    )
    assert store.get_artifact(review_snapshot.snapshot_id) == review_artifact

    review_worker = _worker(
        repository,
        execution_id=review_request.execution_id,
        role="review",
        input_sha=candidate_sha,
        candidate_sha=candidate_sha,
    )
    review_result = invoke_selected_target(
        composition,
        review_target,
        review_worker,
        invocation_id=review_snapshot.invocation_id,
    )
    assert review_result.outcome is NormalizedOutcome.SUCCESS
    assert (
        review_result.audit.provider,
        review_result.audit.provider_org,
        review_target.model_alias,
        review_result.audit.model,
    ) == expected_reviewer

    assert verify_execution_snapshot(persisted_implementation) == implementation_snapshot
    assert load_persisted_execution_snapshot(store, review_snapshot.snapshot_id) == review_snapshot
    assert environment.value_accesses == ["ORCHID_CONFIG_PROFILE"]
    exposed = canonical_json_bytes(
        {
            "implementation_snapshot": snapshot_to_primitive(implementation_snapshot),
            "review_snapshot": snapshot_to_primitive(review_snapshot),
            "implementation_artifact": implementation_artifact,
            "review_artifact": review_artifact,
            "implementation_audit": str(implementation_result.audit),
            "review_audit": str(review_result.audit),
            "composition": str(dict(composition.active_routes)),
        }
    )
    for name in SECRET_NAMES:
        assert name.encode() not in exposed
        assert f"value-for-{name}".encode() not in exposed
