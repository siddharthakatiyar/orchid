"""One place that decides what this host can do.

Linux keeps the qualified systemd-run / Bubblewrap / AppArmor stack. macOS can run the
offline, mock-provider paths natively but has no sandbox backend, so anything that needs
containment is refused here with a stable error instead of failing deep inside a launcher.
"""

from __future__ import annotations

import os
import platform as _platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

from ruamel.yaml import YAML

DEFAULT_HOST_CONFIG = Path(__file__).resolve().parents[2] / "config" / "host.yaml"
HOST_CONFIG_ENV = "ORCHID_HOST_CONFIG"
SANDBOXED_ENGINE_KINDS = frozenset({"codex_cli", "claude_code", "opencode", "direct_api"})


class UnsupportedHostError(RuntimeError):
    """The operating system is neither Linux nor macOS."""


class HostConfigError(ValueError):
    """The host configuration file is missing or malformed."""


class SandboxUnavailableError(RuntimeError):
    """A sandboxed (real-agent) engine was requested on a host without a sandbox backend."""

    code = "SANDBOX_UNAVAILABLE"


def current_os() -> str:
    """Return ``"linux"`` or ``"darwin"``; anything else is unsupported."""

    name = sys.platform
    if name.startswith("linux"):
        return "linux"
    if name == "darwin":
        return "darwin"
    raise UnsupportedHostError(f"unsupported host platform: {name}")


def load_host_config(path: str | Path | None = None, *, os_name: str | None = None) -> dict[str, str]:
    """Return the tool-path table for one platform from ``config/host.yaml``."""

    source = Path(path or os.environ.get(HOST_CONFIG_ENV) or DEFAULT_HOST_CONFIG)
    try:
        document = YAML(typ="safe").load(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise HostConfigError(f"cannot read host config {source}: {error}") from error
    if not isinstance(document, Mapping) or document.get("host_config_version") != 1:
        raise HostConfigError("host config must declare host_config_version: 1")
    platforms = document.get("platforms")
    if not isinstance(platforms, Mapping):
        raise HostConfigError("host config needs a platforms mapping")
    table = platforms.get(os_name or current_os(), {})
    if not isinstance(table, Mapping) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in table.items()
    ):
        raise HostConfigError("host config platform entries must be string paths")
    return dict(table)


@dataclass(frozen=True)
class HostCapabilities:
    os: str
    machine: str
    python: str
    systemd_user: bool
    bwrap: bool
    bwrap_version: str | None
    apparmor: bool
    process_groups: bool
    process_inspection: str  # "proc" (Linux /proc), "ps" (macOS), or "none"
    sandbox: bool  # everything a sandboxed real-agent engine needs
    details: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _run(argv: list[str], timeout: float = 5.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _executable(path: str | None) -> bool:
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def detect_capabilities(
    *, os_name: str | None = None, config: Mapping[str, str] | None = None
) -> HostCapabilities:
    name = os_name or current_os()
    paths = dict(config) if config is not None else load_host_config(os_name=name)
    systemd = bwrap = apparmor = False
    bwrap_version: str | None = None
    details: dict[str, Any] = {"paths": paths}
    if name == "linux":
        manager = None
        if _executable(paths.get("systemd_run")) and _executable(paths.get("systemctl")):
            manager = _run([paths["systemctl"], "--user", "--no-ask-password", "--no-pager",
                            "show", "--property=Version"])
        systemd = bool(manager and manager.returncode == 0 and "Version=" in manager.stdout)
        if _executable(paths.get("bwrap")):
            version = _run([paths["bwrap"], "--version"])
            if version and version.returncode == 0:
                bwrap, bwrap_version = True, version.stdout.strip() or None
        flag = paths.get("apparmor_enabled_flag")
        try:
            apparmor = bool(flag) and Path(flag).read_text().strip() == "Y"
        except OSError:
            apparmor = False
        inspection = "proc" if Path("/proc/self/stat").exists() else "none"
    else:
        inspection = "ps" if _executable(paths.get("ps") or shutil.which("ps")) else "none"
        details["sandbox_exec_present"] = _executable(paths.get("sandbox_exec"))
        details["sandbox_note"] = (
            "sandbox-exec may exist but Orchid has no macOS sandbox backend; "
            "sandboxed real-agent execution is unsupported"
        )
    return HostCapabilities(
        os=name,
        machine=_platform.machine(),
        python=_platform.python_version(),
        systemd_user=systemd,
        bwrap=bwrap,
        bwrap_version=bwrap_version,
        apparmor=apparmor,
        process_groups=hasattr(os, "killpg"),
        process_inspection=inspection,
        sandbox=name == "linux" and systemd and bwrap and apparmor,
        details=details,
    )


def require_sandbox(capabilities: HostCapabilities | None = None, *, what: str = "this operation") -> None:
    """Raise ``SandboxUnavailableError`` unless the Linux sandbox stack is usable."""

    caps = capabilities or detect_capabilities()
    if caps.sandbox:
        return
    if caps.os == "darwin":
        raise SandboxUnavailableError(
            f"{what} needs the Linux systemd-run/Bubblewrap/AppArmor sandbox; macOS has no sandbox "
            "backend yet, so only offline mock execution is supported"
        )
    missing = [label for label, ok in (("systemd user manager", caps.systemd_user),
                                       ("bubblewrap", caps.bwrap),
                                       ("AppArmor", caps.apparmor)) if not ok]
    raise SandboxUnavailableError(f"{what} needs: {', '.join(missing)} (see `python -m host qualify`)")


def refuse_sandboxed_engines(config: Any, capabilities: HostCapabilities | None = None) -> None:
    """Refuse a resolved control-plane config that enables a real (sandboxed) engine here."""

    engines = getattr(config, "engines", None) or {}
    enabled = [
        alias
        for alias, engine in engines.items()
        if getattr(engine, "enabled", False)
        and str(getattr(getattr(engine, "kind", None), "value", getattr(engine, "kind", "")))
        in SANDBOXED_ENGINE_KINDS
    ]
    if enabled:
        require_sandbox(capabilities, what=f"enabled engine(s) {', '.join(sorted(enabled))}")
