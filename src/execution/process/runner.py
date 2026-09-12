"""Generic local process execution with cancellation, timeouts, and evidence logs."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import Mapping, Sequence


class ProcessExecutionError(RuntimeError):
    """Raised when a process cannot be safely started or observed."""


class ProcessState(StrEnum):
    """Normalized terminal and live states for a locally executed command."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    START_FAILED = "start_failed"


class ProcessRecoveryState(StrEnum):
    """Fail-closed restart reconciliation result; never a task-state decision."""

    RUNNING_VERIFIED = "running_verified"
    TERMINATED = "terminated"
    TERMINAL_RECORDED = "terminal_recorded"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class ProcessJournalContext:
    control_plane_invocation_id: str
    selected_snapshot_id: str

    def __post_init__(self) -> None:
        if not self.control_plane_invocation_id or not self.selected_snapshot_id:
            raise ProcessExecutionError("process journal invocation and snapshot IDs are required")


@dataclass(frozen=True)
class ProcessRecoveryResult:
    state: ProcessRecoveryState
    reason_code: str
    pid: int | None
    pgid: int | None
    native_session_id: str | None


@dataclass(frozen=True)
class ProcessResult:
    """Authoritative process outcome with paths to preserved raw output."""

    run_id: str
    state: ProcessState
    pid: int | None
    exit_code: int | None
    started_at: str
    finished_at: str
    duration_seconds: float
    stdout_path: Path
    stderr_path: Path
    metadata_path: Path


@dataclass
class ProcessHandle:
    """A live execution handle.  Its logs are available before completion."""

    run_id: str
    command: tuple[str, ...]
    cwd: Path | None
    pid: int
    pgid: int | None
    started_at: str
    stdout_path: Path
    stderr_path: Path
    metadata_path: Path
    timeout_seconds: float | None
    command_sha256: str
    observed_cmdline_sha256: str | None
    executable_path: str | None
    process_start_ticks: int | None
    journal_context: ProcessJournalContext | None
    native_session_id: str | None
    _process: subprocess.Popen[bytes]
    _stdout_stream: object
    _stderr_stream: object
    _started_monotonic: float
    _lock: threading.RLock
    _completed: threading.Condition
    _forced_state: ProcessState | None = None
    _result: ProcessResult | None = None
    _timer: threading.Timer | None = None
    creation_mask: int | None = None

    @property
    def state(self) -> ProcessState:
        with self._lock:
            return self._result.state if self._result is not None else ProcessState.RUNNING

    @property
    def result(self) -> ProcessResult | None:
        with self._lock:
            return self._result


class LocalProcessRunner:
    """Run argv commands in isolated process groups and retain output artifacts.

    The runner does not use a shell.  Timeouts are enforced by a daemon timer,
    so they still fire when no caller is polling the returned handle.
    """

    def __init__(self, log_root: str | Path, *, cancellation_grace_seconds: float = 2.0) -> None:
        self.log_root = Path(log_root).resolve()
        if cancellation_grace_seconds < 0:
            raise ProcessExecutionError("cancellation_grace_seconds cannot be negative")
        self.cancellation_grace_seconds = cancellation_grace_seconds
        self.log_root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def start(
        self,
        command: Sequence[str],
        *,
        cwd: str | Path | None = None,
        timeout_seconds: float | None = None,
        environment: Mapping[str, str] | None = None,
        inherit_ambient_environment: bool = True,
        run_id: str | None = None,
        stdin_path: str | Path | None = None,
        journal_context: ProcessJournalContext | None = None,
        creation_mask: int | None = None,
    ) -> ProcessHandle:
        """Start a command and immediately return its PID, handles, and log paths."""

        argv = self._validate_command(command)
        if creation_mask is not None and (type(creation_mask) is not int or creation_mask != 0o077):
            raise ProcessExecutionError("unsupported child creation mask")
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ProcessExecutionError("timeout_seconds must be positive when supplied")
        execution_id = run_id or uuid.uuid4().hex
        self._validate_run_id(execution_id)
        if (
            journal_context is not None
            and journal_context.control_plane_invocation_id != execution_id
        ):
            raise ProcessExecutionError("journal invocation ID must match process run_id")
        run_dir = self.log_root / execution_id
        try:
            run_dir.mkdir(mode=0o700)
        except FileExistsError as error:
            raise ProcessExecutionError(f"execution log directory already exists: {execution_id}") from error
        stdout_path = run_dir / "stdout.log"
        stderr_path = run_dir / "stderr.log"
        metadata_path = run_dir / "process.json"
        resolved_cwd = Path(cwd).resolve() if cwd is not None else None
        if resolved_cwd is not None and not resolved_cwd.is_dir():
            raise ProcessExecutionError(f"cwd does not exist or is not a directory: {resolved_cwd}")
        if environment is not None and any("\x00" in key or "\x00" in value for key, value in environment.items()):
            raise ProcessExecutionError("environment cannot contain NUL bytes")
        resolved_stdin = Path(stdin_path).resolve() if stdin_path is not None else None
        if resolved_stdin is not None and not resolved_stdin.is_file():
            raise ProcessExecutionError("stdin_path does not exist or is not a file")

        stdout_stream = stdout_path.open("xb")
        stderr_stream = stderr_path.open("xb")
        stdin_stream = None
        started_at = datetime.now(UTC).isoformat()
        started_monotonic = time.monotonic()
        try:
            if resolved_stdin is not None:
                stdin_stream = resolved_stdin.open("rb")
            child_environment = (
                ({**os.environ, **environment} if environment is not None else None)
                if inherit_ambient_environment
                else dict(environment or {})
            )
            process = subprocess.Popen(
                argv,
                cwd=str(resolved_cwd) if resolved_cwd is not None else None,
                env=child_environment,
                stdin=stdin_stream if stdin_stream is not None else subprocess.DEVNULL,
                stdout=stdout_stream,
                stderr=stderr_stream,
                start_new_session=True,
                **({"umask": creation_mask} if creation_mask is not None else {}),
            )
        except OSError as error:
            if stdin_stream is not None:
                stdin_stream.close()
            stdout_stream.close()
            stderr_stream.close()
            result = ProcessResult(
                run_id=execution_id,
                state=ProcessState.START_FAILED,
                pid=None,
                exit_code=None,
                started_at=started_at,
                finished_at=datetime.now(UTC).isoformat(),
                duration_seconds=time.monotonic() - started_monotonic,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
                metadata_path=metadata_path,
            )
            self._write_metadata(
                metadata_path,
                command=argv,
                cwd=resolved_cwd,
                timeout_seconds=timeout_seconds,
                result=result,
                journal_context=journal_context,
                creation_mask=creation_mask,
            )
            raise ProcessExecutionError(f"failed to start {argv[0]!r}: {error}") from error
        finally:
            if stdin_stream is not None:
                stdin_stream.close()

        lock = threading.RLock()
        completed = threading.Condition(lock)
        try:
            pgid = os.getpgid(process.pid)
        except OSError:
            pgid = None
        (
            observed_cmdline_sha256,
            executable_path,
            process_start_ticks,
        ) = self._capture_process_identity(process.pid, argv)
        handle = ProcessHandle(
            run_id=execution_id,
            command=argv,
            cwd=resolved_cwd,
            pid=process.pid,
            pgid=pgid,
            started_at=started_at,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            metadata_path=metadata_path,
            timeout_seconds=timeout_seconds,
            command_sha256=self._command_sha256(argv),
            observed_cmdline_sha256=observed_cmdline_sha256,
            executable_path=executable_path,
            process_start_ticks=process_start_ticks,
            journal_context=journal_context,
            native_session_id=None,
            creation_mask=creation_mask,
            _process=process,
            _stdout_stream=stdout_stream,
            _stderr_stream=stderr_stream,
            _started_monotonic=started_monotonic,
            _lock=lock,
            _completed=completed,
        )
        self._write_metadata(
            metadata_path,
            command=argv,
            cwd=resolved_cwd,
            timeout_seconds=timeout_seconds,
            handle=handle,
        )
        waiter = threading.Thread(target=self._wait_for_exit, args=(handle, timeout_seconds), daemon=True)
        waiter.start()
        return handle

    def poll(self, handle: ProcessHandle) -> ProcessResult | None:
        """Return a terminal result when available without changing process state."""

        with handle._lock:
            return handle._result

    def wait(self, handle: ProcessHandle, *, timeout_seconds: float | None = None) -> ProcessResult:
        """Wait for completion; this wait timeout does not alter the child deadline."""

        with handle._completed:
            if handle._result is None:
                completed = handle._completed.wait_for(
                    lambda: handle._result is not None,
                    timeout=timeout_seconds,
                )
                if not completed:
                    raise TimeoutError(f"process {handle.run_id} has not completed")
            assert handle._result is not None
            return handle._result

    def cancel(self, handle: ProcessHandle) -> ProcessResult:
        """Cancel a live process group, wait for reaping, and retain all output."""

        self._request_stop(handle, ProcessState.CANCELLED)
        return self.wait(handle)

    def record_native_session(self, handle: ProcessHandle, native_session_id: str) -> None:
        """Durably attach a bounded native session ID as soon as JSONL exposes it."""

        if (
            not native_session_id
            or len(native_session_id) > 256
            or any(ord(character) < 32 for character in native_session_id)
        ):
            raise ProcessExecutionError("native session ID is not a bounded printable value")
        with handle._lock:
            if (
                handle.native_session_id is not None
                and handle.native_session_id != native_session_id
            ):
                raise ProcessExecutionError("native session ID changed during one process")
            handle.native_session_id = native_session_id
            self._write_metadata(
                handle.metadata_path,
                command=handle.command,
                cwd=handle.cwd,
                timeout_seconds=handle.timeout_seconds,
                handle=handle,
                result=handle._result,
            )

    def _wait_for_exit(self, handle: ProcessHandle, timeout_seconds: float | None) -> None:
        if timeout_seconds is not None:
            timer = threading.Timer(timeout_seconds, self._request_stop, args=(handle, ProcessState.TIMED_OUT))
            timer.daemon = True
            with handle._lock:
                if handle._result is None:
                    handle._timer = timer
                    timer.start()
        exit_code = handle._process.wait()
        finished_at = datetime.now(UTC).isoformat()
        with handle._completed:
            if handle._result is not None:
                return
            if handle._timer is not None:
                handle._timer.cancel()
            state = handle._forced_state or self.classify_exit(exit_code)
            result = ProcessResult(
                run_id=handle.run_id,
                state=state,
                pid=handle.pid,
                exit_code=exit_code,
                started_at=handle.started_at,
                finished_at=finished_at,
                duration_seconds=time.monotonic() - handle._started_monotonic,
                stdout_path=handle.stdout_path,
                stderr_path=handle.stderr_path,
                metadata_path=handle.metadata_path,
            )
            handle._result = result
            self._close_streams(handle)
            self._write_metadata(
                handle.metadata_path,
                command=handle.command,
                cwd=handle.cwd,
                timeout_seconds=timeout_seconds,
                handle=handle,
                result=result,
            )
            handle._completed.notify_all()

    def _request_stop(self, handle: ProcessHandle, state: ProcessState) -> None:
        with handle._lock:
            if handle._result is not None or handle._forced_state is not None:
                return
            if handle._process.poll() is not None:
                return
            handle._forced_state = state
        self._signal_group(handle, signal.SIGTERM)
        try:
            handle._process.wait(timeout=self.cancellation_grace_seconds)
        except subprocess.TimeoutExpired:
            self._signal_group(handle, signal.SIGKILL)

    @staticmethod
    def classify_exit(exit_code: int) -> ProcessState:
        """Classify a naturally exited process without provider-specific policy."""

        return ProcessState.SUCCEEDED if exit_code == 0 else ProcessState.FAILED

    @staticmethod
    def _signal_group(handle: ProcessHandle, signal_value: signal.Signals) -> None:
        try:
            if handle.pgid is not None:
                os.killpg(handle.pgid, signal_value)
            else:
                handle._process.send_signal(signal_value)
        except ProcessLookupError:
            pass

    @staticmethod
    def _close_streams(handle: ProcessHandle) -> None:
        for stream in (handle._stdout_stream, handle._stderr_stream):
            try:
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
            except (AttributeError, OSError, ValueError):
                pass

    def _write_metadata(
        self,
        metadata_path: Path,
        *,
        command: tuple[str, ...],
        cwd: Path | None,
        timeout_seconds: float | None,
        handle: ProcessHandle | None = None,
        result: ProcessResult | None = None,
        journal_context: ProcessJournalContext | None = None,
        creation_mask: int | None = None,
    ) -> None:
        context = handle.journal_context if handle is not None else journal_context
        payload: dict[str, object] = {
            "journal_version": 1,
            "control_plane_invocation_id": (
                context.control_plane_invocation_id if context is not None else None
            ),
            "selected_snapshot_id": (
                context.selected_snapshot_id if context is not None else None
            ),
            "command_sha256": self._command_sha256(command),
            "command_executable": command[0],
            "command_argument_count": len(command),
            "cwd": str(cwd) if cwd is not None else None,
            "timeout_seconds": timeout_seconds,
            "pid": handle.pid if handle is not None else (result.pid if result is not None else None),
            "pgid": handle.pgid if handle is not None else None,
            "process_start_ticks": handle.process_start_ticks if handle is not None else None,
            "process_executable_path": handle.executable_path if handle is not None else None,
            "observed_cmdline_sha256": handle.observed_cmdline_sha256 if handle is not None else None,
            "started_at": (
                handle.started_at
                if handle is not None
                else (result.started_at if result is not None else None)
            ),
            "native_session_id": handle.native_session_id if handle is not None else None,
            "stdout_path": str(
                handle.stdout_path
                if handle is not None
                else result.stdout_path if result is not None else ""
            ),
            "stderr_path": str(
                handle.stderr_path
                if handle is not None
                else result.stderr_path if result is not None else ""
            ),
            "state": (result.state if result is not None else ProcessState.RUNNING).value,
            "result": self._result_json(result) if result is not None else None,
        }
        mask = handle.creation_mask if handle is not None else creation_mask
        if mask is not None:
            payload["creation_mask"] = format(mask, "04o")
        temporary_path: Path | None = None
        try:
            with tempfile_named(metadata_path) as temporary_path:
                temporary_path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
                with temporary_path.open("rb") as stream:
                    os.fsync(stream.fileno())
                os.replace(temporary_path, metadata_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    @staticmethod
    def _result_json(result: ProcessResult | None) -> dict[str, object] | None:
        if result is None:
            return None
        value = asdict(result)
        return {
            key: str(item) if isinstance(item, Path) else item.value if isinstance(item, ProcessState) else item
            for key, item in value.items()
        }

    @staticmethod
    def _validate_command(command: Sequence[str]) -> tuple[str, ...]:
        if isinstance(command, str) or not command:
            raise ProcessExecutionError("command must be a non-empty argv sequence, not a shell string")
        argv = tuple(command)
        if any(not isinstance(part, str) or not part or "\x00" in part for part in argv):
            raise ProcessExecutionError("command arguments must be non-empty strings without NUL bytes")
        return argv

    @staticmethod
    def _validate_run_id(run_id: str) -> None:
        if not run_id or "/" in run_id or "\\" in run_id or run_id in {".", ".."}:
            raise ProcessExecutionError("run_id must be a safe non-empty path component")

    @staticmethod
    def _command_sha256(command: Sequence[str]) -> str:
        encoded = b"\0".join(part.encode("utf-8") for part in command) + b"\0"
        return sha256(encoded).hexdigest()

    @staticmethod
    def _process_stat(pid: int) -> tuple[str, int] | None:
        try:
            value = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            end = value.rfind(")")
            fields = value[end + 2 :].split()
            return fields[0], int(fields[19])
        except (OSError, ValueError, IndexError):
            return None

    @classmethod
    def _process_start_ticks(cls, pid: int) -> int | None:
        value = cls._process_stat(pid)
        return value[1] if value is not None else None

    @staticmethod
    def _process_executable_path(pid: int) -> str | None:
        try:
            return str(Path(f"/proc/{pid}/exe").resolve(strict=True))
        except OSError:
            return None

    @staticmethod
    def _process_cmdline_sha256(pid: int) -> str | None:
        try:
            return sha256(Path(f"/proc/{pid}/cmdline").read_bytes()).hexdigest()
        except OSError:
            return None

    @classmethod
    def _capture_process_identity(
        cls, pid: int, command: Sequence[str]
    ) -> tuple[str | None, str | None, int | None]:
        """Wait briefly for fork/exec handoff before journaling Linux process identity."""

        deadline = time.monotonic() + 0.25
        command_path = Path(command[0]).resolve()
        while True:
            try:
                raw_cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
                arguments = tuple(
                    value.decode("utf-8", errors="surrogateescape")
                    for value in raw_cmdline.rstrip(b"\0").split(b"\0")
                    if value
                )
            except OSError:
                raw_cmdline = b""
                arguments = ()
            command_observed = any(
                argument == command[0]
                or (
                    argument.startswith("/")
                    and Path(argument).resolve() == command_path
                )
                for argument in arguments
            )
            if command_observed or time.monotonic() >= deadline:
                return (
                    sha256(raw_cmdline).hexdigest() if raw_cmdline else None,
                    cls._process_executable_path(pid),
                    cls._process_start_ticks(pid),
                )
            time.sleep(0.001)


def live_process_group_members(pgid: int | None) -> tuple[int, ...]:
    """Inspect Linux group identities, excluding dead zombies; missing facts fail closed."""
    if not isinstance(pgid, int) or isinstance(pgid, bool) or pgid <= 0:
        raise ProcessExecutionError("process group identity unavailable")
    members = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            fields = (path / "stat").read_text().rsplit(")", 1)[1].split()
            if int(fields[2]) == pgid and fields[0] not in {"Z", "X"}:
                members.append(int(path.name))
        except (FileNotFoundError, ProcessLookupError):
            continue
    return tuple(sorted(members))


def reconcile_process_journal(
    metadata_path: str | Path,
    *,
    policy: str = "inspect",
    cancellation_grace_seconds: float = 2.0,
) -> ProcessRecoveryResult:
    """Reconcile one durable process journal without ever guessing or redispatching.

    ``inspect`` and ``adopt`` report a strongly verified live process. ``cancel`` signals only a
    process whose PID, process-group, start ticks, executable, and observed cmdline hash still
    agree. Any missing fact, dead-running journal, or identity mismatch is ``uncertain``.
    """

    if policy not in {"inspect", "adopt", "cancel"}:
        raise ProcessExecutionError("unknown process recovery policy")
    if cancellation_grace_seconds < 0:
        raise ProcessExecutionError("cancellation grace cannot be negative")
    path = Path(metadata_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ProcessExecutionError("process journal cannot be read safely") from error
    pid = payload.get("pid")
    pgid = payload.get("pgid")
    native_session_id = payload.get("native_session_id")
    invocation_id = payload.get("control_plane_invocation_id")
    snapshot_id = payload.get("selected_snapshot_id")
    state = payload.get("state")
    if (
        payload.get("journal_version") != 1
        or not isinstance(invocation_id, str)
        or not invocation_id
        or not isinstance(snapshot_id, str)
        or not snapshot_id
        or (
            native_session_id is not None
            and (
                not isinstance(native_session_id, str)
                or not native_session_id
                or len(native_session_id) > 256
            )
        )
    ):
        return ProcessRecoveryResult(
            ProcessRecoveryState.UNCERTAIN,
            "process_journal_invalid",
            pid if isinstance(pid, int) else None,
            pgid if isinstance(pgid, int) else None,
            native_session_id if isinstance(native_session_id, str) else None,
        )
    terminal_states = {
        item.value for item in ProcessState if item is not ProcessState.RUNNING
    }
    if state in terminal_states:
        return ProcessRecoveryResult(
            ProcessRecoveryState.TERMINAL_RECORDED,
            "process_terminal_recorded",
            pid if isinstance(pid, int) else None,
            pgid if isinstance(pgid, int) else None,
            native_session_id if isinstance(native_session_id, str) else None,
        )
    if state != ProcessState.RUNNING.value:
        return ProcessRecoveryResult(
            ProcessRecoveryState.UNCERTAIN,
            "process_journal_invalid",
            pid if isinstance(pid, int) else None,
            pgid if isinstance(pgid, int) else None,
            native_session_id if isinstance(native_session_id, str) else None,
        )
    if not isinstance(pid, int) or pid <= 0 or not isinstance(pgid, int) or pgid <= 0:
        return ProcessRecoveryResult(
            ProcessRecoveryState.UNCERTAIN,
            "process_identity_incomplete",
            pid if isinstance(pid, int) else None,
            pgid if isinstance(pgid, int) else None,
            native_session_id if isinstance(native_session_id, str) else None,
        )

    def identity_matches() -> bool:
        stat = LocalProcessRunner._process_stat(pid)
        if stat is None or stat[0] == "Z":
            return False
        try:
            observed_pgid = os.getpgid(pid)
        except OSError:
            return False
        return (
            observed_pgid == pgid
            and payload.get("process_start_ticks") == stat[1]
            and payload.get("process_executable_path")
            == LocalProcessRunner._process_executable_path(pid)
            and payload.get("observed_cmdline_sha256")
            == LocalProcessRunner._process_cmdline_sha256(pid)
        )

    if not identity_matches():
        return ProcessRecoveryResult(
            ProcessRecoveryState.UNCERTAIN,
            "process_dead_or_identity_mismatch",
            pid,
            pgid,
            native_session_id if isinstance(native_session_id, str) else None,
        )
    if policy != "cancel":
        return ProcessRecoveryResult(
            ProcessRecoveryState.RUNNING_VERIFIED,
            "process_adoptable" if policy == "adopt" else "process_running_verified",
            pid,
            pgid,
            native_session_id if isinstance(native_session_id, str) else None,
        )
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        return ProcessRecoveryResult(
            ProcessRecoveryState.UNCERTAIN,
            "process_exited_or_unsignalable_before_cancel",
            pid,
            pgid,
            native_session_id if isinstance(native_session_id, str) else None,
        )
    deadline = time.monotonic() + cancellation_grace_seconds
    while time.monotonic() < deadline:
        stat = LocalProcessRunner._process_stat(pid)
        if stat is None or stat[0] == "Z":
            return ProcessRecoveryResult(
                ProcessRecoveryState.TERMINATED,
                "process_group_terminated",
                pid,
                pgid,
                native_session_id if isinstance(native_session_id, str) else None,
            )
        time.sleep(0.01)
    if not identity_matches():
        return ProcessRecoveryResult(
            ProcessRecoveryState.UNCERTAIN,
            "process_identity_changed_before_hard_kill",
            pid,
            pgid,
            native_session_id if isinstance(native_session_id, str) else None,
        )
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        return ProcessRecoveryResult(
            ProcessRecoveryState.UNCERTAIN,
            "process_exited_or_unsignalable_before_hard_kill",
            pid,
            pgid,
            native_session_id if isinstance(native_session_id, str) else None,
        )
    return ProcessRecoveryResult(
        ProcessRecoveryState.TERMINATED,
        "process_group_hard_killed",
        pid,
        pgid,
        native_session_id if isinstance(native_session_id, str) else None,
    )


class tempfile_named:
    """Tiny context manager for an atomic sibling metadata file."""

    def __init__(self, target: Path) -> None:
        self.path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")

    def __enter__(self) -> Path:
        return self.path

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.path.unlink(missing_ok=True)
