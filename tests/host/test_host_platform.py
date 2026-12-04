import json
import os
import subprocess
from pathlib import Path
import sys

import pytest

from host import (
    HostConfigError,
    SandboxUnavailableError,
    current_os,
    detect_capabilities,
    load_host_config,
    refuse_sandboxed_engines,
    require_sandbox,
)
from host.qualify import main


class _Engine:
    def __init__(self, kind, enabled=True):
        self.kind, self.enabled = kind, enabled


class _Config:
    def __init__(self, **engines):
        self.engines = engines


def _caps(os_name, **paths):
    return detect_capabilities(os_name=os_name, config=paths)


def test_host_config_has_both_platform_tables():
    assert "systemd_run" in load_host_config(os_name="linux")
    assert "ps" in load_host_config(os_name="darwin")


def test_host_config_rejects_malformed_file(tmp_path):
    bad = tmp_path / "host.yaml"
    bad.write_text("platforms: {}\n")
    with pytest.raises(HostConfigError):
        load_host_config(bad)


def test_darwin_never_reports_a_sandbox():
    caps = _caps("darwin", ps="/bin/ps", sandbox_exec="/usr/bin/sandbox-exec")
    assert not caps.sandbox and not caps.systemd_user and not caps.bwrap and not caps.apparmor
    with pytest.raises(SandboxUnavailableError, match="macOS"):
        require_sandbox(caps, what="codex")


def test_linux_without_tools_is_not_sandbox_capable():
    caps = _caps("linux", systemd_run="/nonexistent", systemctl="/nonexistent", bwrap="/nonexistent")
    assert not caps.sandbox
    with pytest.raises(SandboxUnavailableError, match="systemd user manager, bubblewrap"):
        require_sandbox(caps)


def test_sandboxed_engine_refused_but_mock_allowed():
    caps = _caps("darwin", ps="/bin/ps")
    refuse_sandboxed_engines(_Config(mock_local=_Engine("mock")), caps)
    refuse_sandboxed_engines(_Config(codex_cli=_Engine("codex_cli", enabled=False)), caps)
    with pytest.raises(SandboxUnavailableError, match="codex_cli"):
        refuse_sandboxed_engines(_Config(codex_cli=_Engine("codex_cli")), caps)


def test_qualify_reports_json_and_require_sandbox_exit_code(capsys):
    code = main(["qualify"])
    report = json.loads(capsys.readouterr().out)
    assert report["os"] == current_os() and code == 0
    if not report["sandbox"]:
        assert main(["qualify", "--require", "sandbox"]) == 2


def test_module_entry_point_runs():
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    out = subprocess.run([sys.executable, "-m", "host", "qualify"], capture_output=True, text=True, check=True, env=env)
    assert json.loads(out.stdout)["os"] == current_os()
