"""Deterministic provider for gateway and orchestration fixtures only."""

from __future__ import annotations

import json
import subprocess
import time
from copy import deepcopy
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
from execution.process import LocalProcessRunner, ProcessState


class DeterministicMockProvider:
    """Writes exact fixture content declared in ``context_packet.mock_plan``.

    The plan is data, never generated behavior: ``writes`` maps repository-relative paths to
    UTF-8 text, and optional ``delay_seconds`` makes timeout/cancellation tests deterministic.
    """

    def __init__(
        self,
        name: str = "mock",
        provider_org: str = "orchid-fixture",
        model: str = "deterministic-v1",
        *,
        process_runner: LocalProcessRunner | None = None,
        plan: Mapping[str, Any] | None = None,
    ) -> None:
        self._identity = AdapterIdentity(name, provider_org, "mock/v1", frozenset({"cheap", "strong"}), {"cheap": model, "strong": model})
        self._process_runner = process_runner
        self._configured_plan = None if plan is None else deepcopy(dict(plan))

    def identity(self) -> AdapterIdentity:
        return self._identity

    def preflight(self) -> PreflightResult:
        return PreflightResult("ready")

    def invoke(self, request: ProviderRequest, cancellation: CancellationToken) -> ProviderExecutionResult:
        return self._invoke(request, cancellation, child_environment=None)

    def invoke_with_environment(
        self,
        request: ProviderRequest,
        cancellation: CancellationToken,
        child_environment: Mapping[str, str],
    ) -> ProviderExecutionResult:
        """Configured provider entry point requiring a complete explicit environment."""

        return self._invoke(
            request, cancellation, child_environment=dict(child_environment)
        )

    def _invoke(
        self,
        request: ProviderRequest,
        cancellation: CancellationToken,
        *,
        child_environment: Mapping[str, str] | None,
    ) -> ProviderExecutionResult:
        audit = AuditMetadata.for_request(request, self._identity)
        plan = (
            self._configured_plan
            if self._configured_plan is not None
            else request.worker.context_packet.get("mock_plan", {})
        )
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

        command_results: list[dict[str, Any]] = []
        stdout_path = None
        stderr_path = None
        commands = plan.get("commands", [])
        if not isinstance(commands, (list, tuple)):
            return ProviderExecutionResult(NormalizedOutcome.INVALID_OUTPUT, audit, failure_reason="mock_commands_not_list")
        if commands and self._process_runner is None:
            return ProviderExecutionResult(NormalizedOutcome.FAILED, audit, failure_reason="mock_process_runner_missing")
        for index, raw_command in enumerate(commands, start=1):
            if isinstance(raw_command, (list, tuple)):
                command = raw_command
                command_timeout = request.worker.timeout_seconds
                allow_failure = False
                test_id = None
            elif isinstance(raw_command, Mapping):
                command = raw_command.get("command")
                command_timeout = float(raw_command.get("timeout_seconds", request.worker.timeout_seconds))
                allow_failure = raw_command.get("allow_failure") is True
                test_id = raw_command.get("test_id")
            else:
                return ProviderExecutionResult(NormalizedOutcome.INVALID_OUTPUT, audit, failure_reason="mock_command_not_argv")
            if not isinstance(command, (list, tuple)) or not command or not all(isinstance(arg, str) and arg for arg in command):
                return ProviderExecutionResult(NormalizedOutcome.INVALID_OUTPUT, audit, failure_reason="mock_command_not_argv")
            expanded = tuple(
                argument.replace("${execution_id}", request.worker.execution_id)
                .replace("${task_id}", request.worker.task_id)
                for argument in command
            )
            assert self._process_runner is not None
            handle = self._process_runner.start(
                expanded,
                cwd=root,
                timeout_seconds=command_timeout,
                environment=child_environment,
                inherit_ambient_environment=child_environment is None,
            )
            while True:
                result = self._process_runner.poll(handle)
                if result is not None:
                    break
                if cancellation.cancelled:
                    result = self._process_runner.cancel(handle)
                    break
                time.sleep(0.01)
            stdout_path = result.stdout_path
            stderr_path = result.stderr_path
            command_result = {
                "command": list(expanded),
                "exit_code": result.exit_code,
                "status": result.state.value,
            }
            if test_id is not None:
                command_result["test_id"] = str(test_id)
                command_result["claimed_exit_code"] = result.exit_code
            command_results.append(command_result)
            if result.state is ProcessState.TIMED_OUT:
                return ProviderExecutionResult(
                    NormalizedOutcome.TIMEOUT,
                    audit,
                    failure_reason=f"mock_command_{index}_timeout",
                    exit_code=result.exit_code,
                    stdout_path=result.stdout_path,
                    stderr_path=result.stderr_path,
                )
            if result.state is ProcessState.CANCELLED:
                return ProviderExecutionResult(
                    NormalizedOutcome.CANCELLED,
                    audit,
                    failure_reason="cancelled",
                    exit_code=result.exit_code,
                    stdout_path=result.stdout_path,
                    stderr_path=result.stderr_path,
                )
            if result.state is not ProcessState.SUCCEEDED and not allow_failure:
                return ProviderExecutionResult(
                    NormalizedOutcome.FAILED,
                    audit,
                    failure_reason=f"mock_command_{index}_failed",
                    exit_code=result.exit_code,
                    stdout_path=result.stdout_path,
                    stderr_path=result.stderr_path,
                )

        head_sha = request.worker.candidate_sha or request.worker.input_sha
        commit_shas: tuple[str, ...] = ()
        try:
            head_sha = self._git(root, "rev-parse", "HEAD", environment=child_environment).strip()
            input_sha = request.worker.input_sha
            if input_sha and head_sha != input_sha:
                commit_shas = tuple(
                    line
                    for line in self._git(
                        root,
                        "rev-list",
                        "--reverse",
                        f"{input_sha}..{head_sha}",
                        environment=child_environment,
                    ).splitlines()
                    if line
                )
                changed = [
                    line
                    for line in self._git(
                        root,
                        "diff",
                        "--name-only",
                        input_sha,
                        head_sha,
                        environment=child_environment,
                    ).splitlines()
                    if line
                ]
        except RuntimeError:
            # Lightweight gateway unit fixtures need not be Git repositories;
            # the supervisor verifier never accepts this fallback as a candidate.
            pass
        tests_claimed = tuple(
            result for result in command_results if result.get("test_id") is not None
        ) or tuple(plan.get("test_results", []))
        output = WorkerOutput(
            execution_id=request.worker.execution_id, task_id=request.worker.task_id, role=request.worker.role,
            status="completed", summary=str(plan.get("summary", "Applied deterministic mock plan.")), files_changed=tuple(changed),
            commands_executed=tuple(command_results or plan.get("commands_executed", [])), test_results=tests_claimed,
            assumptions=tuple(plan.get("assumptions", [])), unresolved_risks=tuple(plan.get("unresolved_risks", [])),
            acceptance_status=str(plan.get("acceptance_status", "not_verified")), logs_artifacts={}, provider_metadata={},
            input_sha=request.worker.input_sha, head_sha=head_sha, commit_shas=commit_shas,
            requirements_addressed=tuple(plan.get("requirements_addressed", request.worker.task.get("requirements", []))),
            findings=tuple(
                self._expand_fixture_value(finding, request)
                for finding in plan.get("findings", [])
            ), blockers=tuple(plan.get("blockers", [])),
            open_questions=tuple(plan.get("open_questions", [])),
        )
        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        request.output_path.write_text(json.dumps(output.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return ProviderExecutionResult(
            NormalizedOutcome.SUCCESS,
            audit,
            worker_output=output,
            exit_code=0,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
        )

    @staticmethod
    def _git(
        root: Path, *args: str, environment: Mapping[str, str] | None = None
    ) -> str:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=None if environment is None else dict(environment),
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())
        return result.stdout

    @classmethod
    def _expand_fixture_value(cls, value: Any, request: ProviderRequest) -> Any:
        replacements = {
            "${execution_id}": request.worker.execution_id,
            "${task_id}": request.worker.task_id,
            "${candidate_sha}": request.worker.candidate_sha or "",
        }
        if isinstance(value, str):
            for marker, replacement in replacements.items():
                value = value.replace(marker, replacement)
            return value
        if isinstance(value, Mapping):
            return {key: cls._expand_fixture_value(child, request) for key, child in value.items()}
        if isinstance(value, list):
            return [cls._expand_fixture_value(child, request) for child in value]
        return value
