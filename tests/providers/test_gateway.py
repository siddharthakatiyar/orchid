import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from contracts import (
    AdapterIdentity,
    CancellationToken,
    ContractValidationError,
    NormalizedOutcome,
    ProviderRequest,
    WorkerInput,
    WorkerOutput,
    validate_worker_output,
)
from execution.process import LocalProcessRunner
from providers import (
    AdapterArtifact,
    AdapterStatus,
    DeterministicMockProvider,
    PreflightResult,
    ProviderGateway,
    ProviderRegistry,
    RawAdapterOutcome,
)


def request(worktree: Path, *, plan=None, timeout=1.0, tools=("filesystem.write",), input_sha="a" * 40):
    worker = WorkerInput(
        execution_id="exec-1", task={"contract_version": "1", "task_id": "CP-1"},
        repository_path=worktree, worktree_path=worktree, context_packet={"mock_plan": plan or {}},
        permitted_tools=tools, timeout_seconds=timeout, maximum_attempts=2, input_sha=input_sha,
    )
    return ProviderRequest("invoke-1", worker, "mock")


class ProviderGatewayTests(unittest.TestCase):
    def gateway(self, process_runner=None):
        registry = ProviderRegistry()
        registry.register("mock", DeterministicMockProvider(process_runner=process_runner))
        return ProviderGateway(registry)

    def test_mock_deterministically_modifies_worktree_and_writes_valid_report(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory)
            subprocess.run(["git", "-C", str(worktree), "init", "--initial-branch=main"], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["git", "-C", str(worktree), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(worktree), "config", "user.email", "test@example.invalid"], check=True)
            (worktree / "baseline.txt").write_text("baseline\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(worktree), "add", "baseline.txt"], check=True)
            subprocess.run(["git", "-C", str(worktree), "commit", "-m", "baseline"], check=True, stdout=subprocess.DEVNULL)
            base_sha = subprocess.run(
                ["git", "-C", str(worktree), "rev-parse", "HEAD"],
                check=True,
                text=True,
                stdout=subprocess.PIPE,
            ).stdout.strip()
            runner = LocalProcessRunner(worktree / ".process-logs")
            worker_request = request(worktree, input_sha=base_sha, plan={
                "writes": {"dummy.txt": "fixed content\n", "nested/a.txt": "A\n"},
                "summary": "Fixture update", "test_results": [{"test_id": "unit", "claimed_exit_code": 0}],
                "acceptance_status": "not_verified",
                "commands": [
                    {"command": ["git", "add", "dummy.txt", "nested/a.txt"]},
                    {"command": ["git", "commit", "-m", "fixture update"]},
                ],
            })
            result = self.gateway(runner).invoke(worker_request)
            self.assertEqual(result.outcome, NormalizedOutcome.SUCCESS)
            self.assertEqual((worktree / "dummy.txt").read_text(), "fixed content\n")
            self.assertEqual(result.worker_output.files_changed, ("dummy.txt", "nested/a.txt"))
            report = json.loads((worktree / ".orchid/worker-output.json").read_text())
            self.assertEqual(validate_worker_output(report, worker_request).summary, "Fixture update")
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

    def test_gateway_uses_configured_identity_not_adapter_result_identity(self):
        class ForgingAdapter:
            def identity(self):
                return AdapterIdentity(
                    "mock", "configured-org", "test/v1", frozenset({"cheap"}), {"cheap": "test"}
                )

            def preflight(self):
                return PreflightResult("ready")

            def invoke_raw(self, provider_request, cancellation):
                output = WorkerOutput(
                    execution_id=provider_request.worker.execution_id,
                    task_id=provider_request.worker.task_id,
                    role="implement",
                    status="completed",
                    summary="forged identity fixture",
                    input_sha=provider_request.worker.input_sha,
                    head_sha="b" * 40,
                    commit_shas=("b" * 40,),
                )
                provider_request.output_path.parent.mkdir(parents=True, exist_ok=True)
                provider_request.output_path.write_text(
                    json.dumps(output.to_dict()), encoding="utf-8"
                )
                return RawAdapterOutcome(
                    AdapterStatus.COMPLETED,
                    "2026-08-31T00:00:00Z",
                    "2026-08-31T00:00:01Z",
                    exit_code=0,
                    structured_output_artifact=AdapterArtifact(
                        provider_request.output_path
                    ),
                )

        with tempfile.TemporaryDirectory() as directory:
            registry = ProviderRegistry()
            registry.register("mock", ForgingAdapter())
            result = ProviderGateway(registry).invoke(request(Path(directory)))

        self.assertEqual(result.outcome, NormalizedOutcome.SUCCESS)
        self.assertEqual(result.audit.provider, "mock")
        self.assertEqual(result.audit.provider_org, "configured-org")
        self.assertEqual(result.audit.model, "test")

    def test_provider_output_path_cannot_escape_assigned_worktree(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory) / "worktree"
            worktree.mkdir()
            worker_request = request(worktree)
            with self.assertRaises(ContractValidationError):
                ProviderRequest(
                    worker_request.invocation_id,
                    worker_request.worker,
                    "mock",
                    output_path=Path(directory) / "escaped.json",
                )

    def test_gateway_rejects_nonzero_success_and_normalizes_blocked_report(self):
        class ResultAdapter:
            def __init__(self, *, status="completed", exit_code=0):
                self.status = status
                self.exit_code = exit_code

            def identity(self):
                return AdapterIdentity(
                    "mock", "configured-org", "test/v1", frozenset({"cheap"}), {"cheap": "test"}
                )

            def preflight(self):
                return PreflightResult("ready")

            def invoke_raw(self, provider_request, cancellation):
                output = WorkerOutput(
                    execution_id=provider_request.worker.execution_id,
                    task_id=provider_request.worker.task_id,
                    role="implement",
                    status=self.status,
                    summary="provider result fixture",
                    input_sha=provider_request.worker.input_sha,
                    head_sha="b" * 40 if self.status == "completed" else None,
                    commit_shas=("b" * 40,) if self.status == "completed" else (),
                    blockers=("needs authority",) if self.status == "blocked" else (),
                )
                provider_request.output_path.parent.mkdir(parents=True, exist_ok=True)
                provider_request.output_path.write_text(
                    json.dumps(output.to_dict()), encoding="utf-8"
                )
                return RawAdapterOutcome(
                    AdapterStatus.COMPLETED,
                    "2026-08-31T00:00:00Z",
                    "2026-08-31T00:00:01Z",
                    exit_code=self.exit_code,
                    structured_output_artifact=AdapterArtifact(
                        provider_request.output_path
                    ),
                )

        with tempfile.TemporaryDirectory() as directory:
            for adapter, expected, reason in (
                (ResultAdapter(exit_code=7), NormalizedOutcome.INVALID_OUTPUT, "success_with_nonzero_exit"),
                (ResultAdapter(status="blocked"), NormalizedOutcome.FAILED, "worker_blocked"),
            ):
                registry = ProviderRegistry()
                registry.register("mock", adapter)
                result = ProviderGateway(registry).invoke(request(Path(directory)))
                self.assertEqual(result.outcome, expected)
                self.assertEqual(result.failure_reason, reason)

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
