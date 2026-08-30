"""Small tmux control surface for process hosting and observation.

tmux is intentionally not a state store.  All reconciliation methods report
observed differences and never mutate a caller's expected state on their own.
Use a dedicated socket (and, optionally, a namespace prefix) for every test or
control-plane instance.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence


class TmuxError(RuntimeError):
    """Base error for tmux process-host operations."""


class TmuxSessionNotFoundError(TmuxError):
    """Raised when an operation names a session that is not present."""


@dataclass(frozen=True)
class TmuxPane:
    """A pane observation.  ``dead`` is a hint, never lifecycle authority."""

    session_name: str
    window_name: str
    window_id: str
    pane_id: str
    pane_pid: int | None
    dead: bool
    dead_status: int | None
    current_command: str
    run_id: str | None


@dataclass(frozen=True)
class TmuxSession:
    """Snapshot of one session and its panes."""

    name: str
    attached_clients: int
    window_count: int
    created_epoch: int | None
    panes: tuple[TmuxPane, ...]


@dataclass(frozen=True)
class TmuxReconciliation:
    """Expected-vs-actual session observation; callers choose the response."""

    expected: tuple[str, ...]
    actual: tuple[str, ...]
    missing: tuple[str, ...]
    orphaned: tuple[str, ...]


class TmuxManager:
    """Create, inspect, capture, terminate, and reconcile named sessions."""

    def __init__(self, socket_path: str | Path, *, namespace: str | None = None) -> None:
        self.socket_path = Path(socket_path).resolve()
        self.namespace = namespace.strip("-") if namespace else None
        if self.namespace is not None and not self.namespace:
            raise TmuxError("namespace cannot be empty")
        self.socket_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def session_name(self, name: str) -> str:
        """Return the canonical tmux session name for a logical name."""

        self._validate_name(name, field="session name")
        prefix = f"{self.namespace}-" if self.namespace else ""
        return name if name.startswith(prefix) else f"{prefix}{name}"

    def create_session(
        self,
        name: str,
        *,
        command: Sequence[str] | None = None,
        cwd: str | Path | None = None,
    ) -> TmuxSession:
        """Create a named detached session, returning an existing one unchanged."""

        session = self.session_name(name)
        existing = self.inspect_session(session, canonical=True)
        if existing is not None:
            return existing
        args = ["new-session", "-d", "-s", session, "-n", "main"]
        if cwd is not None:
            args.extend(["-c", str(Path(cwd).resolve())])
        if command is not None:
            args.extend(["--", self._command_text(command)])
        result = self._tmux(*args, check=False)
        if result.returncode != 0:
            # A simultaneous creator is harmless; inspect it before exposing
            # the tmux error to the caller.
            existing = self.inspect_session(session, canonical=True)
            if existing is not None:
                return existing
            raise TmuxError(self._error_text(result, args))
        # A global pane option is necessary for a command window that exits
        # before this client can address its freshly-created pane.  The socket
        # is instance-scoped, so this does not alter an operator's tmux server.
        self._tmux("set-option", "-g", "remain-on-exit", "on")
        self._tmux("set-option", "-t", session, "remain-on-exit", "on")
        created = self.inspect_session(session, canonical=True)
        if created is None:
            raise TmuxError(f"tmux created session {session!r} but cannot inspect it")
        return created

    def start_command(
        self,
        session_name: str,
        command: Sequence[str],
        *,
        window_name: str = "run",
        cwd: str | Path | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> TmuxPane:
        """Start one argv command in a new detached window of a named session."""

        session = self._canonical(session_name)
        if self.inspect_session(session, canonical=True) is None:
            raise TmuxSessionNotFoundError(f"tmux session {session!r} does not exist")
        self._validate_name(window_name, field="window name")
        args = ["new-window", "-d", "-P", "-F", "#{pane_id}", "-t", session, "-n", window_name]
        if cwd is not None:
            args.extend(["-c", str(Path(cwd).resolve())])
        if environment:
            for key, value in sorted(environment.items()):
                self._validate_environment(key, value)
                args.extend(["-e", f"{key}={value}"])
        args.extend(["--", self._command_text(command)])
        pane_id = self._tmux(*args).stdout.strip()
        if not pane_id:
            raise TmuxError("tmux did not return a pane id for the new command")
        pane = self._find_pane(session, pane_id)
        if pane is None:
            raise TmuxError(f"tmux created pane {pane_id!r} but cannot inspect it")
        return pane

    def inspect_session(self, name: str, *, canonical: bool = False) -> TmuxSession | None:
        """Return a current session snapshot, or ``None`` when it is absent."""

        session = name if canonical else self._canonical(name)
        result = self._tmux("list-sessions", "-F", "#{session_name}\t#{session_attached}\t#{session_windows}\t#{session_created}", check=False)
        if result.returncode != 0:
            if self._server_unavailable(result):
                return None
            raise TmuxError(self._error_text(result, ["list-sessions"]))
        row = next((line for line in result.stdout.splitlines() if line.split("\t", 1)[0] == session), None)
        if row is None:
            return None
        fields = row.split("\t")
        if len(fields) != 4:
            raise TmuxError(f"unexpected tmux session row: {row!r}")
        panes = self._panes(session)
        return TmuxSession(
            name=session,
            attached_clients=self._as_int(fields[1]),
            window_count=self._as_int(fields[2]),
            created_epoch=self._maybe_int(fields[3]),
            panes=panes,
        )

    def list_sessions(self) -> tuple[TmuxSession, ...]:
        """List sessions visible on this socket, restricted to this namespace."""

        result = self._tmux("list-sessions", "-F", "#{session_name}", check=False)
        if result.returncode != 0:
            if self._server_unavailable(result):
                return ()
            raise TmuxError(self._error_text(result, ["list-sessions"]))
        sessions: list[TmuxSession] = []
        for name in result.stdout.splitlines():
            if name and self._is_managed(name):
                snapshot = self.inspect_session(name, canonical=True)
                if snapshot is not None:
                    sessions.append(snapshot)
        return tuple(sessions)

    def capture_recent_output(
        self,
        session_name: str,
        *,
        lines: int = 200,
        target: str | None = None,
    ) -> str:
        """Capture recent terminal output without treating it as process state."""

        if lines <= 0:
            raise TmuxError("lines must be positive")
        session = self._canonical(session_name)
        if self.inspect_session(session, canonical=True) is None:
            raise TmuxSessionNotFoundError(f"tmux session {session!r} does not exist")
        pane_target = target or session
        return self._tmux(
            "capture-pane", "-p", "-e", "-S", str(-lines), "-t", pane_target
        ).stdout

    def terminate_session(self, name: str) -> bool:
        """Terminate only the named session; return ``False`` if already absent."""

        session = self._canonical(name)
        result = self._tmux("kill-session", "-t", session, check=False)
        if result.returncode == 0:
            return True
        if self._not_found(result) or self._server_unavailable(result):
            return False
        raise TmuxError(self._error_text(result, ["kill-session", "-t", session]))

    def reconcile(self, expected_sessions: Iterable[str]) -> TmuxReconciliation:
        """Observe the difference between durable expectations and tmux reality."""

        expected = tuple(sorted({self._canonical(name) for name in expected_sessions}))
        actual = tuple(sorted(session.name for session in self.list_sessions()))
        expected_set = set(expected)
        actual_set = set(actual)
        return TmuxReconciliation(
            expected=expected,
            actual=actual,
            missing=tuple(sorted(expected_set - actual_set)),
            orphaned=tuple(sorted(actual_set - expected_set)),
        )

    def detect_orphan_sessions(self, expected_sessions: Iterable[str]) -> tuple[TmuxSession, ...]:
        """Return sessions that tmux hosts but durable expected state does not name."""

        reconciliation = self.reconcile(expected_sessions)
        by_name = {session.name: session for session in self.list_sessions()}
        return tuple(by_name[name] for name in reconciliation.orphaned)

    def kill_server_for_test(self) -> None:
        """Tear down this isolated socket; intended only for fixture cleanup."""

        result = self._tmux("kill-server", check=False)
        if result.returncode != 0 and not self._server_unavailable(result):
            raise TmuxError(self._error_text(result, ["kill-server"]))

    def _panes(self, session: str) -> tuple[TmuxPane, ...]:
        fmt = "#{session_name}\t#{window_name}\t#{window_id}\t#{pane_id}\t#{pane_pid}\t#{pane_dead}\t#{pane_dead_status}\t#{pane_current_command}\t#{@orchid_run_id}"
        result = self._tmux("list-panes", "-t", session, "-a", "-F", fmt, check=False)
        if result.returncode != 0:
            if self._not_found(result) or self._server_unavailable(result):
                return ()
            raise TmuxError(self._error_text(result, ["list-panes", "-t", session]))
        panes: list[TmuxPane] = []
        for line in result.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) != 9:
                raise TmuxError(f"unexpected tmux pane row: {line!r}")
            if fields[0] != session:
                continue
            panes.append(
                TmuxPane(
                    session_name=fields[0],
                    window_name=fields[1],
                    window_id=fields[2],
                    pane_id=fields[3],
                    pane_pid=self._maybe_int(fields[4]),
                    dead=fields[5] == "1",
                    dead_status=self._maybe_int(fields[6]),
                    current_command=fields[7],
                    run_id=fields[8] or None,
                )
            )
        return tuple(panes)

    def _find_pane(self, session: str, pane_id: str) -> TmuxPane | None:
        snapshot = self.inspect_session(session, canonical=True)
        if snapshot is None:
            return None
        return next((pane for pane in snapshot.panes if pane.pane_id == pane_id), None)

    def _canonical(self, name: str) -> str:
        return self.session_name(name)

    def _is_managed(self, name: str) -> bool:
        return self.namespace is None or name.startswith(f"{self.namespace}-")

    @staticmethod
    def _command_text(command: Sequence[str]) -> str:
        if not command or any(not isinstance(part, str) or not part for part in command):
            raise TmuxError("command must be a non-empty argv sequence of non-empty strings")
        return shlex.join(command)

    @staticmethod
    def _validate_name(name: str, *, field: str) -> None:
        if not name or any(character.isspace() for character in name) or ":" in name:
            raise TmuxError(f"{field} must be non-empty and cannot contain whitespace or ':'")

    @staticmethod
    def _validate_environment(key: str, value: str) -> None:
        if not key or "=" in key or "\x00" in key or "\x00" in value:
            raise TmuxError("environment entries must be valid non-NUL KEY=VALUE pairs")

    def _tmux(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["tmux", "-S", str(self.socket_path), *args],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "TMUX": ""},
        )
        if check and result.returncode != 0:
            raise TmuxError(self._error_text(result, list(args)))
        return result

    @staticmethod
    def _error_text(result: subprocess.CompletedProcess[str], args: Sequence[str]) -> str:
        return f"tmux {' '.join(args)} failed ({result.returncode}): {result.stderr.strip()}"

    @staticmethod
    def _server_unavailable(result: subprocess.CompletedProcess[str]) -> bool:
        message = result.stderr.lower()
        return "no server running" in message or "error connecting to" in message

    @staticmethod
    def _not_found(result: subprocess.CompletedProcess[str]) -> bool:
        message = result.stderr.lower()
        return "can't find session" in message or "no such session" in message

    @staticmethod
    def _as_int(value: str) -> int:
        parsed = TmuxManager._maybe_int(value)
        if parsed is None:
            raise TmuxError(f"expected integer from tmux, got {value!r}")
        return parsed

    @staticmethod
    def _maybe_int(value: str) -> int | None:
        try:
            return int(value)
        except ValueError:
            return None
