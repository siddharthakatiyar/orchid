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
    _process: subprocess.Popen[bytes]
    _stdout_stream: object
    _stderr_stream: object
    _started_monotonic: float
    _lock: threading.RLock
    _completed: threading.Condition
    _forced_state: ProcessState | None = None
    _result: ProcessResult | None = None
    _timer: threading.Timer | None = None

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
    ) -> ProcessHandle:
        """Start a command and immediately return its PID, handles, and log paths."""

        argv = self._validate_command(command)
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ProcessExecutionError("timeout_seconds must be positive when supplied")
        execution_id = run_id or uuid.uuid4().hex
        self._validate_run_id(execution_id)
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
    ) -> None:
        payload: dict[str, object] = {
            "command": list(command),
            "cwd": str(cwd) if cwd is not None else None,
            "timeout_seconds": timeout_seconds,
            "pid": handle.pid if handle is not None else (result.pid if result is not None else None),
            "pgid": handle.pgid if handle is not None else None,
            "state": (result.state if result is not None else ProcessState.RUNNING).value,
            "result": self._result_json(result) if result is not None else None,
        }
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


class tempfile_named:
    """Tiny context manager for an atomic sibling metadata file."""

    def __init__(self, target: Path) -> None:
        self.path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")

    def __enter__(self) -> Path:
        return self.path

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.path.unlink(missing_ok=True)
