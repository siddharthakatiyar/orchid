"""Exact-SHA deterministic candidate and integration verification."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from contracts import CancellationToken, WorkerOutput, path_matches
from execution.process import LocalProcessRunner, ProcessState
from policy.model import ActionRequest, evaluate
from state import StateStore

from .contextos_provider import provider_from_policy
from .dependency_cache import DependencyCacheError, DependencyCacheManager
from .test_selection import TestSelectionPlan, select_tests


GO_SUITE = ("go", "test", "-mod=readonly", "-count=1", "./...")


@dataclass(frozen=True)
class VerificationResult:
    candidate_sha: str
    passed: bool
    checks: tuple[Mapping[str, Any], ...]
    tests: tuple[Mapping[str, Any], ...]
    changed_files: tuple[str, ...]
    test_selection: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if self.test_selection is None:
            data.pop("test_selection", None)
        return data


def _check_formatter(row):
    command = row.get("command") or []
    if command and Path(command[0]).name == "gofmt" and "-l" in command and row["status"] == "succeeded":
        output = row.get("stdout_path")
        if not output or not Path(output).is_file() or Path(output).stat().st_size:
            return {**row, "status": "failed"}
    return row


class DeterministicVerifier:
    """Verify repository facts independently of a worker's claims."""

    def __init__(
        self,
        store: StateStore,
        runner: LocalProcessRunner,
        *,
        context_provider: Any = None,
        dependency_cache_root: str | Path | None = None,
    ) -> None:
        self.store = store
        self.runner = runner
        self.contained_tests = None
        self.child_environment: Mapping[str, str] | None = None
        self.context_provider = context_provider
        self.dependency_cache_root = (
            Path(dependency_cache_root).resolve() if dependency_cache_root is not None else None
        )
        self._last_test_selection: dict[str, Any] | None = None

    def verify_candidate(
        self,
        task: Mapping[str, Any],
        *,
        execution_id: str,
        worktree: Path,
        worker_output: WorkerOutput,
        cancellation: CancellationToken,
        execution_ids: tuple[str, ...] = (),
        report_execution_id: str | None = None,
        revision_base: str | None = None,
    ) -> VerificationResult:
        """``execution_ids``: further execution ids of the same attempt (an implementer reroute continues the attempt as
        ``<execution_id>-r<n>``, whose worker writes its own id into ``${execution_id}`` trailers); a trailer naming any of
        them, or ``execution_id`` itself, is accepted, since every slot's commits are part of the candidate.

        ``report_execution_id``: the slot that settled the attempt (default ``execution_id``). Only that slot's worker
        report is accepted: a report an earlier, interrupted slot left behind is stale."""

        base_sha = str(task["base_sha"])
        start = revision_base or base_sha
        accepted_ids = (execution_id, *(item for item in execution_ids if item != execution_id))
        head_sha = self._git(worktree, "rev-parse", "HEAD").strip()
        checks: list[dict[str, Any]] = []

        def check(name: str, passed: bool, details: Any) -> None:
            checks.append({"name": name, "passed": bool(passed), "details": details})

        exists = self._git_status(worktree, "cat-file", "-e", f"{head_sha}^{{commit}}") == 0
        descends = self._git_status(worktree, "merge-base", "--is-ancestor", base_sha, head_sha) == 0
        if start != base_sha:
            descends = (descends and start != head_sha
                        and self._git_status(worktree, "merge-base", "--is-ancestor", base_sha, start) == 0
                        and self._git_status(worktree, "merge-base", "--is-ancestor", start, head_sha) == 0)
        check("candidate_commit", exists and descends, {"base_sha": base_sha, "head_sha": head_sha})

        commit_shas = tuple(
            line
            for line in self._git(worktree, "rev-list", "--reverse", f"{start}..{head_sha}").splitlines()
            if line
        )
        required_commit = task["required_commit"]
        commit_ok = len(commit_shas) >= int(required_commit["minimum_count"])
        commit_details: list[dict[str, Any]] = []
        for commit_sha in commit_shas:
            subject = self._git(worktree, "show", "-s", "--format=%s", commit_sha).strip()
            body = self._git(worktree, "show", "-s", "--format=%B", commit_sha)
            subject_ok = subject == required_commit["message_subject"]
            trailers_ok = True
            expected_trailers: dict[str, str] = {}
            lines = body.splitlines()
            for key, raw_value in required_commit["trailers"].items():
                candidates = [str(raw_value).replace("${execution_id}", item) for item in accepted_ids]
                expected = next((value for value in candidates if f"{key}: {value}" in lines), candidates[0])
                expected_trailers[key] = expected
                if f"{key}: {expected}" not in lines:
                    trailers_ok = False
            commit_ok = commit_ok and subject_ok and trailers_ok
            commit_details.append(
                {
                    "sha": commit_sha,
                    "subject": subject,
                    "subject_ok": subject_ok,
                    "trailers_ok": trailers_ok,
                    "expected_trailers": expected_trailers,
                }
            )
        check("required_commits", commit_ok, commit_details)

        changed_files = self.changed_files(worktree, base_sha, head_sha)
        # Validate the new worker report against its delta, but enforce scope and frozen paths
        # against both the delta and the full candidate relative to the original ticket.
        delta = changed_files if start == base_sha else self.changed_files(worktree, start, head_sha)
        scoped = sorted(set(changed_files).union(delta))
        scope_violations = [
            path
            for path in scoped
            if not path_matches(path, list(task["owned_files"]))
            or path_matches(path, list(task["prohibited_files"]))
        ]
        status_lines = self._git(
            worktree, "status", "--porcelain=v1", "--untracked-files=all"
        ).splitlines()
        unexpected_untracked = [
            line[3:]
            for line in status_lines
            if line.startswith("?? ")
            and line[3:] != task["required_report"]["relative_path"]
        ]
        check(
            "owned_scope",
            not scope_violations and not unexpected_untracked,
            {
                "changed_files": list(changed_files),
                "violations": scope_violations,
                "unexpected_untracked": unexpected_untracked,
            },
        )

        frozen_changed: list[str] = []
        for interface in task["frozen_interfaces"]:
            for location in interface["locations"]:
                if location in scoped:
                    frozen_changed.append(location)
        check("frozen_interfaces", not frozen_changed, {"changed": frozen_changed})

        report_ok = (
            worker_output.execution_id == (report_execution_id or execution_id)
            and worker_output.task_id == task["task_id"]
            and worker_output.role in {"implement", "revise"}
            and worker_output.status == "completed"
            and worker_output.input_sha == start
            and worker_output.head_sha == head_sha
            and tuple(worker_output.commit_shas) == commit_shas
            and (
                sorted(worker_output.files_changed) == sorted(delta)
                # a worker that reports the destination only of a rename (``git diff --name-only``'s default) still
                # matches; the scope checks above always saw both ends
                or sorted(worker_output.files_changed) == sorted(self.changed_files(worktree, start, head_sha, renames=True))
            )
        )
        check(
            "worker_report",
            report_ok,
            {
                "reported_head_sha": worker_output.head_sha,
                "observed_head_sha": head_sha,
                "reported_changed_files": list(worker_output.files_changed),
            },
        )

        structural_passed = all(item["passed"] for item in checks)
        self._last_test_selection = None
        tests = (
            self.run_required_tests(
                task,
                stage="candidate",
                candidate_sha=head_sha,
                worktree=worktree,
                cancellation=cancellation,
                changed_files=changed_files,
            )
            if structural_passed
            else []
        )
        return VerificationResult(
            candidate_sha=head_sha,
            passed=(structural_passed and bool(tests) and all(test["status"] == "succeeded" for test in tests)
                    and {t["test_id"] for t in task["required_tests"] if t["required"]} == {t["test_id"] for t in tests}),
            checks=tuple(checks),
            tests=tuple(tests),
            changed_files=changed_files,
            test_selection=self._last_test_selection,
        )

    def run_required_tests(
        self,
        task: Mapping[str, Any],
        *,
        stage: str,
        candidate_sha: str,
        worktree: Path,
        cancellation: CancellationToken,
        changed_files: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Run or recover every required test result in contract order."""

        if self.contained_tests is not None:
            results = self.contained_tests(task, stage=stage, candidate_sha=candidate_sha,
                                           worktree=worktree, cancellation=cancellation)
            return [_check_formatter(row) for row in results]

        policy_record = self._project_policy(task)
        policy = None if policy_record is None else policy_record.policy
        selection_plan: TestSelectionPlan | None = None
        if policy is not None and policy.test_selection is not None and policy.test_selection.enabled:
            selection_plan = self._resolve_test_selection(
                task,
                stage=stage,
                candidate_sha=candidate_sha,
                worktree=worktree,
                changed_files=changed_files,
                policy=policy,
            )
            self._last_test_selection = selection_plan.to_dict()

        cache_manager: DependencyCacheManager | None = None
        cache_lease = None
        cache_env: Mapping[str, str] | None = None
        if policy is not None and policy.dependency_cache is not None and policy.dependency_cache.enabled:
            dep_cfg = policy.dependency_cache
            cache_root = self.dependency_cache_root or (self.runner.log_root.parent / "caches")
            try:
                cache_manager = DependencyCacheManager(cache_root)
                cache_lease = cache_manager.prepare(
                    str(task["project_id"]),
                    worktree,
                    stage=stage,
                    ecosystems=dep_cfg.ecosystems,
                    max_bytes=dep_cfg.max_bytes,
                )
                cache_env = cache_lease.env
            except (DependencyCacheError, OSError):
                # Degrade cleanly to an uncached run rather than aborting verification.
                cache_manager = None
                cache_lease = None
                cache_env = None

        existing = {
            result["test_id"]: result
            for result in self.store.list_test_results(
                str(task["task_id"]), stage=stage, candidate_sha=candidate_sha
            )
        }
        results: list[dict[str, Any]] = []
        try:
            for test in task["required_tests"]:
                if not test["required"]:
                    continue
                test_id = str(test["test_id"])
                command = (
                    selection_plan.command_for(test_id, test["command"])
                    if selection_plan is not None
                    else list(test["command"])
                )
                if test_id in existing:
                    recovered = existing[test_id]
                    if list(recovered["command"]) != command:
                        raise RuntimeError(
                            f"persisted test command does not match ticket for {stage}:{test_id}"
                        )
                    for path_key, hash_key in (
                        ("stdout_path", "stdout_sha256"),
                        ("stderr_path", "stderr_sha256"),
                    ):
                        if self.file_sha256(recovered[path_key]) != recovered[hash_key]:
                            raise RuntimeError(
                                f"persisted test artifact hash mismatch for {stage}:{test_id}"
                            )
                    results.append(_check_formatter(recovered))
                    continue
                if cancellation.cancelled:
                    break
                reruns = 0 if policy is None else policy.flaky_reruns
                if not reruns:
                    process_result = self._run_test_once(
                        command, test, worktree, cancellation, extra_environment=cache_env
                    )
                    results.append(self.store.record_test_result(self._result_row(
                        task, stage, candidate_sha, test_id, command, self._attempt_view(process_result))))
                    if results[-1]["status"] != ProcessState.SUCCEEDED.value:
                        break
                    continue
                attempts = self._attempts_with_reruns(
                    task, test, stage=stage, candidate_sha=candidate_sha, worktree=worktree,
                    cancellation=cancellation, reruns=reruns, command=command, extra_environment=cache_env,
                )
                if not attempts:  # cancelled before the first attempt: nothing ran
                    break
                final = attempts[-1]
                no_evidence = None
                if final["status"] == "interrupted":
                    # An interrupted attempt never passes. The result row carries the newest attempt that has logs.
                    logged = [a for a in attempts if a.get("stdout_path")]
                    if logged:
                        final = {**logged[-1], "status": ProcessState.FAILED.value}
                    elif cancellation.cancelled:
                        break  # cancelled with no completed attempt: nothing to record, nothing passed
                    else:
                        # Every reserved attempt was interrupted before it completed (crashes on each restart). The gate must
                        # fail closed and visibly rather than raise on every restart and strand the task in its stage.
                        final = self._interrupted_view(stage, candidate_sha, test_id)
                        no_evidence = (
                            f"every reserved attempt of {test_id} was interrupted before it completed; no evidence exists"
                        )
                row = self._result_row(task, stage, candidate_sha, test_id, command, final)
                if len(attempts) > 1 or no_evidence:
                    # The verdict (artifact + event) and the test result that lets the gate proceed commit together,
                    # so a crash can never leave one without the other.
                    recorded = self.store.atomically(
                        lambda: self._commit_rerun(task, row, stage=stage, candidate_sha=candidate_sha, test_id=test_id,
                                                   attempts=attempts, reruns=reruns, reason=no_evidence)
                    )
                else:
                    recorded = self.store.record_test_result(row)
                results.append(recorded)
                if recorded["status"] != ProcessState.SUCCEEDED.value:
                    break
        finally:
            if cache_manager is not None and cache_lease is not None:
                try:
                    cache_manager.release(cache_lease)
                except (DependencyCacheError, OSError):
                    pass
                if policy is not None and policy.dependency_cache is not None:
                    try:
                        cache_manager.prune(
                            str(task["project_id"]),
                            max_bytes=policy.dependency_cache.max_bytes,
                            protect=cache_lease.protected_keys,
                        )
                    except (DependencyCacheError, OSError):
                        pass
        return results

    def _interrupted_view(self, stage: str, candidate_sha: str, test_id: str) -> dict[str, Any]:
        """A failed result with honest, hashed placeholder logs for a test none of whose attempts completed."""

        directory = self.runner.log_root / f"interrupted-{self._key(test_id)}-{stage}-{candidate_sha[:12]}"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        stdout, stderr = directory / "stdout.log", directory / "stderr.log"
        for path, text in ((stdout, f"no attempt of {test_id} completed: every reserved attempt was interrupted\n"),
                           (stderr, "")):
            if not path.exists():
                path.write_text(text, encoding="utf-8")
        return {"status": ProcessState.FAILED.value, "exit_code": None, "duration_seconds": 0.0,
                "stdout_path": str(stdout), "stderr_path": str(stderr)}

    @staticmethod
    def _attempt_view(process_result: Any) -> dict[str, Any]:
        return {
            "status": process_result.state.value,
            "exit_code": process_result.exit_code,
            "duration_seconds": process_result.duration_seconds,
            "stdout_path": str(process_result.stdout_path),
            "stderr_path": str(process_result.stderr_path),
        }

    def _result_row(self, task, stage, candidate_sha, test_id, command, view: Mapping[str, Any]) -> dict[str, Any]:
        return _check_formatter({
            "id": f"test-{task['task_id']}-{stage}-{candidate_sha}-{test_id}",
            "task_id": task["task_id"],
            "stage": stage,
            "candidate_sha": candidate_sha,
            "test_id": test_id,
            "command": list(command),
            "status": view["status"],
            "exit_code": view["exit_code"],
            "duration_seconds": view["duration_seconds"],
            "stdout_path": str(view["stdout_path"]),
            "stdout_sha256": view.get("stdout_sha256") or self.file_sha256(view["stdout_path"]),
            "stderr_path": str(view["stderr_path"]),
            "stderr_sha256": view.get("stderr_sha256") or self.file_sha256(view["stderr_path"]),
        })

    @staticmethod
    def _key(test_id: str) -> str:
        return hashlib.sha256(test_id.encode("utf-8")).hexdigest()[:16]

    def _attempts_with_reruns(
        self, task, test, *, stage, candidate_sha, worktree, cancellation, reruns,
        command: Sequence[str] | None = None,
        extra_environment: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Run the test; on failure rerun the **whole, unchanged command** at most ``reruns`` times.

        No case selection is ever used: a flaky pass needs one complete rerun of the original command to pass. Failing
        ids found in a failed run's output are evidence only. An attempt is *reserved* durably (``test_attempt_reservation``)
        before it launches and completed afterwards (``test_attempt``). After a restart a reservation without a
        completion is an interrupted attempt: it stays spent (never replenished) and counts as not passed. Recovered
        attempt logs are re-hashed against their recorded hashes; a mismatch fails closed.
        """

        task_id, test_id = str(task["task_id"]), str(test["test_id"])
        prefix = f"attempt-{task_id}-{stage}-{candidate_sha}-{self._key(test_id)}-"
        stored = [a for a in self.store.list_artifacts(task_id) if a["id"].startswith(prefix)]
        reserved = {int(a["payload"]["attempt"]) for a in stored if a["kind"] == "test_attempt_reservation"}
        completed = {int(a["payload"]["attempt"]): dict(a["payload"]) for a in stored if a["kind"] == "test_attempt"}
        attempts: list[dict[str, Any]] = []
        for number in sorted(reserved | set(completed)):
            if number in completed:
                view = completed[number]
                for path_key, hash_key in (("stdout_path", "stdout_sha256"), ("stderr_path", "stderr_sha256")):
                    try:
                        actual = self.file_sha256(view[path_key])
                    except OSError:
                        actual = None
                    if actual != view[hash_key]:
                        raise RuntimeError(f"persisted test attempt hash mismatch for {stage}:{test_id}#{number}")
                attempts.append(view)
            else:
                attempts.append({"attempt": number, "test_id": test_id, "status": "interrupted", "exit_code": None,
                                 "duration_seconds": None, "stdout_path": None, "stderr_path": None,
                                 "stdout_sha256": None, "stderr_sha256": None, "failed_ids": []})
        bad = (ProcessState.FAILED.value, "interrupted")
        while (
            (not attempts or (attempts[-1]["status"] in bad and len(attempts) <= reruns))
            and not cancellation.cancelled
        ):
            number = (attempts[-1]["attempt"] if attempts else 0) + 1
            self.store.record_artifact(  # reserve before launch: a crash after this point still spends the attempt
                artifact_id=f"{prefix}{number}-reserved", task_id=task_id, kind="test_attempt_reservation",
                stage=stage, git_sha=candidate_sha,
                sha256=hashlib.sha256(f"{prefix}{number}".encode()).hexdigest(),
                payload={"attempt": number, "test_id": test_id},
            )
            resolved_command = list(command) if command is not None else list(test["command"])
            view = self._attempt_view(
                self._run_test_once(resolved_command, test, worktree, cancellation, extra_environment=extra_environment)
            )
            view["stdout_sha256"] = self.file_sha256(view["stdout_path"])
            view["stderr_sha256"] = self.file_sha256(view["stderr_path"])
            view["attempt"] = number
            view["test_id"] = test_id
            view["failed_ids"] = self._failed_ids(view["stdout_path"]) if view["status"] == ProcessState.FAILED.value else []
            content = json.dumps(view, sort_keys=True, separators=(",", ":")).encode("utf-8")
            self.store.record_artifact(
                artifact_id=f"{prefix}{number}", task_id=task_id, kind="test_attempt", stage=stage,
                git_sha=candidate_sha, sha256=hashlib.sha256(content).hexdigest(), payload=view,
            )
            attempts.append(view)
        return attempts

    @staticmethod
    def _failed_ids(stdout_path: str, limit: int = 50) -> list[str]:
        """Best-effort failing test ids (pytest ``FAILED id`` summary lines): evidence only, never a selector."""

        try:
            text = Path(stdout_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        ids = [line[7:].split(" - ")[0].strip() for line in text.splitlines() if line.startswith("FAILED ")]
        return ids[:limit]

    def _run_test_once(
        self,
        command: list[str],
        test: Mapping[str, Any],
        worktree: Path,
        cancellation: CancellationToken,
        *,
        extra_environment: Mapping[str, str] | None = None,
    ):
        if extra_environment is None:
            env = self.child_environment
            inherit = self.child_environment is None
        elif self.child_environment is None:
            env = dict(extra_environment)
            inherit = True
        else:
            env = {**self.child_environment, **extra_environment}
            inherit = False
        if tuple(command) == GO_SUITE:
            env = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR") if key in os.environ}
            env.update(GOPROXY="off", GOENV="off", GOWORK="off", GIT_TERMINAL_PROMPT="0", GOFLAGS="-v")
            inherit = False
        elif command and Path(command[0]).name == "go" and command[1:2] == ["test"]:
            # Request per-test output without rewriting the policy-approved argv.
            flags = (env or {}).get("GOFLAGS", os.environ.get("GOFLAGS", "") if inherit else "")
            env = {**(env or {}), "GOFLAGS": f"{flags} -v".strip()}
        handle = self.runner.start(
            tuple(command),
            cwd=worktree,
            timeout_seconds=float(test["timeout_seconds"]),
            environment=env,
            inherit_ambient_environment=inherit,
        )
        while True:
            process_result = self.runner.poll(handle)
            if process_result is not None:
                return process_result
            if cancellation.cancelled:
                return self.runner.cancel(handle)
            time.sleep(0.01)

    def _project_policy(self, task: Mapping[str, Any]):
        from policy import PolicyStore

        return PolicyStore(self.store).get(str(task["project_id"]))

    def _flaky_reruns(self, task: Mapping[str, Any]) -> int:
        """The project's standing-policy ``flaky_reruns`` (0 = off, also when there is no policy)."""

        record = self._project_policy(task)
        return 0 if record is None else record.policy.flaky_reruns

    @staticmethod
    def _recovered_plan_valid(
        plan: TestSelectionPlan,
        *,
        task: Mapping[str, Any],
        stage: str,
        candidate_sha: str,
        worktree: Path,
        policy: Any,
    ) -> bool:
        """Re-check a recovered ``TestSelectionPlan`` against the current policy and task."""

        settings = getattr(policy, "test_selection", None)
        if settings is None or not settings.enabled:
            return False
        if (
            plan.stage != stage
            or plan.candidate_sha != candidate_sha
            or plan.requested_mode != settings.mode
            or plan.always_run != settings.always_run
        ):
            return False
        for test in task["required_tests"]:
            if not test["required"]:
                continue
            test_id = str(test["test_id"])
            entry = plan.tests.get(test_id)
            if entry is None:
                return False
            decision = evaluate(
                policy,
                ActionRequest(kind="test_command", command=entry.command, worktree=str(worktree)),
            )
            if not decision.allowed:
                return False
        return True

    def _resolve_test_selection(
        self,
        task: Mapping[str, Any],
        *,
        stage: str,
        candidate_sha: str,
        worktree: Path,
        changed_files: Sequence[str] | None,
        policy: Any,
    ) -> TestSelectionPlan:
        """Compute or recover the durable test-selection plan for ``(task, stage, candidate_sha)``."""

        task_id = str(task["task_id"])
        base_artifact_id = f"test-selection-{task_id}-{stage}-{candidate_sha}"
        prior = [
            artifact
            for artifact in self.store.list_artifacts(task_id)
            if artifact["kind"] == "test_selection"
            and artifact["stage"] == stage
            and artifact["git_sha"] == candidate_sha
        ]
        recorded = prior[-1] if prior else None
        if recorded is not None:
            payload = recorded["payload"]
            digest = hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            if digest != recorded["sha256"]:
                raise RuntimeError(f"persisted test_selection artifact hash mismatch for {stage}:{candidate_sha}")
            try:
                recovered_plan = TestSelectionPlan.from_dict(payload)
            except (KeyError, TypeError, ValueError, AttributeError):
                recovered_plan = None
            if recovered_plan is not None and self._recovered_plan_valid(
                recovered_plan,
                task=task,
                stage=stage,
                candidate_sha=candidate_sha,
                worktree=worktree,
                policy=policy,
            ):
                return recovered_plan

        if changed_files is not None:
            changed = tuple(changed_files)
        elif stage == "candidate":
            changed = self.changed_files(worktree, str(task["base_sha"]), candidate_sha)
        else:
            changed = ()
        gitlinks = (
            self.changed_gitlinks(worktree, str(task["base_sha"]), candidate_sha)
            if stage == "candidate"
            else ()
        )

        provider = self.context_provider if self.context_provider is not None else provider_from_policy(policy)
        plan = select_tests(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            worktree=worktree,
            changed_files=changed,
            changed_gitlinks=gitlinks,
            policy=policy,
            settings=policy.test_selection,
            context_provider=provider,
        )
        document = plan.to_dict()
        digest = hashlib.sha256(
            json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        artifact_id = base_artifact_id if recorded is None else f"{base_artifact_id}-{digest[:12]}"
        dedup_key = f"{stage}:{candidate_sha}" if recorded is None else f"{stage}:{candidate_sha}:{digest[:12]}"

        def commit() -> None:
            artifact = self.store.record_artifact(
                artifact_id=artifact_id,
                task_id=task_id,
                kind="test_selection",
                stage=stage,
                git_sha=candidate_sha,
                sha256=digest,
                payload=document,
            )
            self.store.append_event_once(
                task_id=task_id,
                event_type="test_selection",
                dedup_key=dedup_key,
                details={
                    "reason": plan.summary_reason(),
                    "stage": stage,
                    "candidate_sha": candidate_sha,
                    "mode": plan.mode,
                    "selection_reason": plan.reason,
                    "detail": plan.detail,
                    "affected_tests": list(plan.affected_tests),
                    "always_run": list(plan.always_run),
                    "config_trigger_files": list(plan.config_trigger_files),
                    "selection_sha256": digest,
                },
                evidence=[
                    {
                        "kind": "test_result",
                        "id": artifact["id"],
                        "sha256": digest,
                        "git_sha": candidate_sha,
                        "path": None,
                    }
                ],
            )

        self.store.atomically(commit)
        return plan

    def _commit_rerun(
        self,
        task: Mapping[str, Any],
        row: Mapping[str, Any],
        *,
        stage: str,
        candidate_sha: str,
        test_id: str,
        attempts: list[dict[str, Any]],
        reruns: int,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Persist the verdict of a rerun as evidence, announce it, and record the test result: ``flaky`` or ``failed``.

        Called inside one store transaction. A flaky pass still passes the gate, but never silently: the evidence
        artifact and a ``test_rerun_verdict`` event are committed together with the result that lets the gate proceed.
        """

        verdict = "flaky" if attempts[-1]["status"] == ProcessState.SUCCEEDED.value else "failed"
        document = {
            "test_id": test_id,
            "stage": stage,
            "candidate_sha": candidate_sha,
            "verdict": verdict,
            "reruns_allowed": reruns,
            **({"reason": reason} if reason else {}),
            "attempts": [
                {k: item.get(k) for k in ("status", "exit_code", "duration_seconds", "stdout_sha256", "stderr_sha256",
                                          "failed_ids")}
                | {"attempt": number}
                for number, item in enumerate(attempts, start=1)
            ],
        }
        content = json.dumps(document, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        digest = hashlib.sha256(content).hexdigest()
        # A fixed-format name derived from digests: the ticket's test id is arbitrary text (``unit/smoke``) and never
        # becomes a path component. The original id stays inside the report.
        target = Path(row["stdout_path"]).resolve().parent / f"flaky-verdict-{self._key(test_id)}-{digest[:12]}.json"
        if not target.exists():
            target.write_bytes(content)
        task_id = str(task["task_id"])
        artifact = self.store.record_artifact(
            artifact_id=f"flaky-{task_id}-{stage}-{candidate_sha}-{self._key(test_id)}-{digest[:12]}",
            task_id=task_id,
            kind="flaky_test",
            stage=stage,
            git_sha=candidate_sha,
            sha256=digest,
            path=str(target),
            payload={"test_id": test_id, "verdict": verdict, "attempts": len(attempts)},
        )
        self.store.append_event_once(
            task_id=task_id,
            event_type="test_rerun_verdict",
            dedup_key=f"{stage}:{candidate_sha}:{test_id}",
            details={"test_id": test_id, "stage": stage, "verdict": verdict, "attempts": len(attempts),
                     "report_sha256": digest, **({"reason": reason} if reason else {})},
            evidence=[{"kind": "test_result", "id": artifact["id"], "sha256": digest, "git_sha": candidate_sha,
                       "path": str(target)}],
        )
        return self.store.record_test_result(row)

    @staticmethod
    def file_sha256(path: str | Path) -> str:
        digest = hashlib.sha256()
        with Path(path).open("rb") as stream:
            for chunk in iter(lambda: stream.read(64 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def write_result(result: VerificationResult, path: str | Path) -> tuple[Path, str]:
        target = Path(path).resolve()
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        content = json.dumps(result.to_dict(), indent=2, sort_keys=True).encode("utf-8") + b"\n"
        if target.exists() and target.read_bytes() != content:
            raise RuntimeError(f"refusing to overwrite changed verification artifact {target}")
        if not target.exists():
            target.write_bytes(content)
        return target, hashlib.sha256(content).hexdigest()

    def changed_files(
        self, worktree: Path, base_sha: str, head_sha: str | None = None, *, renames: bool = False
    ) -> tuple[str, ...]:
        """The one tree diff behind every scope decision: ``base_sha`` to ``head_sha`` (default ``HEAD``) as a
        NUL-delimited, rename-safe path list. ``--no-renames`` reports a rename as a delete of the source plus an add of
        the destination, so the source can never slip past the owned/prohibited/frozen checks, and ``-z`` keeps names
        verbatim (no Git quoting of ``café.md``, no newline splitting). ``--ignore-submodules=none`` (and the matching
        ``-c`` override) makes a changed gitlink show up whatever ``submodule.<name>.ignore`` or ``diff.ignoreSubmodules``
        say, so a repository's configuration can never hide a protected submodule from the gate. Names are decoded with
        ``surrogateescape``: a raw non-UTF-8 byte becomes one lone surrogate, which no valid name contains, so the byte
        ``0xff`` and a literal ``\\xff`` are different paths (``backslashreplace`` mapped both to the same text). Used by
        ``verify_candidate`` and by the scope amendment gate, so both judge the same list. ``renames=True`` is only for
        comparing a worker's own report."""

        head = head_sha or self._git(worktree, "rev-parse", "HEAD").strip()
        rename_flag = "-M" if renames else "--no-renames"
        raw = self._git_bytes(
            worktree, "-c", "diff.ignoreSubmodules=none", "diff", "--name-only", "-z", rename_flag,
            "--ignore-submodules=none", "--no-ext-diff", base_sha, head,
        )
        return tuple(name.decode("utf-8", errors="surrogateescape") for name in raw.split(b"\0") if name)

    def changed_gitlinks(
        self, worktree: Path, base_sha: str, head_sha: str | None = None
    ) -> tuple[str, ...]:
        """Return paths whose tree entry is a gitlink (mode ``160000``) on either side of ``base_sha..head_sha``."""

        head = head_sha or self._git(worktree, "rev-parse", "HEAD").strip()
        raw = self._git_bytes(
            worktree, "-c", "diff.ignoreSubmodules=none", "diff", "--raw", "-z", "--no-renames",
            "--ignore-submodules=none", "--no-ext-diff", base_sha, head,
        )
        tokens = raw.split(b"\0")
        gitlinks: list[str] = []
        i = 0
        while i < len(tokens):
            header = tokens[i]
            if not header:
                i += 1
                continue
            parts = header[1:].split(b" ") if header.startswith(b":") else ()
            if len(parts) < 5:
                i += 1
                continue
            old_mode, new_mode, status = parts[0], parts[1], parts[4]
            path_count = 2 if status.startswith((b"R", b"C")) else 1
            paths = tokens[i + 1 : i + 1 + path_count]
            i += 1 + path_count
            if old_mode == b"160000" or new_mode == b"160000":
                for raw_path in paths:
                    if raw_path:
                        gitlinks.append(raw_path.decode("utf-8", errors="surrogateescape"))
        return tuple(dict.fromkeys(gitlinks))

    @staticmethod
    def _git_bytes(worktree: Path, *args: str) -> bytes:
        result = subprocess.run(
            ["git", "-C", str(worktree), *args], check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"git {' '.join(args)} failed ({result.returncode}): {result.stderr.decode(errors='replace').strip()}"
            )
        return result.stdout

    @staticmethod
    def _git(worktree: Path, *args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(worktree), *args],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"git {' '.join(args)} failed ({result.returncode}): {result.stderr.strip()}"
            )
        return result.stdout

    @staticmethod
    def _git_status(worktree: Path, *args: str) -> int:
        return subprocess.run(
            ["git", "-C", str(worktree), *args],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
