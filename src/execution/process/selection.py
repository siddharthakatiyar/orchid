"""Process-runner selection: the single place that maps the host OS to an implementation.

* Linux: the original ``LocalProcessRunner`` (``/proc`` identity) and, for contained jobs,
  the systemd-run/systemctl ``UserManager`` in ``managed.py`` -- unchanged.
* macOS: ``MacProcessRunner`` (subprocess + process groups, ``ps`` identity). There is no
  managed-job/sandbox backend, so requesting one raises ``SandboxUnavailableError``.

Everything else imports ``LocalProcessRunner``, ``live_process_group_members`` and
``reconcile_process_journal`` from ``execution.process``, which re-exports the names chosen here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from host.platform import SandboxUnavailableError, current_os

from . import runner as _linux
from .mac import MacProcessRunner, mac_live_process_group_members, mac_reconcile_process_journal

LinuxProcessRunner = _linux.LocalProcessRunner


@runtime_checkable
class ProcessRunner(Protocol):
    """The surface the supervisor, providers and candidate pipeline rely on."""

    def start(self, command: Any, **kwargs: Any) -> Any: ...
    def poll(self, handle: Any) -> Any: ...
    def wait(self, handle: Any, *, timeout_seconds: float | None = None) -> Any: ...
    def cancel(self, handle: Any) -> Any: ...


_IS_DARWIN = current_os() == "darwin"

LocalProcessRunner = MacProcessRunner if _IS_DARWIN else LinuxProcessRunner
live_process_group_members = mac_live_process_group_members if _IS_DARWIN else _linux.live_process_group_members
reconcile_process_journal = mac_reconcile_process_journal if _IS_DARWIN else _linux.reconcile_process_journal


def select_process_runner(log_root: str | Path, **kwargs: Any) -> ProcessRunner:
    """Build the host's local (non-sandboxed) process runner."""

    return LocalProcessRunner(log_root, **kwargs)


def select_managed_manager() -> Any:
    """Return the systemd user manager used by contained jobs, or refuse off Linux."""

    if _IS_DARWIN:
        raise SandboxUnavailableError(
            "managed (systemd-run) jobs are Linux-only; macOS has no sandbox backend yet"
        )
    from .managed import UserManager

    return UserManager()
