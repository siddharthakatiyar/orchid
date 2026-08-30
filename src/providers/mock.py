"""Deterministic provider for gateway and orchestration fixtures only."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from contracts import (
    AdapterIdentity,
    AuditMetadata,
    CancellationToken,
    NormalizedOutcome,
    ProviderExecutionResult,
    ProviderRequest,
    WorkerOutput,
)
from .base import PreflightResult


class DeterministicMockProvider:
    """Writes exact fixture content declared in ``context_packet.mock_plan``.

    The plan is data, never generated behavior: ``writes`` maps repository-relative paths to
    UTF-8 text, and optional ``delay_seconds`` makes timeout/cancellation tests deterministic.
    """

    def __init__(self, name: str = "mock", provider_org: str = "orchid-fixture", model: str = "deterministic-v1") -> None:
        self._identity = AdapterIdentity(name, provider_org, "mock/v1", frozenset({"cheap", "strong"}), {"cheap": model, "strong": model})

    def identity(self) -> AdapterIdentity:
        return self._identity

    def preflight(self) -> PreflightResult:
        return PreflightResult("ready")

    def invoke(self, request: ProviderRequest, cancellation: CancellationToken) -> ProviderExecutionResult:
        audit = AuditMetadata.for_request(request, self._identity)
        plan = request.worker.context_packet.get("mock_plan", {})
        if not isinstance(plan, Mapping):
            return ProviderExecutionResult(NormalizedOutcome.INVALID_OUTPUT, audit, failure_reason="mock_plan_not_object")
        delay = float(plan.get("delay_seconds", 0))
        while delay > 0:
            if cancellation.cancelled:
                return ProviderExecutionResult(NormalizedOutcome.CANCELLED, audit, failure_reason="cancelled")
            interval = min(delay, 0.01)
            time.sleep(interval)
            delay -= interval
        if cancellation.cancelled:
            return ProviderExecutionResult(NormalizedOutcome.CANCELLED, audit, failure_reason="cancelled")
        requested_outcome = plan.get("outcome", "SUCCESS")
        if requested_outcome != "SUCCESS":
            try:
                outcome = NormalizedOutcome(requested_outcome)
            except ValueError:
                return ProviderExecutionResult(NormalizedOutcome.INVALID_OUTPUT, audit, failure_reason="unknown_mock_outcome")
            return ProviderExecutionResult(outcome, audit, failure_reason=plan.get("failure_reason", "mocked_failure"))
        writes = plan.get("writes", {})
        if not isinstance(writes, Mapping):
            return ProviderExecutionResult(NormalizedOutcome.INVALID_OUTPUT, audit, failure_reason="mock_writes_not_object")
        if writes and "filesystem.write" not in request.worker.permitted_tools:
            return ProviderExecutionResult(NormalizedOutcome.NEEDS_HUMAN, audit, failure_reason="write_tool_not_permitted")
        changed: list[str] = []
        root = request.worker.worktree_path.resolve()
        for relative, content in sorted(writes.items()):
            target = (root / str(relative)).resolve()
            if root not in target.parents and target != root:
                return ProviderExecutionResult(NormalizedOutcome.INVALID_OUTPUT, audit, failure_reason="mock_write_escapes_worktree")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")
            changed.append(target.relative_to(root).as_posix())
        metadata = {"provider": self._identity.provider, "model": self._identity.model_by_class[request.model_class], "deterministic": True}
        output = WorkerOutput(
            execution_id=request.worker.execution_id, task_id=request.worker.task_id, role=request.worker.role,
            status="completed", summary=str(plan.get("summary", "Applied deterministic mock plan.")), files_changed=tuple(changed),
            commands_executed=tuple(plan.get("commands_executed", [])), test_results=tuple(plan.get("test_results", [])),
            assumptions=tuple(plan.get("assumptions", [])), unresolved_risks=tuple(plan.get("unresolved_risks", [])),
            acceptance_status=str(plan.get("acceptance_status", "not_verified")), logs_artifacts={}, provider_metadata=metadata,
            input_sha=request.worker.input_sha,
        )
        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        request.output_path.write_text(json.dumps(output.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return ProviderExecutionResult(NormalizedOutcome.SUCCESS, audit, worker_output=output, exit_code=0)
