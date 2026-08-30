from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path

from config import (
    AdapterCapabilityView,
    ExecutionRoutingRequest,
    ExecutionSnapshotReadState,
    LifecycleRole,
    RetryContext,
    SnapshotError,
    attach_execution_snapshot_to_metadata,
    build_execution_snapshot,
    build_ready_availability_view,
    build_resolved_control_plane_config,
    load_configuration,
    load_persisted_execution_snapshot,
    persist_execution_snapshot,
    read_execution_snapshot_metadata,
    resolve_execution_target,
    snapshot_to_primitive,
)
from config.schema import LogicalRole, TaskRisk
from state import (
    ClaimUnavailableError,
    DependencyBlockedError,
    InvalidTransitionError,
    RetryExhaustedError,
    StateStore,
    TaskState,
    ValidationError,
)


BASE_SHA = "a" * 40
CANDIDATE_SHA = "b" * 40
ROOT = Path(__file__).resolve().parents[2]


def configuration_snapshot(execution_id: str = "exec-store-snapshot"):
    loaded = load_configuration(
        ROOT / "config" / "control-plane.yaml",
        profile_name="mock_a",
        environment={},
        runtime_override_path=None,
    )
    resolved = build_resolved_control_plane_config(
        loaded, reload_generation=1, repository_root=ROOT
    )
    adapters = AdapterCapabilityView(frozenset({"deterministic_mock_v1"}))
    availability = build_ready_availability_view(loaded.config, adapters)
    request = ExecutionRoutingRequest(
        routing_request_version=1,
        execution_id=execution_id,
        project_id="truth-slice-demo",
        logical_role=LogicalRole.IMPLEMENTATION_WORKER,
        lifecycle_role=LifecycleRole.IMPLEMENT,
        risk=TaskRisk.ORDINARY,
        required_capabilities=frozenset(),
        contributors=(),
        prior_failures=(),
        escalation_authorized=False,
        retry_context=RetryContext({}, 0, 0),
    )
    selected = resolve_execution_target(loaded.config, request, availability, adapters)
    return build_execution_snapshot(
        resolved,
        request,
        selected,
        availability,
        invocation_id=f"invoke-{execution_id}",
        created_at="2026-08-31T12:34:56Z",
    )


def evidence(identifier: str = "evidence") -> list[dict[str, str | None]]:
    return [
        {
            "kind": "commit",
            "id": identifier,
            "sha256": None,
            "git_sha": BASE_SHA,
            "path": None,
        }
    ]


class StateStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.database = Path(self.tempdir.name) / "orchid.db"
        self.store = StateStore(self.database)
        self.store.create_project("orchid", "/repo/orchid", "main")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def create_task(self, task_id: str, *, max_retries: int = 3) -> dict[str, object]:
        return self.store.create_task(
            task_id,
            "orchid",
            f"Task {task_id}",
            BASE_SHA,
            contract={"contract_version": "1", "task_id": task_id},
            max_retries=max_retries,
        )

    def ready_task(self, task_id: str) -> dict[str, object]:
        return self.store.transition_task(task_id, TaskState.READY, evidence=evidence("ready"))

    def advance_to_done(self, task_id: str) -> dict[str, object]:
        self.ready_task(task_id)
        claim = self.store.claim_task(task_id, "worker-1")
        self.store.record_execution(
            task_id,
            claim["claim"]["attempt_id"],  # type: ignore[index]
            role="implement",
            status="SUCCEEDED",
            provider="fixture-provider",
            provider_org="fixture-org",
            model="fixture-model",
            external_id=f"{task_id}-run-1",
            input_sha=BASE_SHA,
            output_sha=CANDIDATE_SHA,
        )
        self.store.transition_task(task_id, TaskState.SELF_TEST, evidence=evidence("self-test"))
        self.store.transition_task(task_id, TaskState.REVIEW, evidence=evidence("review"))
        review_execution = self.store.record_execution(
            task_id,
            claim["claim"]["attempt_id"],  # type: ignore[index]
            role="review",
            status="SUCCEEDED",
            provider="review-provider",
            provider_org="independent-org",
            model="review-model",
            external_id=f"{task_id}-review-1",
            input_sha=CANDIDATE_SHA,
            output_sha=CANDIDATE_SHA,
        )
        self.store.record_review(
            task_id,
            verdict="APPROVED",
            execution_id=review_execution["id"],
            candidate_sha=CANDIDATE_SHA,
        )
        approval_key = f"{task_id}:approve"
        self.store.plan_action(
            action_id=f"action-{task_id}-approve",
            idempotency_key=approval_key,
            task_id=task_id,
            kind="APPROVE_INTEGRATION",
            from_state="REVIEW",
            to_state="INTEGRATION",
            candidate_sha=CANDIDATE_SHA,
            reason_code="fixture_review_approved",
            evidence=evidence("approval"),
        )
        self.store.transition_task(
            task_id, TaskState.INTEGRATION, evidence=evidence("integration")
        )
        self.store.finish_action(approval_key)
        self.store.record_integration_result(
            {
                "id": f"integration-{task_id}",
                "task_id": task_id,
                "candidate_sha": CANDIDATE_SHA,
                "previous_default_sha": BASE_SHA,
                "integrated_sha": CANDIDATE_SHA,
                "rebase_status": "succeeded",
                "tests_passed": True,
                "fast_forwarded": True,
                "default_head_verified": True,
            }
        )
        done_key = f"{task_id}:done"
        self.store.plan_action(
            action_id=f"action-{task_id}-done",
            idempotency_key=done_key,
            task_id=task_id,
            kind="MARK_DONE",
            from_state="INTEGRATION",
            to_state="DONE",
            candidate_sha=CANDIDATE_SHA,
            reason_code="fixture_integration_verified",
            evidence=evidence("done-plan"),
        )
        done = self.store.transition_task(task_id, TaskState.DONE, evidence=evidence("done"))
        self.store.finish_action(done_key)
        return done

    def test_valid_lifecycle_persists_provider_history_and_transition_events(self) -> None:
        self.create_task("CP-1")

        task = self.advance_to_done("CP-1")

        self.assertEqual(task["state"], TaskState.DONE.value)
        self.assertEqual(task["retry_count"], 0)
        executions = self.store.list_executions("CP-1")
        self.assertEqual(len(executions), 2)
        self.assertEqual(executions[0]["provider"], "fixture-provider")
        self.assertEqual(executions[0]["provider_org"], "fixture-org")
        transitions = [
            event["to_state"]
            for event in self.store.list_events(task_id="CP-1")
            if event["event_type"] in {"task_claimed", "task_transitioned"}
        ]
        self.assertEqual(
            transitions,
            [
                TaskState.READY.value,
                TaskState.RUNNING.value,
                TaskState.SELF_TEST.value,
                TaskState.REVIEW.value,
                TaskState.INTEGRATION.value,
                TaskState.DONE.value,
            ],
        )
        self.assertTrue(all(event["evidence"] for event in self.store.list_events(task_id="CP-1")))

    def test_invalid_transitions_fail_explicitly_and_done_is_immutable(self) -> None:
        self.create_task("CP-2")

        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task("CP-2", TaskState.SELF_TEST, evidence=evidence())

        self.advance_to_done("CP-2")
        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task("CP-2", TaskState.READY, evidence=evidence("reopen"))

        self.assertEqual(self.store.get_task("CP-2")["state"], TaskState.DONE.value)

    def test_review_cannot_self_approve_implementation_organization(self) -> None:
        self.create_task("CP-review")
        self.ready_task("CP-review")
        claim = self.store.claim_task("CP-review", "worker-1")
        attempt_id = claim["claim"]["attempt_id"]  # type: ignore[index]
        self.store.record_execution(
            "CP-review",
            attempt_id,
            role="implement",
            status="SUCCEEDED",
            provider="implementation-provider",
            provider_org="same-org",
            external_id="implementation-run",
        )
        self.store.transition_task(
            "CP-review", TaskState.SELF_TEST, evidence=evidence("self-test")
        )
        self.store.transition_task("CP-review", TaskState.REVIEW, evidence=evidence("review"))
        review_execution = self.store.record_execution(
            "CP-review",
            attempt_id,
            role="review",
            status="SUCCEEDED",
            provider="review-provider",
            provider_org="same-org",
            external_id="review-run",
            input_sha=CANDIDATE_SHA,
            output_sha=CANDIDATE_SHA,
        )
        self.store.record_review(
            "CP-review",
            verdict="APPROVED",
            execution_id=review_execution["id"],
            candidate_sha=CANDIDATE_SHA,
        )

        with self.assertRaises(ValidationError):
            self.store.transition_task(
                "CP-review", TaskState.INTEGRATION, evidence=evidence("integration")
            )

    def test_review_of_stale_candidate_cannot_approve_current_candidate(self) -> None:
        task_id = "CP-stale-review"
        stale_sha = "e" * 40
        self.create_task(task_id)
        self.ready_task(task_id)
        claim = self.store.claim_task(task_id, "worker-1")
        attempt_id = claim["claim"]["attempt_id"]  # type: ignore[index]
        self.store.record_execution(
            task_id,
            attempt_id,
            role="implement",
            status="succeeded",
            provider_org="implementation-org",
            external_id="implementation-current",
            input_sha=BASE_SHA,
            output_sha=CANDIDATE_SHA,
        )
        self.store.transition_task(task_id, TaskState.SELF_TEST, evidence=evidence("self-test"))
        self.store.transition_task(task_id, TaskState.REVIEW, evidence=evidence("review"))
        review_execution = self.store.record_execution(
            task_id,
            attempt_id,
            role="review",
            status="succeeded",
            provider_org="independent-org",
            external_id="review-stale",
            input_sha=stale_sha,
            output_sha=stale_sha,
        )
        self.store.record_review(
            task_id,
            verdict="APPROVED",
            execution_id=review_execution["id"],
            candidate_sha=stale_sha,
        )
        self.store.plan_action(
            action_id="action-stale-approval",
            idempotency_key="stale-approval",
            task_id=task_id,
            kind="APPROVE_INTEGRATION",
            from_state="REVIEW",
            to_state="INTEGRATION",
            candidate_sha=stale_sha,
            reason_code="stale_fixture",
            evidence=evidence("stale-approval"),
        )

        with self.assertRaises(ValidationError):
            self.store.transition_task(
                task_id, TaskState.INTEGRATION, evidence=evidence("integration")
            )

    def test_concurrent_claims_allow_exactly_one_worker(self) -> None:
        self.create_task("CP-3")
        self.ready_task("CP-3")
        barrier = threading.Barrier(2)
        successes: list[dict[str, object]] = []
        failures: list[Exception] = []
        result_lock = threading.Lock()

        def contender(worker_id: str) -> None:
            barrier.wait()
            try:
                result = self.store.claim_task("CP-3", worker_id)
                with result_lock:
                    successes.append(result)
            except Exception as exc:  # Assertion below validates the expected rejection.
                with result_lock:
                    failures.append(exc)

        workers = [threading.Thread(target=contender, args=(f"worker-{number}",)) for number in (1, 2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ClaimUnavailableError)
        task = self.store.get_task("CP-3")
        self.assertEqual(task["state"], TaskState.RUNNING.value)
        self.assertEqual(len(task["attempts"]), 1)
        claim_events = [
            event for event in self.store.list_events(task_id="CP-3") if event["event_type"] == "task_claimed"
        ]
        self.assertEqual(len(claim_events), 1)

    def test_global_implementation_cap_refuses_a_fourth_live_worker(self) -> None:
        for number in range(1, 5):
            task_id = f"CP-cap-{number}"
            self.create_task(task_id)
            self.ready_task(task_id)

        for number in range(1, 4):
            self.store.claim_task(f"CP-cap-{number}", f"worker-{number}")
        with self.assertRaises(ClaimUnavailableError):
            self.store.claim_task("CP-cap-4", "worker-4")

        self.assertEqual(self.store.get_task("CP-cap-4")["state"], TaskState.READY.value)

    def test_dependencies_block_readiness_until_prerequisite_is_done(self) -> None:
        self.create_task("CP-parent")
        self.create_task("CP-child")
        self.store.add_dependency("CP-child", "CP-parent")

        with self.assertRaises(DependencyBlockedError):
            self.ready_task("CP-child")

        self.advance_to_done("CP-parent")
        child = self.ready_task("CP-child")
        claim = self.store.claim_task("CP-child", "child-worker")

        self.assertEqual(child["state"], TaskState.READY.value)
        self.assertEqual(claim["state"], TaskState.RUNNING.value)

    def test_retry_count_is_durable_and_new_attempt_is_allocated(self) -> None:
        self.create_task("CP-4", max_retries=1)
        self.ready_task("CP-4")
        first_claim = self.store.claim_task("CP-4", "worker-1")
        retryable = self.store.transition_task(
            "CP-4", TaskState.RETRYABLE, evidence=evidence("provider-failure")
        )
        ready = self.store.transition_task("CP-4", TaskState.READY, evidence=evidence("retry-ready"))
        second_claim = self.store.claim_task("CP-4", "worker-2")

        self.assertEqual(first_claim["claim"]["attempt_number"], 1)  # type: ignore[index]
        self.assertEqual(retryable["retry_count"], 1)
        self.assertEqual(ready["retry_count"], 1)
        self.assertEqual(second_claim["claim"]["attempt_number"], 2)  # type: ignore[index]
        attempts = self.store.get_task("CP-4")["attempts"]
        self.assertEqual([attempt["status"] for attempt in attempts], ["RETRYABLE", "RUNNING"])
        with self.assertRaises(RetryExhaustedError):
            self.store.transition_task("CP-4", TaskState.RETRYABLE, evidence=evidence("exhaust"))

    def test_cancellation_releases_claim_and_is_terminal(self) -> None:
        self.create_task("CP-5")
        self.ready_task("CP-5")
        self.store.claim_task("CP-5", "worker-1")

        cancelled = self.store.transition_task(
            "CP-5", TaskState.CANCELLED, evidence=evidence("cancel"), reason="operator_cancelled"
        )

        self.assertEqual(cancelled["state"], TaskState.CANCELLED.value)
        self.assertIsNone(cancelled["claimed_by"])
        self.assertEqual(self.store.get_task("CP-5")["attempts"][0]["status"], "CANCELLED")
        conn = sqlite3.connect(self.database)
        try:
            active_locks = conn.execute(
                "SELECT COUNT(*) FROM locks WHERE task_id = ? AND released_at IS NULL", ("CP-5",)
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(active_locks, 0)
        with self.assertRaises(InvalidTransitionError):
            self.store.transition_task("CP-5", TaskState.READY, evidence=evidence("restart"))

    def test_restart_keeps_state_attempts_and_immutable_events(self) -> None:
        self.create_task("CP-6")
        self.ready_task("CP-6")
        self.store.claim_task("CP-6", "worker-1")
        event_count = len(self.store.list_events(task_id="CP-6"))

        restarted = StateStore(self.database)
        task = restarted.get_task("CP-6")

        self.assertEqual(task["state"], TaskState.RUNNING.value)
        self.assertEqual(task["attempts"][0]["attempt_number"], 1)
        self.assertEqual(len(restarted.list_events(task_id="CP-6")), event_count)
        conn = sqlite3.connect(self.database)
        try:
            event_id = conn.execute("SELECT id FROM events WHERE task_id = ? LIMIT 1", ("CP-6",)).fetchone()[0]
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE events SET actor = 'tampered' WHERE id = ?", (event_id,))
        finally:
            conn.close()
        next_state = restarted.transition_task(
            "CP-6", TaskState.SELF_TEST, evidence=evidence("after-restart")
        )
        self.assertEqual(next_state["state"], TaskState.SELF_TEST.value)

    def test_test_result_id_cannot_be_reused_for_different_evidence(self) -> None:
        self.create_task("CP-test-evidence")
        result = {
            "id": "test-result-stable-id",
            "task_id": "CP-test-evidence",
            "stage": "candidate",
            "candidate_sha": CANDIDATE_SHA,
            "test_id": "unit",
            "command": ["python", "-m", "unittest"],
            "status": "succeeded",
            "exit_code": 0,
            "duration_seconds": 1.0,
            "stdout_path": "/tmp/stdout",
            "stdout_sha256": "c" * 64,
            "stderr_path": "/tmp/stderr",
            "stderr_sha256": "d" * 64,
        }
        self.store.record_test_result(result)

        changed = {**result, "candidate_sha": "e" * 40}
        with self.assertRaises(ValidationError):
            self.store.record_test_result(changed)

    def test_configuration_snapshot_artifact_is_pre_call_idempotent_and_verified(self) -> None:
        task_id = "CP-snapshot-artifact"
        self.create_task(task_id)
        snapshot = configuration_snapshot()
        provider_callbacks: list[str] = []

        artifact = persist_execution_snapshot(
            self.store, task_id=task_id, snapshot=snapshot
        )

        def simulated_provider_call() -> None:
            self.assertIsNotNone(self.store.get_artifact(snapshot.snapshot_id))
            provider_callbacks.append("called")

        simulated_provider_call()
        duplicate = persist_execution_snapshot(
            self.store, task_id=task_id, snapshot=snapshot
        )
        restored = load_persisted_execution_snapshot(self.store, snapshot.snapshot_id)

        self.assertEqual(provider_callbacks, ["called"])
        self.assertEqual(artifact, duplicate)
        self.assertEqual(restored, snapshot)
        self.assertEqual(artifact["stage"], "pre_provider_invocation")
        self.assertEqual(artifact["payload"]["execution_id"], snapshot.execution_id)
        self.assertEqual(artifact["payload"]["invocation_id"], snapshot.invocation_id)

        conflicting = deepcopy(snapshot_to_primitive(snapshot))
        conflicting["created_at"] = "2026-08-31T12:34:57Z"
        with self.assertRaises(SnapshotError):
            persist_execution_snapshot(
                self.store, task_id=task_id, snapshot=conflicting
            )

    def test_snapshot_metadata_attachment_preserves_unknown_keys_and_is_idempotent(self) -> None:
        task_id = "CP-snapshot-metadata"
        self.create_task(task_id)
        self.ready_task(task_id)
        claim = self.store.claim_task(task_id, "worker-snapshot")
        attempt_id = claim["claim"]["attempt_id"]  # type: ignore[index]
        snapshot = configuration_snapshot()
        artifact = persist_execution_snapshot(
            self.store, task_id=task_id, snapshot=snapshot
        )
        execution = self.store.record_execution(
            task_id,
            attempt_id,
            role="implement",
            status="SUCCEEDED",
            provider="mock_b_provider",
            provider_org="mock_group_b",
            model="mock-b",
            metadata={"unrelated_existing_key": {"kept": True}},
        )

        attached = attach_execution_snapshot_to_metadata(
            self.store,
            execution_record_id=execution["id"],
            snapshot=snapshot,
            artifact=artifact,
        )
        duplicate = attach_execution_snapshot_to_metadata(
            self.store,
            execution_record_id=execution["id"],
            snapshot=snapshot,
            artifact=artifact,
        )

        self.assertEqual(attached, duplicate)
        self.assertEqual(attached["metadata"]["unrelated_existing_key"], {"kept": True})
        self.assertEqual(
            attached["metadata"]["configuration_snapshot"]["snapshot_id"],
            snapshot.snapshot_id,
        )
        encoded = str(attached["metadata"])
        for secret in (
            "FAKE_OPENAI_SECRET",
            "FAKE_ANTHROPIC_SECRET",
            "FAKE_DEEPSEEK_SECRET",
            "UNRELATED_SECRET",
        ):
            self.assertNotIn(secret, encoded)

    def test_legacy_execution_metadata_remains_readable_without_alias_inference(self) -> None:
        task_id = "CP-legacy-snapshot"
        self.create_task(task_id)
        self.ready_task(task_id)
        claim = self.store.claim_task(task_id, "worker-legacy")
        execution = self.store.record_execution(
            task_id,
            claim["claim"]["attempt_id"],  # type: ignore[index]
            role="implement",
            status="UNKNOWN",
            provider="historic-provider",
            model="historic-native-model",
            metadata={"legacy": True},
        )

        result = read_execution_snapshot_metadata(execution["metadata"])
        self.assertEqual(result.state, ExecutionSnapshotReadState.LEGACY_UNRESOLVED)
        self.assertFalse(result.automatic_redispatch_allowed)
        self.assertEqual(
            self.store.list_executions(task_id)[0]["provider"], "historic-provider"
        )

    def test_snapshot_attachment_rechecks_artifact_payload_inside_write_transaction(self) -> None:
        task_id = "CP-snapshot-attachment-toctou"
        self.create_task(task_id)
        self.ready_task(task_id)
        claim = self.store.claim_task(task_id, "worker-toctou")
        snapshot = configuration_snapshot("exec-toctou")
        artifact = persist_execution_snapshot(
            self.store, task_id=task_id, snapshot=snapshot
        )
        execution = self.store.record_execution(
            task_id,
            claim["claim"]["attempt_id"],  # type: ignore[index]
            role="implement",
            status="SUCCEEDED",
        )
        conn = sqlite3.connect(self.database)
        try:
            conn.execute(
                "UPDATE supervisor_artifacts SET payload_json = ? WHERE id = ?",
                ('{"tampered":true}', artifact["id"]),
            )
            conn.commit()
        finally:
            conn.close()

        with self.assertRaises(ValidationError):
            self.store.attach_execution_configuration_snapshot(
                execution["id"],
                snapshot=snapshot_to_primitive(snapshot),
                artifact_id=artifact["id"],
                artifact_sha256=artifact["sha256"],
                snapshot_hash=snapshot.snapshot_id.rsplit("-", 1)[-1],
            )


if __name__ == "__main__":
    unittest.main()
