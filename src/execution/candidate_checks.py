"""Exact-commit test views and separately authored acceptance evidence.

Runners are explicit. The ordinary unit-test runner is simulated; the optional
host-fixture runner must enforce its existing qualified containment boundary.
Nothing here grants review/integration approval or executes Python in-process.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from config import canonical_json_bytes
from config.snapshot import sha256_hex
from execution.candidate import (
    AdmissionDecision, CandidateError, CandidateFile, CapturedCandidate, SourceView, _inventory,
)
from execution.candidate_finalize import CandidateFinalizer, FinalizationReceipt
from git.candidate import real_directory


@dataclass(frozen=True)
class CandidateTestView:
    operation_id: str
    project_id: str
    repository: str
    candidate_sha: str
    source_sha256: str
    read_scope: tuple[str, ...]
    directory: str
    files: tuple[CandidateFile, ...]
    omissions: tuple[str, ...]
    version: str = "candidate-test-view/v1"

    @property
    def sha256(self) -> str:
        return sha256_hex(canonical_json_bytes(self))


@dataclass(frozen=True)
class PythonCheck:
    check_id: str
    source: str
    independently_authored: bool

    def __post_init__(self) -> None:
        if (re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", self.check_id) is None
                or not self.source or len(self.source.encode()) > 65536
                or type(self.independently_authored) is not bool):
            raise CandidateError("candidate_check_invalid")

    @property
    def sha256(self) -> str:
        return sha256_hex(canonical_json_bytes(self))


def python_check_command(check: PythonCheck) -> tuple[str, ...]:
    """Exact trusted child argv, also recorded in the disposable fixture contract."""
    prelude = ("import resource\nresource.setrlimit(resource.RLIMIT_FSIZE, (1048576, 1048576))\n"
               "resource.setrlimit(resource.RLIMIT_CPU, (5, 5))\n")
    source = prelude + check.source + f'\nprint("orchid-check-completed:{check.sha256}", flush=True)\n'
    return ("/usr/bin/python3", "-I", "-B", "-S", "-c", source)


@dataclass(frozen=True)
class CheckObservation:
    candidate_sha: str
    view_sha256: str
    check_sha256: str
    mode: str
    status: str
    reason: str
    exit_code: int | None = None
    process_evidence_id: str | None = None
    completion_sha256: str | None = None
    verification_eligible: bool = False

    def __post_init__(self) -> None:
        if (type(self.verification_eligible) is not bool
                or (self.completion_sha256 is not None and re.fullmatch('[0-9a-f]{64}', self.completion_sha256) is None)):
            raise CandidateError("candidate_check_completion_invalid")
        if self.mode not in {"contained", "simulated", "not_run"} or self.status not in {"passed", "failed", "not_run"}:
            raise CandidateError("candidate_check_observation_invalid")
        if self.mode == "not_run" and (self.status != "not_run" or self.exit_code is not None):
            raise CandidateError("candidate_check_observation_invalid")
        if self.mode == "contained" and (self.status == "not_run" or self.process_evidence_id is None):
            raise CandidateError("candidate_check_process_evidence_required")
        if self.status == "passed" and self.exit_code != 0:
            raise CandidateError("candidate_check_observation_invalid")


class CandidateCheckRunner(Protocol):
    def run(self, view: CandidateTestView, check: PythonCheck) -> CheckObservation: ...


@dataclass(frozen=True)
class CandidateTestDisposition:
    operation_id: str
    candidate_sha: str
    view_sha256: str
    checks: tuple[PythonCheck, ...]
    observations: tuple[CheckObservation, ...]
    version: str = "candidate-test-disposition/v1"

    @property
    def tests_passed(self) -> bool:
        # Simulated observations never become real acceptance evidence.
        return (len(self.checks) == len(self.observations) and bool(self.checks)
                and any(check.independently_authored for check in self.checks)
                and all(item.mode == "contained" and item.status == "passed"
                        and item.completion_sha256 is not None and item.verification_eligible
                        and item.candidate_sha == self.candidate_sha and item.view_sha256 == self.view_sha256
                        and item.check_sha256 == check.sha256
                        for check,item in zip(self.checks,self.observations)))


def run_candidate_checks(finalizer: CandidateFinalizer, source: SourceView,
                         capture: CapturedCandidate, admission: AdmissionDecision,
                         receipt: FinalizationReceipt, *, directory: Path,
                         checks: tuple[PythonCheck, ...], runner: CandidateCheckRunner | None) -> CandidateTestDisposition:
    inputs = finalizer.inputs
    finalizer.verify(source, capture, admission, receipt)
    if (not checks or len(checks) > 16 or len({check.check_id for check in checks}) != len(checks)
            or not any(check.independently_authored for check in checks)):
        raise CandidateError("candidate_independent_checks_required")
    required = inputs.task["required_tests"]
    if (tuple(item["test_id"] for item in required) != tuple(check.check_id for check in checks)
            or any(tuple(item["command"]) != python_check_command(check)
                   or item["timeout_seconds"] != 10 for item, check in zip(required, checks))):
        raise CandidateError("candidate_test_plan_task_mismatch")
    real_directory(directory.parent)
    for protected in (inputs.authority, inputs.git.repository, inputs.git.control, Path(source.directory)):
        if directory == protected or directory in protected.parents or protected in directory.parents:
            raise CandidateError("candidate_test_view_overlaps_authority")
    all_files = inputs.revision_files(receipt.commit_id)
    exposed = {item.path for item in source.files}
    files = tuple(item for item in all_files if item.path in exposed)
    view = CandidateTestView(source.operation_id, source.project_id, source.repository,
                             receipt.commit_id, source.sha256, source.read_scope, str(directory), files,
                             tuple(item.path for item in all_files if item.path not in exposed))
    # Fresh source and immutable test intent; no test rerun/recovery policy is inferred.
    directory.mkdir(mode=0o700)
    for item in files:
        path = directory / item.path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        content = inputs.git.read_object(item.object_id, "blob", limit=inputs.limits.max_file_bytes)
        with path.open("xb") as stream:
            stream.write(content)
        path.chmod(0o755 if item.mode == "100755" else 0o644)
    baseline = _inventory(directory, inputs.limits, inputs.git.object_format)
    if baseline[0] != view.files:
        raise CandidateError("candidate_test_materialization_mismatch")
    inputs.persist(source.operation_id, "test-view", view)
    inputs.persist(source.operation_id, "test-intent", {
        "candidate_sha": receipt.commit_id, "view_sha256": view.sha256, "checks": checks,
        "required_task_tests": inputs.task["required_tests"],
    })
    observations = []
    for check in checks:
        if _inventory(directory, inputs.limits, inputs.git.object_format) != baseline:
            raise CandidateError("candidate_test_view_changed")
        observation = (runner.run(view, check) if runner is not None else CheckObservation(
            receipt.commit_id, view.sha256, check.sha256, "not_run", "not_run", "contained_runner_not_configured"))
        if (observation.candidate_sha != receipt.commit_id or observation.view_sha256 != view.sha256
                or observation.check_sha256 != check.sha256):
            raise CandidateError("candidate_test_identity_mismatch")
        if _inventory(directory, inputs.limits, inputs.git.object_format) != baseline:
            raise CandidateError("candidate_test_view_changed")
        if observation.mode == "contained":
            from execution.candidate_test_completion import verify_contained_completion
            observation = replace(observation, verification_eligible=verify_contained_completion(inputs, view, check, observation))
        observations.append(observation)
        inputs.persist(source.operation_id, f"check-{check.check_id}", observation)
    # Object, ref, source, and process evidence remain independently checked after testing.
    finalizer.verify(source, capture, admission, receipt)
    for index, (check, observation) in enumerate(zip(checks, observations)):
        if observation.mode == "contained":
            observations[index] = replace(observation, verification_eligible=verify_contained_completion(inputs, view, check, observation))
    disposition = CandidateTestDisposition(source.operation_id, receipt.commit_id, view.sha256,
                                           checks, tuple(observations))
    inputs.persist(source.operation_id, "test-disposition", disposition)
    return disposition
