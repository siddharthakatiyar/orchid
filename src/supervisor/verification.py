"""Exact-SHA deterministic candidate and integration verification."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping

from contracts import CancellationToken, WorkerOutput, path_matches
from execution.process import LocalProcessRunner, ProcessState
from state import StateStore


@dataclass(frozen=True)
class VerificationResult:
    candidate_sha: str
    passed: bool
    checks: tuple[Mapping[str, Any], ...]
    tests: tuple[Mapping[str, Any], ...]
    changed_files: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DeterministicVerifier:
    """Verify repository facts independently of a worker's claims."""

    def __init__(self, store: StateStore, runner: LocalProcessRunner) -> None:
        self.store = store
        self.runner = runner
        self.contained_tests = None

    def verify_candidate(
        self,
        task: Mapping[str, Any],
        *,
        execution_id: str,
        worktree: Path,
        worker_output: WorkerOutput,
        cancellation: CancellationToken,
    ) -> VerificationResult:
        base_sha = str(task["base_sha"])
        head_sha = self._git(worktree, "rev-parse", "HEAD").strip()
        checks: list[dict[str, Any]] = []

        def check(name: str, passed: bool, details: Any) -> None:
            checks.append({"name": name, "passed": bool(passed), "details": details})

        exists = self._git_status(worktree, "cat-file", "-e", f"{head_sha}^{{commit}}") == 0
        descends = self._git_status(worktree, "merge-base", "--is-ancestor", base_sha, head_sha) == 0
        check("candidate_commit", exists and descends, {"base_sha": base_sha, "head_sha": head_sha})

        commit_shas = tuple(
            line
            for line in self._git(worktree, "rev-list", "--reverse", f"{base_sha}..{head_sha}").splitlines()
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
            for key, raw_value in required_commit["trailers"].items():
                expected = str(raw_value).replace("${execution_id}", execution_id)
                expected_trailers[key] = expected
                if f"{key}: {expected}" not in body.splitlines():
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

        changed_files = tuple(
            line
            for line in self._git(worktree, "diff", "--name-only", base_sha, head_sha).splitlines()
            if line
        )
        scope_violations = [
            path
            for path in changed_files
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
                if location in changed_files:
                    frozen_changed.append(location)
        check("frozen_interfaces", not frozen_changed, {"changed": frozen_changed})

        report_ok = (
            worker_output.execution_id == execution_id
            and worker_output.task_id == task["task_id"]
            and worker_output.role in {"implement", "revise"}
            and worker_output.status == "completed"
            and worker_output.input_sha == base_sha
            and worker_output.head_sha == head_sha
            and tuple(worker_output.commit_shas) == commit_shas
            and tuple(worker_output.files_changed) == changed_files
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
        tests = (
            self.run_required_tests(
                task,
                stage="candidate",
                candidate_sha=head_sha,
                worktree=worktree,
                cancellation=cancellation,
            )
            if structural_passed
            else []
        )
        return VerificationResult(
            candidate_sha=head_sha,
            passed=structural_passed and bool(tests) and all(test["status"] == "succeeded" for test in tests),
            checks=tuple(checks),
            tests=tuple(tests),
            changed_files=changed_files,
        )

    def run_required_tests(
        self,
        task: Mapping[str, Any],
        *,
        stage: str,
        candidate_sha: str,
        worktree: Path,
        cancellation: CancellationToken,
    ) -> list[dict[str, Any]]:
        """Run or recover every required test result in contract order."""

        if self.contained_tests is not None:
            return self.contained_tests(task, stage=stage, candidate_sha=candidate_sha,
                worktree=worktree, cancellation=cancellation)

        existing = {
            result["test_id"]: result
            for result in self.store.list_test_results(
                str(task["task_id"]), stage=stage, candidate_sha=candidate_sha
            )
        }
        results: list[dict[str, Any]] = []
        for test in task["required_tests"]:
            if not test["required"]:
                continue
            test_id = str(test["test_id"])
            if test_id in existing:
                recovered = existing[test_id]
                if list(recovered["command"]) != list(test["command"]):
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
                results.append(recovered)
                continue
            if cancellation.cancelled:
                break
            reruns = self._flaky_reruns(task)
            attempts = [self._run_test_once(test, worktree, cancellation)]
            # Rerun only this failing test (never the other tests, never the whole set), at most ``reruns`` times.
            # A timeout, cancellation or start failure is not a flake and is not retried.
            while (
                len(attempts) <= reruns
                and attempts[-1].state is ProcessState.FAILED
                and not cancellation.cancelled
            ):
                attempts.append(self._run_test_once(test, worktree, cancellation))
            process_result = attempts[-1]
            if len(attempts) > 1:
                self._record_rerun_verdict(
                    task, stage=stage, candidate_sha=candidate_sha, test_id=test_id, attempts=attempts, reruns=reruns
                )
            result = {
                "id": f"test-{task['task_id']}-{stage}-{candidate_sha}-{test_id}",
                "task_id": task["task_id"],
                "stage": stage,
                "candidate_sha": candidate_sha,
                "test_id": test_id,
                "command": list(test["command"]),
                "status": process_result.state.value,
                "exit_code": process_result.exit_code,
                "duration_seconds": process_result.duration_seconds,
                "stdout_path": str(process_result.stdout_path),
                "stdout_sha256": self.file_sha256(process_result.stdout_path),
                "stderr_path": str(process_result.stderr_path),
                "stderr_sha256": self.file_sha256(process_result.stderr_path),
            }
            results.append(self.store.record_test_result(result))
            if process_result.state is not ProcessState.SUCCEEDED:
                break
        return results

    def _run_test_once(self, test: Mapping[str, Any], worktree: Path, cancellation: CancellationToken):
        handle = self.runner.start(
            tuple(test["command"]),
            cwd=worktree,
            timeout_seconds=float(test["timeout_seconds"]),
        )
        while True:
            process_result = self.runner.poll(handle)
            if process_result is not None:
                return process_result
            if cancellation.cancelled:
                return self.runner.cancel(handle)
            time.sleep(0.01)

    def _flaky_reruns(self, task: Mapping[str, Any]) -> int:
        """The project's standing-policy ``flaky_reruns`` (0 = off, also when there is no policy)."""

        from policy import PolicyStore

        record = PolicyStore(self.store).get(str(task["project_id"]))
        return 0 if record is None else record.policy.flaky_reruns

    def _record_rerun_verdict(
        self,
        task: Mapping[str, Any],
        *,
        stage: str,
        candidate_sha: str,
        test_id: str,
        attempts: list[Any],
        reruns: int,
    ) -> dict[str, Any]:
        """Persist the verdict of a rerun as evidence and announce it: ``flaky`` (a rerun passed) or ``failed``.

        A flaky pass still passes the gate, but never silently: the evidence artifact and a ``gate_result``
        event carrying ``flaky: true`` are written before the test result that lets the gate proceed.
        """

        verdict = "flaky" if attempts[-1].state is ProcessState.SUCCEEDED else "failed"
        document = {
            "test_id": test_id,
            "stage": stage,
            "candidate_sha": candidate_sha,
            "verdict": verdict,
            "reruns_allowed": reruns,
            "attempts": [
                {
                    "attempt": number,
                    "status": item.state.value,
                    "exit_code": item.exit_code,
                    "duration_seconds": item.duration_seconds,
                    "stdout_sha256": self.file_sha256(item.stdout_path),
                    "stderr_sha256": self.file_sha256(item.stderr_path),
                }
                for number, item in enumerate(attempts, start=1)
            ],
        }
        content = json.dumps(document, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        digest = hashlib.sha256(content).hexdigest()
        target = Path(attempts[-1].stdout_path).resolve().parent / f"{test_id}-{digest[:12]}-flaky-verdict.json"
        target.write_bytes(content)
        task_id = str(task["task_id"])
        artifact = self.store.record_artifact(
            artifact_id=f"flaky-{task_id}-{stage}-{candidate_sha}-{test_id}-{digest[:12]}",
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
                     "report_sha256": digest},
            evidence=[{"kind": "test_result", "id": artifact["id"], "sha256": digest, "git_sha": candidate_sha,
                       "path": str(target)}],
        )
        return artifact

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
