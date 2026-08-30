import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from contracts import CancellationToken, NormalizedOutcome, ProviderRequest, WorkerInput, validate_worker_output
from providers import DeterministicMockProvider, ProviderGateway, ProviderRegistry


def request(worktree: Path, *, plan=None, timeout=1.0, tools=("filesystem.write",)):
    worker = WorkerInput(
        execution_id="exec-1", task={"contract_version": "1", "task_id": "CP-1"},
        repository_path=worktree, worktree_path=worktree, context_packet={"mock_plan": plan or {}},
        permitted_tools=tools, timeout_seconds=timeout, maximum_attempts=2, input_sha="a" * 40,
    )
    return ProviderRequest("invoke-1", worker, "mock")


class ProviderGatewayTests(unittest.TestCase):
    def gateway(self):
        registry = ProviderRegistry()
        registry.register("mock", DeterministicMockProvider())
        return ProviderGateway(registry)

    def test_mock_deterministically_modifies_worktree_and_writes_valid_report(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory)
            result = self.gateway().invoke(request(worktree, plan={
                "writes": {"dummy.txt": "fixed content\n", "nested/a.txt": "A\n"},
                "summary": "Fixture update", "test_results": [{"test_id": "unit", "claimed_exit_code": 0}],
                "acceptance_status": "not_verified",
            }))
            self.assertEqual(result.outcome, NormalizedOutcome.SUCCESS)
            self.assertEqual((worktree / "dummy.txt").read_text(), "fixed content\n")
            self.assertEqual(result.worker_output.files_changed, ("dummy.txt", "nested/a.txt"))
            report = json.loads((worktree / ".orchid/worker-output.json").read_text())
            self.assertEqual(validate_worker_output(report, request(worktree)).summary, "Fixture update")
            self.assertEqual(result.audit.provider_org, "orchid-fixture")

    def test_missing_provider_needs_human_without_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            worker_request = request(Path(directory))
            missing = ProviderRequest(worker_request.invocation_id, worker_request.worker, "codex")
            result = ProviderGateway(ProviderRegistry()).invoke(missing)
            self.assertEqual(result.outcome, NormalizedOutcome.NEEDS_HUMAN)
            self.assertEqual(result.failure_reason, "provider_not_registered")

    def test_gateway_deadline_signals_cooperative_cancellation(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.gateway().invoke(request(Path(directory), plan={"delay_seconds": 0.2}, timeout=0.02))
            self.assertEqual(result.outcome, NormalizedOutcome.TIMEOUT)

    def test_write_permission_is_enforced(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.gateway().invoke(request(Path(directory), plan={"writes": {"x": "x"}}, tools=()))
            self.assertEqual(result.outcome, NormalizedOutcome.NEEDS_HUMAN)
            self.assertFalse((Path(directory) / "x").exists())

    def test_invalid_report_is_not_success(self):
        payload = {"contract_version": "1", "schema": "worker_output/v1"}
        with self.assertRaises(ValueError):
            validate_worker_output(payload)


if __name__ == "__main__":
    unittest.main()
