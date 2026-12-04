"""macOS process runner: the Linux runner's subprocess + process-group model, no ``/proc``.

``LocalProcessRunner`` already starts argv commands in their own session/process group and
enforces timeouts and cancellation with stdlib calls. Only its *identity journal* reads Linux
``/proc``. This module supplies the same identity facts from ``ps`` (stdlib only) so crash
recovery keeps its fail-closed semantics. Differences from Linux, all deliberate:

* start time has one-second resolution (``ps -o lstart``), not clock ticks;
* ``process_executable_path`` is ``ps -o comm`` and the cmdline hash is over ``ps -o command``;
* there are no cgroups, so there are no managed (systemd) jobs and no sandbox.
"""

from __future__ import annotations

import calendar
import os
import re
import signal
import subprocess
import time
from hashlib import sha256
from pathlib import Path
from typing import Sequence

from .runner import (
    LocalProcessRunner,
    ProcessExecutionError,
    ProcessRecoveryResult,
    ProcessRecoveryState,
    ProcessState,
)

_PS = "/bin/ps"
_ENV = {"LC_ALL": "C", "PATH": "/usr/bin:/bin", "TZ": "UTC"}


def _ps(*args: str) -> str | None:
    """Run ``ps``; ``None`` means the process is gone or ps failed (callers fail closed)."""

    try:
        result = subprocess.run(
            [_PS, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=5, env=_ENV, errors="surrogateescape",
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


class MacProcessRunner(LocalProcessRunner):
    """``LocalProcessRunner`` with ``ps``-based process identity for macOS."""

    @staticmethod
    def _process_stat(pid: int) -> tuple[str, int] | None:
        out = _ps("-o", "stat=", "-o", "lstart=", "-p", str(pid))
        if not out or not out.strip():
            return None
        fields = out.split()
        try:
            started = calendar.timegm(time.strptime(" ".join(fields[1:6]), "%a %b %d %H:%M:%S %Y"))
        except (ValueError, IndexError):
            return None
        return fields[0], int(started)

    @classmethod
    def _process_start_ticks(cls, pid: int) -> int | None:
        value = cls._process_stat(pid)
        return value[1] if value is not None else None

    @staticmethod
    def _process_executable_path(pid: int) -> str | None:
        out = _ps("-o", "comm=", "-p", str(pid))
        value = out.strip() if out else ""
        return str(Path(value).resolve()) if value else None

    @staticmethod
    def _process_cmdline_sha256(pid: int) -> str | None:
        out = _ps("-ww", "-o", "command=", "-p", str(pid))
        value = out.strip() if out else ""
        return sha256(value.encode("utf-8", "surrogateescape")).hexdigest() if value else None

    @classmethod
    def _capture_process_identity(
        cls, pid: int, command: Sequence[str]
    ) -> tuple[str | None, str | None, int | None]:
        """Wait briefly for fork/exec handoff, then journal ``ps`` identity facts."""

        deadline = time.monotonic() + 0.25
        while True:
            digest = cls._process_cmdline_sha256(pid)
            out = _ps("-ww", "-o", "command=", "-p", str(pid)) or ""
            if command[0] in out or time.monotonic() >= deadline or digest is None:
                return digest, cls._process_executable_path(pid), cls._process_start_ticks(pid)
            time.sleep(0.001)


def mac_live_process_group_members(pgid: int | None) -> tuple[int, ...]:
    """Live (non-zombie) members of a process group; missing facts fail closed."""

    if not isinstance(pgid, int) or isinstance(pgid, bool) or pgid <= 0:
        raise ProcessExecutionError("process group identity unavailable")
    out = _ps("-ax", "-o", "pid=", "-o", "pgid=", "-o", "stat=")
    if not out or not out.strip():
        raise ProcessExecutionError("process table unavailable")
    members = []
    for line in out.splitlines():
        fields = line.split()
        if len(fields) != 3 or not fields[0].isdecimal() or not fields[1].isdecimal():
            raise ProcessExecutionError("process table malformed")
        if int(fields[1]) == pgid and not fields[2].startswith(("Z", "X")):
            members.append(int(fields[0]))
    return tuple(sorted(members))


def mac_reconcile_process_journal(
    metadata_path: str | Path,
    *,
    policy: str = "inspect",
    cancellation_grace_seconds: float = 2.0,
) -> ProcessRecoveryResult:
    """macOS twin of ``reconcile_process_journal`` (same states, same fail-closed rules)."""

    import json

    if policy not in {"inspect", "adopt", "cancel"}:
        raise ProcessExecutionError("unknown process recovery policy")
    if cancellation_grace_seconds < 0:
        raise ProcessExecutionError("cancellation grace cannot be negative")
    try:
        payload = json.loads(Path(metadata_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ProcessExecutionError("process journal cannot be read safely") from error
    pid, pgid = payload.get("pid"), payload.get("pgid")
    session = payload.get("native_session_id")
    invocation, snapshot, state = (
        payload.get("control_plane_invocation_id"), payload.get("selected_snapshot_id"), payload.get("state"),
    )

    def result(kind: ProcessRecoveryState, reason: str) -> ProcessRecoveryResult:
        return ProcessRecoveryResult(
            kind, reason, pid if isinstance(pid, int) else None,
            pgid if isinstance(pgid, int) else None, session if isinstance(session, str) else None,
        )

    if (
        payload.get("journal_version") != 1
        or not isinstance(invocation, str) or not invocation
        or not isinstance(snapshot, str) or not snapshot
        or (session is not None and (not isinstance(session, str) or not session or len(session) > 256))
    ):
        return result(ProcessRecoveryState.UNCERTAIN, "process_journal_invalid")
    if state in {item.value for item in ProcessState if item is not ProcessState.RUNNING}:
        return result(ProcessRecoveryState.TERMINAL_RECORDED, "process_terminal_recorded")
    if state != ProcessState.RUNNING.value:
        return result(ProcessRecoveryState.UNCERTAIN, "process_journal_invalid")
    if type(pid) is not int or pid <= 0 or type(pgid) is not int or pgid <= 0:
        return result(ProcessRecoveryState.UNCERTAIN, "process_identity_incomplete")

    runner = MacProcessRunner
    started = payload.get("process_start_ticks")
    executable = payload.get("process_executable_path")
    command_digest = payload.get("observed_cmdline_sha256")

    def identity_matches() -> bool:
        if (
            type(started) is not int or started <= 0
            or not isinstance(executable, str) or not Path(executable).is_absolute()
            or not isinstance(command_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", command_digest)
        ):
            return False
        stat = runner._process_stat(pid)
        if stat is None or stat[0].startswith(("Z", "X")):
            return False
        try:
            observed_pgid = os.getpgid(pid)
        except OSError:
            return False
        return (
            observed_pgid == pgid
            and started == stat[1]
            and executable == runner._process_executable_path(pid)
            and command_digest == runner._process_cmdline_sha256(pid)
        )

    if not identity_matches():
        return result(ProcessRecoveryState.UNCERTAIN, "process_dead_or_identity_mismatch")
    if policy != "cancel":
        return result(
            ProcessRecoveryState.RUNNING_VERIFIED,
            "process_adoptable" if policy == "adopt" else "process_running_verified",
        )
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        return result(ProcessRecoveryState.UNCERTAIN, "process_exited_or_unsignalable_before_cancel")

    def wait_for_empty_group(seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while mac_live_process_group_members(pgid):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.01, remaining))
        return True

    try:
        if wait_for_empty_group(cancellation_grace_seconds):
            return result(ProcessRecoveryState.TERMINATED, "process_group_terminated")
    except ProcessExecutionError:
        return result(ProcessRecoveryState.UNCERTAIN, "process_group_membership_unavailable")
    if not identity_matches():
        return result(ProcessRecoveryState.UNCERTAIN, "process_identity_changed_before_hard_kill")
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        return result(ProcessRecoveryState.UNCERTAIN, "process_exited_or_unsignalable_before_hard_kill")
    try:
        if wait_for_empty_group(1.0):
            return result(ProcessRecoveryState.TERMINATED, "process_group_hard_killed")
    except ProcessExecutionError:
        return result(ProcessRecoveryState.UNCERTAIN, "process_group_membership_unavailable")
    return result(ProcessRecoveryState.UNCERTAIN, "process_group_still_running_after_hard_kill")
