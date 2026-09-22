"""Deterministic preparation checks; no compiler, network, or native sandbox."""
import json
from pathlib import Path
import subprocess

import pytest

from tools import prepare_codex_descriptor_candidate as preparation


def workspace(root, *, locked="0.0.0"):
    rust = root / "codex-rs"
    (rust / "cli").mkdir(parents=True)
    (rust / "Cargo.toml").write_text(
        '[workspace]\nmembers=["cli"]\n[workspace.package]\nversion="0.153.4"\n')
    (rust / "cli/Cargo.toml").write_text(
        '[package]\nname="codex-cli"\nversion.workspace=true\n')
    (rust / "Cargo.lock").write_text(
        f'version=4\n[[package]]\nname="codex-cli"\nversion="{locked}"\n')
    return rust


def test_reports_release_metadata_conflict_without_changing_inputs(tmp_path):
    rust = workspace(tmp_path)
    before = {p: p.read_bytes() for p in rust.rglob("*") if p.is_file()}
    assert preparation.lock_version_mismatches(rust) == [
        {"name": "codex-cli", "manifest": "0.153.4", "locked": "0.0.0"}]
    assert before == {p: p.read_bytes() for p in before}


def test_matching_local_metadata_is_not_confused_with_external_versions(tmp_path):
    rust = workspace(tmp_path, locked="0.153.4")
    with (rust / "Cargo.lock").open("a") as out:
        out.write('[[package]]\nname="dependency"\nversion="9.0.0"\nsource="registry+https://example.invalid"\n')
    assert preparation.lock_version_mismatches(rust) == []


def test_build_environment_excludes_ambient_credentials_and_overrides(tmp_path, monkeypatch):
    for key in ("OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY", "SSH_AUTH_SOCK",
                "CARGO_HOME", "RUSTFLAGS", "CODEX_HOME", "LD_PRELOAD"):
        monkeypatch.setenv(key, "hostile-inherited-value")
    environment = preparation.build_environment(tmp_path)
    assert "hostile-inherited-value" not in json.dumps(environment)
    assert environment["CARGO_HOME"] == str(tmp_path / "cargo-home")
    assert environment["CARGO_BUILD_JOBS"] == "2"


@pytest.fixture
def source(tmp_path, monkeypatch):
    rust = workspace(tmp_path)
    env = preparation.build_environment(tmp_path)
    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "-C", str(tmp_path), *args], env=env, text=True).strip()
    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Generated fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "core.hooksPath=/dev/null", "commit", "-qm", "fixture")
    monkeypatch.setattr(preparation, "SOURCE_COMMIT", git("rev-parse", "HEAD"))
    monkeypatch.setattr(preparation, "LOCK_SHA256", preparation.sha256(rust / "Cargo.lock"))
    return tmp_path, env


def test_preparation_rejects_lock_edit_and_unrelated_source_changes(source):
    root, env = source
    assert preparation.inspect_source(root, env)["patched"] is False
    other = root / "unrelated.txt"
    other.write_text("unexpected change")
    with pytest.raises(ValueError, match="source changes differ"):
        preparation.inspect_source(root, env)
    with (root / "codex-rs/Cargo.lock").open("a") as out:
        out.write("\n# changed\n")
    with pytest.raises(ValueError, match="lockfile has changed"):
        preparation.inspect_source(root, env)


def test_fetch_refuses_inconsistent_lock_before_running_cargo(source, monkeypatch, capsys):
    root, env = source
    record = preparation.inspect_source(root, env)
    record["patched"] = True
    monkeypatch.setattr(preparation, "inspect_source", lambda *args: record)
    monkeypatch.setattr("sys.argv", ["prepare", str(root), str(root), "--action", "fetch"])
    def unexpected(*args, **kwargs):
        pytest.fail("compiler or dependency command must not run after lock mismatch")
    monkeypatch.setattr(preparation.subprocess, "check_output", unexpected)
    with pytest.raises(ValueError, match="no metadata rewrite permitted"):
        preparation.main()
    assert not (root / "prepared-fetch.log").exists()
