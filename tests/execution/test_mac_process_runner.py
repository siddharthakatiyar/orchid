"""Identity helpers of the macOS runner. Linux runs the same checks against its own runner."""
import os
import sys

import pytest

from execution.process import (
    LocalProcessRunner,
    MacProcessRunner,
    ProcessState,
    live_process_group_members,
    select_managed_manager,
)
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
