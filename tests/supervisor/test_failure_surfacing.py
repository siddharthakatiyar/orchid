"""The adapter's safe failure code reaches the execution result and the BLOCKED reason only when the adapter opts in
(``RawAdapterOutcome.surface_safe_error``, the T3 engine). Everything else keeps the bytes and reasons earlier versions
wrote (review of PR #25): other providers' BLOCKED reasons, and execution results rebuilt during recovery, which the
immutable writer compares byte for byte with what an older Orchid may already have written.
"""

from __future__ import annotations

import json

import pytest

from contracts import AuditMetadata, NormalizedOutcome, ProviderExecutionResult, ProviderRequest, WorkerInput
from state import StateStore
from supervisor.demo import create_demo_fixture

TASK = "TS-0001"


@pytest.fixture
def fixture(tmp_path):
    return create_demo_fixture(tmp_path / "fixture")


def request_for(tmp_path, execution_id="exec-TS-0001-1") -> ProviderRequest:
    worktree = tmp_path / "wt"
    worktree.mkdir(exist_ok=True)
    worker = WorkerInput(
        execution_id=execution_id, task={"contract_version": "1", "task_id": TASK},
        repository_path=worktree, worktree_path=worktree, context_packet={}, permitted_tools=(),
        timeout_seconds=30.0, maximum_attempts=2, input_sha="a" * 40,
    )
    return ProviderRequest("invoke-1", worker, "mock-a", output_path=worktree / "report.json")


def audit(request: ProviderRequest, adapter_version: str) -> AuditMetadata:
    return AuditMetadata(
        request.invocation_id, request.worker.execution_id, "mock-a", "mock-org", "mock-model", request.model_class,
        adapter_version, started_at="2026-12-01T00:00:00Z", finished_at="2026-12-01T00:00:01Z",
    )


# Results Orchid builds itself on recovery (``execution.candidate_failure.recover_failure`` and the configured-recovery
# path of the supervisor): they never opt in, so they must serialize exactly as before.
REBUILT = [
    ("candidate-terminal-recovery/v1", "worker_blocked"),
    ("candidate-terminal-recovery/v1", "worker_failed"),
    ("configured-recovery/v1", "invocation_outcome_missing_after_restart"),
    ("configured-recovery/v1", "prepared_invocation_interrupted_before_dispatch"),
]


@pytest.mark.parametrize("adapter_version, reason", REBUILT)
def test_a_result_rebuilt_on_recovery_matches_what_an_older_version_wrote(fixture, tmp_path, adapter_version, reason):
    supervisor = fixture.configured_supervisor()
    request = request_for(tmp_path)
    result = ProviderExecutionResult(NormalizedOutcome.FAILED, audit(request, adapter_version), failure_reason=reason)
    payload = supervisor._normalized_payload({"task_id": TASK}, request, result, None)
    assert "failure_reason" not in payload and "failure_detail" not in payload

    # An older Orchid wrote this result and died before recording it; recovery rebuilds it under this version.
    path = tmp_path / "execution-result.json"
    legacy = {key: value for key, value in payload.items() if key not in ("failure_reason", "failure_detail")}
    path.write_bytes(json.dumps(legacy, indent=2, sort_keys=True).encode("utf-8") + b"\n")
    supervisor._write_json_immutable(path, supervisor._normalized_payload({"task_id": TASK}, request, result, None))


def test_an_opted_in_failure_code_and_its_detail_are_recorded(fixture, tmp_path):
    supervisor = fixture.configured_supervisor()
    request = request_for(tmp_path)
    result = ProviderExecutionResult(
        NormalizedOutcome.NEEDS_HUMAN, audit(request, "t3_thread_v1/1"), failure_reason="t3_version_not_pinned",
        failure_code="t3_version_not_pinned", failure_detail=(("server_version", "0.1.16"),),
    )
    payload = supervisor._normalized_payload({"task_id": TASK}, request, result, None)
    assert payload["failure_reason"] == "t3_version_not_pinned"
    assert payload["failure_detail"] == {"server_version": "0.1.16"}


def test_a_mock_provider_block_keeps_its_reason_unchanged(fixture):
    plan = {"summary": "stopped", "outcome": "NEEDS_HUMAN", "failure_reason": "mock_needs_owner"}
    outcome = fixture.legacy_supervisor(worker_plan=plan).run(fixture.ticket)
    store = StateStore(fixture.database)
    assert outcome.state == "BLOCKED", outcome
    # Exactly as before: no adapter-code suffix (``:mock_needs_owner``) on a provider that does not opt in.
    assert store.get_task(TASK)["state_reason"] == "provider_provider_failed:needs_human"
    results = [a for a in store.list_artifacts(TASK) if a["kind"] == "execution_result"]
    assert results
    for artifact in results:
        recorded = json.loads(open(artifact["path"], encoding="utf-8").read())
        assert "failure_reason" not in recorded and "failure_detail" not in recorded
