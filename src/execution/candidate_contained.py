"""Optional non-model fixture checks through the existing qualified read-only sandbox.

This does not invoke a provider/model, log in, run a qualification suite, or
qualify writes/API execution. Missing or stale applicable evidence means not run.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

from config import canonical_json_bytes
from config.snapshot import sha256_hex
from execution.candidate import CandidateInputs, read_trusted_file
from execution.candidate_checks import CandidateTestView, CheckObservation, PythonCheck, python_check_command
from execution.process import LocalProcessRunner, ProcessJournalContext, live_process_group_members
from providers.codex_cli import CodexEngineConfig, build_codex_parent_environment
from providers.codex_host_qualification import _sandbox_command
from providers.codex_permissions import CodexInvocationScratch, build_permission_profile, permission_policy_sha256
from providers.codex_qualification import (
    CodexContainmentQualification, current_qualification_facts, evaluate_qualification,
)


class QualifiedFixtureRunner:
    """Trusted explicit Python fixtures only; no native worker invocation/report."""

    def __init__(self, inputs: CandidateInputs, *, qualification_path: Path,
                 binary: Path, launcher: Path) -> None:
        self.inputs = inputs
        self.qualification_path, self.binary, self.launcher = qualification_path, binary, launcher

    def run(self, view: CandidateTestView, check: PythonCheck) -> CheckObservation:
        run_id = f"{view.operation_id}-{check.check_id}"
        runtime = self.inputs.authority / f"runtime-{check.check_id}"
        runtime.mkdir(mode=0o700)
        home, codex_home = runtime / "home", runtime / "codex"
        home.mkdir(mode=0o700)
        codex_home.mkdir(mode=0o700)
        engine = CodexEngineConfig(binary_path=self.binary, version_constraint=None, auth_kind="local_account",
                                   parent_home_path=home, parent_codex_home_path=codex_home)
        environment = build_codex_parent_environment(engine, {})
        scratch = None
        try:
            qualification_bytes = read_trusted_file(self.qualification_path, 65536)
            evidence = CodexContainmentQualification.from_mapping(json.loads(qualification_bytes))
            # Verify approved bytes before even invoking the trusted version command.
            if (sha256_hex(self.binary.read_bytes()) != evidence.codex_binary_sha256
                    or sha256_hex(self.launcher.read_bytes()) != evidence.codex_launcher_sha256):
                raise ValueError("fixture_binary_identity_mismatch")
            version = subprocess.run((str(self.binary), "--version"), cwd=runtime,
                                     env=environment, capture_output=True, text=True,
                                     timeout=5, check=True).stdout.strip()
            hashes = {name: permission_policy_sha256(lifecycle_role=role, trusted_runtime_paths=(self.binary,))
                      for name, role in (("orchid_read_only_v1", "review"), ("orchid_workspace_only_v1", "implement"))}
            facts = current_qualification_facts(adapter_alias="codex_cli_v1", codex_version=version,
                                               codex_binary_path=self.binary, codex_launcher_path=self.launcher,
                                               permission_profile_hashes=hashes)
            ready, reason = evaluate_qualification(evidence, facts, lifecycle_role="review",
                                                   billing_mode="subscription", permission_profile="orchid_read_only_v1")
            if not ready:
                return CheckObservation(view.candidate_sha, view.sha256, check.sha256, "not_run", "not_run", reason)
            scratch = CodexInvocationScratch.create(scratch_base=self.inputs.authority.parent / "fixture-test-scratch",
                                                    invocation_id=run_id, worktree_path=Path(view.directory))
            profile = build_permission_profile(lifecycle_role="review", worktree_path=Path(view.directory),
                                               scratch=scratch, trusted_runtime_paths=(self.binary,))
            if profile.policy_sha256 != facts.permission_profile_hashes[profile.name]:
                raise ValueError("fixture_policy_mismatch")
            # Disable site/user configuration and bytecode. A hard per-file output limit
            # applies before any candidate import; LocalProcessRunner supplies wall time.
            command = _sandbox_command(self.binary, profile, python_check_command(check))
            self.inputs.persist(view.operation_id, f"contained-intent-{check.check_id}", {
                "candidate_sha": view.candidate_sha, "view_sha256": view.sha256, "check_sha256": check.sha256,
                "qualification_sha256": sha256_hex(qualification_bytes), "qualification_facts": facts,
                "command_sha256": sha256_hex(canonical_json_bytes(command)), "command": command,
                "profile": profile.canonical_config, "profile_sha256": profile.canonical_sha256,
                "parent_environment": environment, "timeout_seconds": 10, "output_limit_bytes": 1048576,
            })
            # No changed profile/evidence/binary may cross the spawn boundary.
            current = current_qualification_facts(adapter_alias="codex_cli_v1", codex_version=version,
                                                  codex_binary_path=self.binary, codex_launcher_path=self.launcher,
                                                  permission_profile_hashes=hashes)
            if (current != facts or read_trusted_file(self.qualification_path, 65536) != qualification_bytes
                    or not evaluate_qualification(evidence, current, lifecycle_role="review", billing_mode="subscription",
                                                  permission_profile=profile.name)[0]):
                raise ValueError("fixture_qualification_changed")
        except (ValueError, OSError, subprocess.SubprocessError):
            return CheckObservation(view.candidate_sha, view.sha256, check.sha256,
                                    "not_run", "not_run", "applicable_qualification_unavailable")
        runner = LocalProcessRunner(self.inputs.authority / "candidate-tests", cancellation_grace_seconds=.1)
        handle = runner.start(command, cwd=Path(view.directory), timeout_seconds=10, environment=environment,
                              inherit_ambient_environment=False, run_id=run_id,
                              journal_context=ProcessJournalContext(run_id, view.sha256))
        result = runner.wait(handle)
        members = live_process_group_members(handle.pgid)
        cleanup_ok = not members
        if members:
            os.killpg(handle.pgid, signal.SIGKILL)
            deadline = time.monotonic() + 2
            while live_process_group_members(handle.pgid) and time.monotonic() < deadline:
                time.sleep(.01)
            cleanup_ok = not live_process_group_members(handle.pgid)
        stdout = read_trusted_file(result.stdout_path, 1048576)
        stderr = read_trusted_file(result.stderr_path, 1048576)
        journal = read_trusted_file(result.metadata_path, 65536)
        evidence_id = self.inputs._artifact_id(view.operation_id, f"contained-result-{check.check_id}")
        self.inputs.persist(view.operation_id, f"contained-result-{check.check_id}", {
            "candidate_sha": view.candidate_sha, "view_sha256": view.sha256, "check_sha256": check.sha256,
            "process": LocalProcessRunner._result_json(result), "journal_sha256": sha256_hex(journal),
            "stdout_sha256": sha256_hex(stdout), "stderr_sha256": sha256_hex(stderr),
            "cleanup_ok": cleanup_ok, "surviving_writers_observed": bool(members),
            "qualification_sha256": sha256_hex(qualification_bytes),
        })
        # Retain bounded process evidence and scratch as disposable fixture evidence.
        passed = (result.exit_code == 0 and cleanup_ok and not members
                  and stdout.rstrip().endswith(f"orchid-check-completed:{check.sha256}".encode()))
        return CheckObservation(view.candidate_sha, view.sha256, check.sha256, "contained",
                                "passed" if passed else "failed", "fixture_process_completed" if passed else "fixture_process_failed",
                                result.exit_code, evidence_id)
