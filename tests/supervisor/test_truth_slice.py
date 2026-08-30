from __future__ import annotations

import copy
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from state import StateStore, TaskState
from supervisor.demo import UPDATED_TEST, create_demo_fixture
from supervisor.supervisor import SupervisorCrash


class TruthSliceAcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.fixture = create_demo_fixture(self.temporary_directory.name)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def store(self) -> StateStore:
        return StateStore(self.fixture.database)

    def default_head(self) -> str:
        return self.fixture.supervisor()._git(
            self.fixture.repo, "rev-parse", "refs/heads/main"
        ).strip()

    def test_complete_truth_slice_reaches_done_only_after_verified_fast_forward(self) -> None:
        outcome = self.fixture.supervisor().run(self.fixture.ticket)
        store = self.store()

        self.assertEqual(outcome.state, TaskState.DONE.value)
        self.assertEqual(outcome.integrated_sha, outcome.candidate_sha)
        self.assertEqual(self.default_head(), outcome.integrated_sha)
        transitions = [
            event["to_state"]
            for event in store.list_events(task_id=self.fixture.ticket["task_id"])
            if event["event_type"] in {"task_transitioned", "task_claimed"}
        ]
        self.assertEqual(
            transitions,
            ["READY", "RUNNING", "SELF_TEST", "REVIEW", "INTEGRATION", "DONE"],
        )

        integration = store.get_integration_result(self.fixture.ticket["task_id"])
        self.assertTrue(integration["tests_passed"])
        self.assertTrue(integration["fast_forwarded"])
        self.assertTrue(integration["default_head_verified"])
        tests = store.list_test_results(self.fixture.ticket["task_id"])
        self.assertEqual([result["stage"] for result in tests], ["candidate", "integration"])
        self.assertTrue(all(result["status"] == "succeeded" for result in tests))

        executions = store.list_executions(self.fixture.ticket["task_id"])
        self.assertEqual([execution["role"] for execution in executions], ["implement", "review"])
        self.assertNotEqual(executions[0]["provider_org"], executions[1]["provider_org"])
        self.assertEqual(executions[0]["output_sha"], outcome.candidate_sha)
        self.assertTrue(all(action["status"] == "applied" for action in store.list_actions(self.fixture.ticket["task_id"])))

        worktrees = store.list_worktrees(self.fixture.ticket["task_id"])
        self.assertEqual([item["role"] for item in worktrees], ["implement", "review", "integration"])
        self.assertEqual(len({item["path"] for item in worktrees}), 3)
        self.assertTrue(worktrees[0]["branch"].startswith("task/TS-0001/exec-"))
        self.assertTrue(worktrees[1]["branch"].startswith("review/TS-0001/review-"))
        review_source = Path(worktrees[1]["path"]) / "greeting.py"
        self.assertFalse(review_source.stat().st_mode & stat.S_IWUSR)

        changed = self.fixture.supervisor()._git(
            self.fixture.repo,
            "diff",
            "--name-only",
            self.fixture.base_sha,
            outcome.integrated_sha,
        ).splitlines()
        self.assertEqual(changed, ["greeting.py", "test_greeting.py"])
        commit_body = self.fixture.supervisor()._git(
            self.fixture.repo, "show", "-s", "--format=%B", outcome.integrated_sha
        )
        self.assertIn("Orchid-Task: TS-0001", commit_body)
        self.assertIn("Orchid-Execution: exec-TS-0001-1", commit_body)

    def test_failed_candidate_test_cannot_reach_review(self) -> None:
        plan = copy.deepcopy(self.fixture.worker_plan)
        plan["writes"]["greeting.py"] = (
            "def greet(name: str) -> str:\n"
            "    return f\"Hello {name}\"\n"
        )
        plan["writes"]["test_greeting.py"] = UPDATED_TEST
        plan["commands"][0]["allow_failure"] = True

        outcome = self.fixture.supervisor(worker_plan=plan).run(self.fixture.ticket)

        self.assertEqual(outcome.state, TaskState.RETRYABLE.value)
        self.assertEqual(self.default_head(), self.fixture.base_sha)
        self.assertTrue(
            any(result["status"] == "failed" for result in self.store().list_test_results("TS-0001"))
        )
        self.assertFalse(self.store().list_reviews("TS-0001"))
        self.assertIsNone(self.store().get_integration_result("TS-0001"))

    def test_blocking_mock_review_cannot_reach_integration(self) -> None:
        review_plan = {
            "summary": "The candidate misses a required edge case.",
            "findings": [
                {
                    "contract_version": "1",
                    "finding_id": "missing-edge-case",
                    "task_id": "${task_id}",
                    "review_execution_id": "${execution_id}",
                    "candidate_sha": "${candidate_sha}",
                    "severity": "major",
                    "blocking": True,
                    "category": "tests",
                    "file": "test_greeting.py",
                    "line": 8,
                    "summary": "A required edge case is not asserted.",
                    "evidence": "The exact candidate diff has no empty-name assertion.",
                    "required_change": "Add a deterministic empty-name assertion.",
                    "acceptance_test": "Run the required unit command.",
                }
            ],
        }

        outcome = self.fixture.supervisor(review_plan=review_plan).run(self.fixture.ticket)

        self.assertEqual(outcome.state, TaskState.RETRYABLE.value)
        self.assertEqual(self.default_head(), self.fixture.base_sha)
        review = self.store().list_reviews("TS-0001")[-1]
        self.assertEqual(review["verdict"], "CHANGES_REQUESTED")
        self.assertEqual(review["blocking_count"], 1)
        self.assertIsNone(self.store().get_integration_result("TS-0001"))

    def test_mock_worker_process_timeout_is_normalized_and_not_integrated(self) -> None:
        timeout_plan = {
            "summary": "This command must time out.",
            "writes": {},
            "commands": [
                {
                    "command": [sys.executable, "-c", "import time; time.sleep(30)"],
                    "timeout_seconds": 0.05,
                }
            ],
        }

        outcome = self.fixture.supervisor(worker_plan=timeout_plan).run(self.fixture.ticket)

        self.assertEqual(outcome.state, TaskState.RETRYABLE.value)
        execution = self.store().list_executions("TS-0001")[0]
        self.assertEqual(execution["status"], "timed_out")
        self.assertEqual(execution["metadata"]["failure_kind"], "timeout")
        self.assertEqual(self.default_head(), self.fixture.base_sha)
        self.assertIsNone(self.store().get_integration_result("TS-0001"))

    def test_restart_after_self_test_resumes_without_redispatch(self) -> None:
        crashing = self.fixture.supervisor(crash_after_state="SELF_TEST")
        with self.assertRaises(SupervisorCrash):
            crashing.run(self.fixture.ticket)
        self.assertEqual(self.store().get_task("TS-0001")["state"], "SELF_TEST")

        outcome = self.fixture.supervisor().run(self.fixture.ticket)

        self.assertEqual(outcome.state, TaskState.DONE.value)
        implementation_executions = [
            execution
            for execution in self.store().list_executions("TS-0001")
            if execution["role"] == "implement"
        ]
        self.assertEqual(len(implementation_executions), 1)
        self.assertEqual(self.default_head(), outcome.integrated_sha)

    def test_stop_all_during_execution_cancels_and_never_integrates(self) -> None:
        slow_plan = {
            "summary": "Cancellation fixture.",
            "delay_seconds": 30,
            "writes": {"greeting.py": "should not be written\n"},
            "commands": [],
        }
        supervisor = self.fixture.supervisor(worker_plan=slow_plan)
        outcomes: list[object] = []
        errors: list[BaseException] = []

        def run() -> None:
            try:
                outcomes.append(supervisor.run(self.fixture.ticket))
            except BaseException as error:  # Assertion below reports unexpected thread errors.
                errors.append(error)

        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if self.store().get_task("TS-0001")["state"] == "RUNNING":
                    break
            except Exception:
                pass
            time.sleep(0.01)
        else:
            self.fail("supervisor did not enter RUNNING before STOP_ALL")

        supervisor.stop_all()
        thread.join(timeout=5)

        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        self.assertEqual(self.store().get_task("TS-0001")["state"], "CANCELLED")
        self.assertEqual(self.store().get_control_mode()["mode"], "STOPPED")
        self.assertEqual(self.default_head(), self.fixture.base_sha)
        self.assertIsNone(self.store().get_integration_result("TS-0001"))

    def test_pause_and_resume_hold_then_continue_the_ready_flow(self) -> None:
        supervisor = self.fixture.supervisor()
        supervisor.pause()
        outcomes: list[object] = []
        thread = threading.Thread(target=lambda: outcomes.append(supervisor.run(self.fixture.ticket)))
        thread.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if self.store().get_task("TS-0001")["state"] == "DRAFT":
                    break
            except Exception:
                pass
            time.sleep(0.01)
        self.assertTrue(thread.is_alive())

        supervisor.resume()
        thread.join(timeout=10)

        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes[0].state, "DONE")
        self.assertEqual([event["mode"] for event in self.store().list_control_events()], ["PAUSED", "RUNNING"])


if __name__ == "__main__":
    unittest.main()
