"""Identity helpers of the macOS runner. Linux runs the same checks against its own runner."""
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from execution.process import (
    LocalProcessRunner,
    MacProcessRunner,
    ProcessRecoveryState,
    ProcessState,
    live_process_group_members,
    select_managed_manager,
)
from execution.process import mac
from host import SandboxUnavailableError


def test_selection_matches_host():
    assert (LocalProcessRunner is MacProcessRunner) == (sys.platform == "darwin")


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS-only managed-job refusal")
def test_managed_jobs_refused_on_macos():
    with pytest.raises(SandboxUnavailableError):
        select_managed_manager()


def test_group_membership_and_cancellation(tmp_path):
    runner = LocalProcessRunner(tmp_path / "logs", cancellation_grace_seconds=0.05)
    handle = runner.start((sys.executable, "-c", "import time; time.sleep(30)"))
    try:
        assert handle.pid in live_process_group_members(handle.pgid)
    finally:
        result = runner.cancel(handle)
    assert result.state is ProcessState.CANCELLED
    assert live_process_group_members(handle.pgid) == ()


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises the ps-based identity")
def test_ps_identity_of_current_process():
    assert MacProcessRunner._process_start_ticks(os.getpid()) is not None
    assert MacProcessRunner._process_executable_path(os.getpid())
    assert len(MacProcessRunner._process_cmdline_sha256(os.getpid())) == 64
    assert MacProcessRunner._process_stat(2**22 + 12345) is None


@pytest.fixture
def mac_job(tmp_path):
    """Start a fresh group and write recovery evidence from live observations."""
    processes = []

    def start(script):
        ready = tmp_path / "ready"
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(ready)], start_new_session=True
        )
        processes.append(process)
        deadline = time.monotonic() + 5
        while not ready.exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)
        pid = process.pid
        journal = tmp_path / "journal.json"
        journal.write_text(json.dumps({
            "journal_version": 1,
            "control_plane_invocation_id": "mac-recovery",
            "selected_snapshot_id": "snapshot",
            "state": "running",
            "pid": pid,
            "pgid": os.getpgid(pid),
            "process_start_ticks": MacProcessRunner._process_start_ticks(pid),
            "process_executable_path": MacProcessRunner._process_executable_path(pid),
            "observed_cmdline_sha256": MacProcessRunner._process_cmdline_sha256(pid),
        }))
        return process, journal

    yield start
    for process in processes:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)


_MARK_READY = "from pathlib import Path; import sys, time; Path(sys.argv[1]).touch(); time.sleep(30)"


@pytest.mark.skipif(sys.platform != "darwin", reason="uses the Darwin process table")
def test_cancel_recovery_leaves_uncertain_group_when_only_leader_exits(mac_job):
    child_script = "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); " + _MARK_READY
    leader, journal = mac_job(f"""
import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", {child_script!r}, sys.argv[1]])
time.sleep(30)
""")
    children = set(live_process_group_members(leader.pid)) - {leader.pid}
    assert len(children) == 1

    result = mac.mac_reconcile_process_journal(journal, policy="cancel", cancellation_grace_seconds=0.2)

    assert leader.wait(timeout=5) == -signal.SIGTERM
    assert set(live_process_group_members(leader.pid)) == children
    assert result.state is ProcessRecoveryState.UNCERTAIN


@pytest.mark.skipif(sys.platform != "darwin", reason="uses the Darwin process table")
@pytest.mark.parametrize("table", [None, "", "unparseable process table"])
def test_cancel_recovery_requires_successful_group_lookup(mac_job, monkeypatch, table):
    leader, journal = mac_job(_MARK_READY)
    ps = mac._ps
    monkeypatch.setattr(mac, "_ps", lambda *args: table if args[0] == "-ax" else ps(*args))

    result = mac.mac_reconcile_process_journal(journal, policy="cancel", cancellation_grace_seconds=0.2)

    assert leader.wait(timeout=5) == -signal.SIGTERM
    assert result.state is ProcessRecoveryState.UNCERTAIN
    assert result.reason_code == "process_group_membership_unavailable"


@pytest.mark.skipif(sys.platform != "darwin", reason="uses the Darwin process table")
@pytest.mark.parametrize("policy", ["inspect", "adopt", "cancel"])
def test_missing_identity_cannot_authorize_recovery(mac_job, monkeypatch, policy):
    leader, journal = mac_job(_MARK_READY)
    payload = json.loads(journal.read_text())
    payload.pop("process_executable_path")
    payload.pop("observed_cmdline_sha256")
    journal.write_text(json.dumps(payload))
    monkeypatch.setattr(MacProcessRunner, "_process_executable_path", lambda pid: None)
    monkeypatch.setattr(MacProcessRunner, "_process_cmdline_sha256", lambda pid: None)

    def unexpected_signal(*args):
        pytest.fail("unverified identity authorized a signal")

    with monkeypatch.context() as patch:
        patch.setattr(os, "killpg", unexpected_signal)
        result = mac.mac_reconcile_process_journal(journal, policy=policy)
    assert result.state is ProcessRecoveryState.UNCERTAIN
    assert leader.poll() is None


@pytest.mark.skipif(sys.platform != "darwin", reason="uses the Darwin process table")
def test_ps_start_time_is_independent_of_caller_timezone(monkeypatch):
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "UTC")
            time.tzset()
            started = MacProcessRunner._process_start_ticks(os.getpid())
            patch.setenv("TZ", "Asia/Kolkata")
            time.tzset()
            assert started is not None
            assert MacProcessRunner._process_start_ticks(os.getpid()) == started
    finally:
        time.tzset()


@pytest.mark.skipif(sys.platform != "darwin", reason="uses the Darwin process table")
def test_cancel_recovery_verifies_empty_group_after_hard_kill(mac_job):
    leader, journal = mac_job("import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); " + _MARK_READY)

    result = mac.mac_reconcile_process_journal(journal, policy="cancel", cancellation_grace_seconds=0)

    assert leader.wait(timeout=5) == -signal.SIGKILL
    assert result.state is ProcessRecoveryState.TERMINATED
    assert result.reason_code == "process_group_hard_killed"
    assert live_process_group_members(leader.pid) == ()
