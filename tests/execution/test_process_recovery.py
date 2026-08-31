from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from execution.process import (
    LocalProcessRunner,
    ProcessJournalContext,
    ProcessRecoveryState,
    ProcessState,
    reconcile_process_journal,
)


def _runner(tmp_path: Path) -> LocalProcessRunner:
    return LocalProcessRunner(tmp_path / "logs", cancellation_grace_seconds=0.05)


def _start_sleep(runner: LocalProcessRunner, run_id: str = "invocation-1"):
    return runner.start(
        (sys.executable, "-c", "import time; time.sleep(30)"),
        run_id=run_id,
        journal_context=ProcessJournalContext(run_id, "cfgsnap-recovery-1"),
    )


def test_process_journal_precedes_completion_and_contains_only_safe_identity_facts(tmp_path):
    runner = _runner(tmp_path)
    handle = _start_sleep(runner)
    try:
        payload = json.loads(handle.metadata_path.read_text(encoding="utf-8"))
        assert payload["journal_version"] == 1
        assert payload["control_plane_invocation_id"] == "invocation-1"
        assert payload["selected_snapshot_id"] == "cfgsnap-recovery-1"
        assert payload["pid"] == handle.pid
        assert payload["pgid"] == handle.pgid
        assert payload["state"] == "running"
        assert payload["command_sha256"] == handle.command_sha256
        assert payload["process_start_ticks"] == handle.process_start_ticks
        assert payload["stdout_path"] == str(handle.stdout_path)
        assert payload["stderr_path"] == str(handle.stderr_path)
        assert "command" not in payload
        assert "environment" not in payload
    finally:
        runner.cancel(handle)


def test_restart_can_adopt_verified_process_and_persists_native_session(tmp_path):
    runner = _runner(tmp_path)
    handle = _start_sleep(runner)
    try:
        runner.record_native_session(handle, "thread-recovery-1")
        result = reconcile_process_journal(handle.metadata_path, policy="adopt")
        assert result.state is ProcessRecoveryState.RUNNING_VERIFIED
        assert result.reason_code == "process_adoptable"
        assert result.native_session_id == "thread-recovery-1"
    finally:
        runner.cancel(handle)


def test_recovery_cancel_terminates_only_strongly_verified_process_group(tmp_path):
    runner = _runner(tmp_path)
    handle = _start_sleep(runner)
    recovery = reconcile_process_journal(
        handle.metadata_path,
        policy="cancel",
        cancellation_grace_seconds=0.1,
    )
    assert recovery.state is ProcessRecoveryState.TERMINATED
    result = runner.wait(handle, timeout_seconds=2)
    assert result.exit_code != 0


def test_pid_identity_mismatch_is_uncertain_and_does_not_signal_live_process(tmp_path):
    runner = _runner(tmp_path)
    handle = _start_sleep(runner)
    payload = json.loads(handle.metadata_path.read_text(encoding="utf-8"))
    payload["process_start_ticks"] += 1
    handle.metadata_path.write_text(json.dumps(payload), encoding="utf-8")
    try:
        recovery = reconcile_process_journal(handle.metadata_path, policy="cancel")
        assert recovery.state is ProcessRecoveryState.UNCERTAIN
        assert recovery.reason_code == "process_dead_or_identity_mismatch"
        assert os.kill(handle.pid, 0) is None
    finally:
        runner.cancel(handle)


def test_dead_process_without_terminal_journal_is_uncertain_and_not_redispatched(tmp_path):
    runner = _runner(tmp_path)
    handle = runner.start(
        (sys.executable, "-c", "pass"),
        run_id="invocation-dead",
        journal_context=ProcessJournalContext(
            "invocation-dead", "cfgsnap-recovery-dead"
        ),
    )
    result = runner.wait(handle, timeout_seconds=2)
    assert result.state is ProcessState.SUCCEEDED
    payload = json.loads(handle.metadata_path.read_text(encoding="utf-8"))
    payload["state"] = "running"
    payload["result"] = None
    handle.metadata_path.write_text(json.dumps(payload), encoding="utf-8")

    recovery = reconcile_process_journal(handle.metadata_path, policy="adopt")

    assert recovery.state is ProcessRecoveryState.UNCERTAIN
    assert recovery.reason_code == "process_dead_or_identity_mismatch"
    assert not any(tmp_path.glob("logs/invocation-dead-*"))


def test_terminal_journal_is_authoritative_without_process_probe(tmp_path):
    runner = _runner(tmp_path)
    handle = runner.start(
        (sys.executable, "-c", "pass"),
        run_id="invocation-terminal",
        journal_context=ProcessJournalContext(
            "invocation-terminal", "cfgsnap-recovery-terminal"
        ),
    )
    runner.wait(handle, timeout_seconds=2)

    recovery = reconcile_process_journal(handle.metadata_path)

    assert recovery.state is ProcessRecoveryState.TERMINAL_RECORDED
    assert recovery.reason_code == "process_terminal_recorded"

