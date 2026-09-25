"""Optional non-model fixture checks through the existing qualified read-only sandbox.

This does not invoke a provider/model, log in, run a qualification suite, or
qualify writes/API execution. Missing or stale applicable evidence means not run.
"""
from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import time
from pathlib import Path

from config import canonical_json_bytes
from config.snapshot import sha256_hex
from execution.candidate import CandidateInputs, _inventory, read_trusted_file
from execution.candidate_checks import CandidateTestView, CheckObservation, PythonCheck, python_check_command
from execution.process import LocalProcessRunner, ProcessJournalContext, ProcessExecutionError, live_process_group_members
from execution.candidate_test_completion import completion_code_binding, scoped_postflight
from providers.codex_smoke import prepare_codex_runtime
from providers.codex_cli import CodexEngineConfig, build_codex_parent_environment
from providers.codex_host_qualification import _sandbox_command
from providers.codex_permissions import (CodexInvocationScratch, build_permission_profile, permission_policy_sha256,
                                         temp_mapping_record, validate_temp_profile)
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
        runtime = self.inputs.authority.parent / f"contained-{run_id}"
        scratch = None
        try:
            from providers.codex_launch import qualified_offline_native
            selected, selected_hash = qualified_offline_native(self.qualification_path)
            if self.binary != selected or self.launcher != selected:
                raise ValueError('fixture_unreviewed_native_selection')
            qualification_bytes = read_trusted_file(self.qualification_path, 65536)
            evidence = CodexContainmentQualification.from_mapping(json.loads(qualification_bytes))
            # Verify approved bytes before even invoking the trusted version command.
            if (sha256_hex(self.binary.read_bytes()) != evidence.codex_binary_sha256
                    or sha256_hex(self.launcher.read_bytes()) != evidence.codex_launcher_sha256):
                raise ValueError("fixture_binary_identity_mismatch")
            runtime.mkdir(mode=0o700)
            home, codex_home = runtime / "home", runtime / "codex"
            native_sha256 = selected_hash
            parent_tmp = runtime / "parent-tmp"
            parent_tmp.mkdir(mode=0o700)
            bindings = {name: prepare_codex_runtime(runtime / name, self.binary, native_sha256)
                        for name in ("home", "codex")}
            engine = CodexEngineConfig(binary_path=self.binary, version_constraint=None, auth_kind="local_account",
                                       parent_home_path=home, parent_codex_home_path=codex_home, parent_tmp_path=parent_tmp)
            environment = build_codex_parent_environment(engine, {})
            version = subprocess.run((str(self.binary), "--version"), cwd=runtime,
                                     env=environment, capture_output=True, text=True,
                                     timeout=5, check=True, umask=0o077).stdout.strip()
            hashes = {name: permission_policy_sha256(lifecycle_role=role, trusted_runtime_paths=(self.binary,), prepared_temp=True)
                      for name, role in (("orchid_read_only_v1", "review"), ("orchid_workspace_only_v1", "implement"))}
            facts = current_qualification_facts(adapter_alias="codex_cli_v1", codex_version=version,
                                               codex_binary_path=self.binary, codex_launcher_path=self.launcher,
                                               permission_profile_hashes=hashes)
            ready, reason = evaluate_qualification(evidence, facts, lifecycle_role="review",
                                                   billing_mode="subscription", permission_profile="orchid_read_only_v1", operation_scope="offline_contained_checks")
            if not ready:
                return CheckObservation(view.candidate_sha, view.sha256, check.sha256, "not_run", "not_run", reason)
            scratch = CodexInvocationScratch.create(scratch_base=runtime / "scratch",
                                                    invocation_id=run_id, worktree_path=Path(view.directory),
                                                    parent_tmp=parent_tmp, protected_roots=(home, codex_home, self.inputs.authority))
            profile = build_permission_profile(lifecycle_role="review", worktree_path=Path(view.directory),
                                               scratch=scratch, trusted_runtime_paths=(self.binary,))
            if profile.policy_sha256 != facts.permission_profile_hashes[profile.name]:
                raise ValueError("fixture_policy_mismatch")
            # Disable site/user configuration and bytecode. A hard per-file output limit
            # applies before any candidate import; LocalProcessRunner supplies wall time.
            command = _sandbox_command(self.binary, profile, python_check_command(check))
            info = runtime.lstat()
            intent = {
                "candidate_sha": view.candidate_sha, "view_sha256": view.sha256, "check_sha256": check.sha256,
                "qualification_sha256": sha256_hex(qualification_bytes), "qualification_facts": facts,
                "command_sha256": sha256_hex(canonical_json_bytes(command)), "command": command,
                "profile": profile.canonical_config, "profile_sha256": profile.canonical_sha256,
                "temp_mapping": temp_mapping_record(profile), "temp_binding_sha256": profile.temp_binding_sha256,
                "parent_environment": environment, "timeout_seconds": 10, "output_limit_bytes": 1048576,
                "check_id": check.check_id, "test_command": python_check_command(check),
                "creation_mask": "0077", "code_binding": completion_code_binding(),
                "test_view_identity": _inventory(Path(view.directory), self.inputs.limits, self.inputs.git.object_format)[3],
                "native_binary": str(self.binary), "native_sha256": native_sha256,
                "runtime_bindings": bindings,
                "scope": {"root": str(runtime),
                          "identity": [info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)],
                          "authority": str(self.inputs.authority), "test_view": view.directory,
                          "native_roots": [str(home), str(codex_home)], "scratch": str(runtime / "scratch")},
            }
            self.inputs.persist(view.operation_id, f"contained-intent-{check.check_id}", intent)
            # No changed profile/evidence/binary may cross the spawn boundary.
            validate_temp_profile(profile)
            current = current_qualification_facts(adapter_alias="codex_cli_v1", codex_version=version,
                                                  codex_binary_path=self.binary, codex_launcher_path=self.launcher,
                                                  permission_profile_hashes=hashes)
            if (current != facts or read_trusted_file(self.qualification_path, 65536) != qualification_bytes
                    or not evaluate_qualification(evidence, current, lifecycle_role="review", billing_mode="subscription",
                                                  permission_profile=profile.name, operation_scope="offline_contained_checks")[0]):
                raise ValueError("fixture_qualification_changed")
        except (ValueError, OSError, subprocess.SubprocessError):
            return CheckObservation(view.candidate_sha, view.sha256, check.sha256,
                                    "not_run", "not_run", "applicable_qualification_unavailable")
        runner = LocalProcessRunner(self.inputs.authority / "candidate-tests", cancellation_grace_seconds=.1)
        handle, result, launch_limitation = None, None, None
        try:
            handle = runner.start(command, cwd=Path(view.directory), timeout_seconds=10, environment=environment,
                                  inherit_ambient_environment=False, run_id=run_id,
                                  journal_context=ProcessJournalContext(run_id, view.sha256), creation_mask=0o077)
            result = runner.wait(handle)
        except (OSError, ProcessExecutionError):
            launch_limitation = "fixture_launch_or_wait_failed"
            if handle is not None:
                try:
                    runner.cancel(handle)
                    result = runner.wait(handle)
                except (OSError, ProcessExecutionError):
                    pass
        members, cleanup_ok, cleanup_reason = (), False, None
        try:
            if handle is None:
                raise ProcessExecutionError("process group identity unavailable")
            members = live_process_group_members(handle.pgid)
            cleanup_ok = not members
            if members:
                os.killpg(handle.pgid, signal.SIGKILL)
                deadline = time.monotonic() + 2
                while live_process_group_members(handle.pgid) and time.monotonic() < deadline:
                    time.sleep(.01)
                cleanup_ok = not live_process_group_members(handle.pgid)
        except (ValueError, OSError, ProcessExecutionError):
            cleanup_reason = "process_cleanup_uncertain"
        logs, log_limitations = {}, []
        log_root = self.inputs.authority / "candidate-tests" / run_id
        for name, filename, limit in (("stdout", "stdout.log", 1048576), ("stderr", "stderr.log", 1048576),
                                       ("journal", "process.json", 65536)):
            try:
                logs[name] = read_trusted_file(log_root / filename, limit)
            except (ValueError, OSError):
                logs[name] = None
                log_limitations.append(name + "_unavailable")
        evidence_id = self.inputs._artifact_id(view.operation_id, f"contained-result-{check.check_id}")
        # Preserve command behavior separately from lifetime/inventory acceptance.
        passed = (result is not None and result.exit_code == 0 and logs['stdout'] is not None
                  and logs['stdout'].rstrip().endswith(f"orchid-check-completed:{check.sha256}".encode()))
        try:
            postflight = scoped_postflight(self.inputs, view, intent)
        except (ValueError, OSError):
            postflight = {"eligible": False, "limitation": "postflight_incomplete"}
        eligible = (passed and not launch_limitation and not log_limitations
                    and result.state.value == "succeeded" and cleanup_ok and not members
                    and postflight['eligible'])
        receipt = {
            "candidate_sha": view.candidate_sha, "view_sha256": view.sha256, "check_sha256": check.sha256,
            "intent_sha256": sha256_hex(canonical_json_bytes(intent)),
            "process": LocalProcessRunner._result_json(result),
            **{name + '_sha256': sha256_hex(value) if value is not None else None for name,value in logs.items()},
            "launch_limitation": launch_limitation, "log_limitations": log_limitations,
            "cleanup_ok": cleanup_ok, "cleanup_limitation": cleanup_reason,
            "surviving_writers_observed": bool(members),
            "behavioral_passed": passed, "postflight": postflight, "verification_eligible": eligible,
            "qualification_sha256": sha256_hex(qualification_bytes),
        }
        self.inputs.persist(view.operation_id, f"contained-result-{check.check_id}", receipt)
        return CheckObservation(view.candidate_sha, view.sha256, check.sha256, "contained",
                                "passed" if passed else "failed", "fixture_process_completed" if passed else "fixture_process_failed",
                                result.exit_code if result is not None else None, evidence_id, sha256_hex(canonical_json_bytes(receipt)))
