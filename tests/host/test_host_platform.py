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


@pytest.mark.parametrize("flag_contents", [None, "N", "Y"])
def test_linux_sandbox_requires_apparmor(tmp_path, monkeypatch, flag_contents):
    from host import platform

    flag = tmp_path / "apparmor"
    if flag_contents is not None:
        flag.write_text(flag_contents)
    monkeypatch.setattr(platform, "_executable", lambda path: True)

    def tool_output(argv):
        output = "Version=255" if argv[0] == "systemctl" else "bubblewrap 0.11.0"
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(platform, "_run", tool_output)
    caps = _caps("linux", systemd_run="systemd-run", systemctl="systemctl", bwrap="bwrap",
                 apparmor_enabled_flag=str(flag))
    assert caps.systemd_user and caps.bwrap
    assert caps.apparmor is caps.sandbox is (flag_contents == "Y")
    if flag_contents == "Y":
        require_sandbox(caps)
    else:
        with pytest.raises(SandboxUnavailableError, match="needs: AppArmor"):
            require_sandbox(caps)


def test_mock_supervisor_constructs_without_host_configuration(tmp_path, monkeypatch):
    from supervisor.demo import create_demo_fixture

    monkeypatch.setenv("ORCHID_HOST_CONFIG", str(tmp_path / "missing.yaml"))
    fixture = create_demo_fixture(tmp_path / "demo")
    fixture.configured_supervisor()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS-only managed-job refusal")
def test_first_contact_controller_refuses_before_creating_authority(tmp_path):
    from tools.run_first_contact_supervisor import run

    root = tmp_path / "first-contact"
    with pytest.raises(SandboxUnavailableError, match="Linux-only"):
        run(root, tmp_path / "proofs")
    assert not root.exists()
