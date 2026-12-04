"""Deterministic preparation checks; no compiler, network, or native sandbox."""
import copy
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


@pytest.mark.linux_only
def test_fetch_refuses_inconsistent_lock_before_running_cargo(source, monkeypatch, capsys):
    root, env = source
    record = preparation.inspect_source(root, env)
    record["patched"] = True
    monkeypatch.setattr(preparation, "inspect_source", lambda *args: record)
    monkeypatch.setattr("sys.argv", ["prepare", str(root), str(root), "--action", "fetch"])
    def unexpected(*args, **kwargs):
        pytest.fail("compiler or dependency command must not run after lock mismatch")
    monkeypatch.setattr(preparation.subprocess, "check_output", unexpected)
    with pytest.raises(ValueError, match="reviewed corrected lock"):
        preparation.main()
    assert not (root / "prepared-fetch.log").exists()


@pytest.fixture
def lock_pair(tmp_path):
    rust = workspace(tmp_path)
    (rust / "cli/Cargo.toml").write_text('[package]\nname="local-tool"\nversion.workspace=true\n')
    metadata = {"packages": [{"name": "local-tool", "version": "0.153.4", "source": None,
        "manifest_path": str(rust / "cli/Cargo.toml"), "dependencies": []}]}
    registry = "registry+https://github.com/rust-lang/crates.io-index"
    git = "git+https://example.invalid/library?rev=abc#abc"
    original = {"version": 4, "package": [
        {"name": "local-tool", "version": "0.0.0", "dependencies": ["local-tool 9.0.0", "git-lib", "unrelated"]},
        {"name": "local-tool", "version": "9.0.0", "source": registry, "checksum": "a" * 64},
        {"name": "git-lib", "version": "1.0.0", "source": git, "dependencies": ["local-tool 0.0.0"]},
        {"name": "unrelated", "version": "0.0.0"},
    ]}
    mapping = preparation.local_identity_mapping(rust, original, metadata)
    corrected = copy.deepcopy(original)
    corrected["package"][0]["version"] = "0.153.4"
    corrected["package"][2]["dependencies"] = ["local-tool 0.153.4"]
    return rust, metadata, original, corrected, mapping


def test_exact_manifest_backed_correction_and_reference_forms(lock_pair):
    rust, metadata, original, corrected, mapping = lock_pair
    assert [m["name"] for m in mapping] == ["local-tool"]
    corrected["package"][0]["dependencies"][0] = (
        "local-tool 9.0.0 (registry+https://github.com/rust-lang/crates.io-index)")
    corrected["package"][0]["dependencies"][1] = "git-lib 1.0.0 (git+https://example.invalid/library?rev=abc#abc)"
    first = preparation.compare_locks(original, corrected, mapping)
    assert first["accepted"]
    assert first["mapped_original_graph_sha256"] == first["candidate_graph_sha256"]
    assert preparation.compare_locks(original, corrected, mapping) == first
    assert preparation.local_identity_mapping(rust, original, metadata) == mapping


@pytest.mark.parametrize("change", ["external-version", "checksum", "git-revision",
                                     "add-external", "remove-external", "edge", "unrelated-local", "metadata"])
def test_rejects_dependency_or_unrelated_lock_drift(lock_pair, change):
    _, _, original, candidate, mapping = lock_pair
    if change == "external-version":
        candidate["package"][1]["version"] = "9.0.1"
        candidate["package"][0]["dependencies"][0] = "local-tool 9.0.1"
    elif change == "checksum":
        candidate["package"][1]["checksum"] = "b" * 64
    elif change == "git-revision":
        candidate["package"][2]["source"] = "git+https://example.invalid/library?rev=def#def"
    elif change == "add-external":
        candidate["package"].append({"name": "new", "version": "1", "source": "registry+https://example.invalid"})
    elif change == "remove-external":
        del candidate["package"][1]
        candidate["package"][0]["dependencies"].remove("local-tool 9.0.0")
    elif change == "edge":
        candidate["package"][2]["dependencies"] = []
    elif change == "unrelated-local":
        candidate["package"][3]["version"] = "0.153.4"
    else:
        candidate["version"] = 3
    assert not preparation.compare_locks(original, candidate, mapping)["accepted"]


def test_independent_local_version_is_not_workspace_reconciliation(lock_pair):
    rust, metadata, original, _, _ = lock_pair
    (rust / "cli/Cargo.toml").write_text('[package]\nname="local-tool"\nversion="0.153.4"\n')
    with pytest.raises(ValueError, match="unreviewed local version"):
        preparation.local_identity_mapping(rust, original, metadata)


def test_renamed_local_path_dependency_must_have_manifest_identity(lock_pair):
    rust, metadata, original, _, _ = lock_pair
    metadata["packages"][0]["dependencies"] = [
        {"name": "local-tool", "rename": "different_alias", "path": str(rust / "cli")}]
    assert len(preparation.local_identity_mapping(rust, original, metadata)) == 1
    metadata["packages"][0]["dependencies"][0]["path"] = str(rust / "unknown-local")
    with pytest.raises(ValueError, match="missing from Cargo metadata"):
        preparation.local_identity_mapping(rust, original, metadata)


def test_gate_requires_original_identity_and_reviewed_comparison(source, monkeypatch):
    root, env = source
    monkeypatch.setattr(preparation, "SOURCE_COMMIT", "0" * 40)
    with pytest.raises(ValueError, match="source is not"):
        preparation.inspect_source(root, env)
    head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    monkeypatch.setattr(preparation, "SOURCE_COMMIT", head)
    monkeypatch.setattr(preparation, "LOCK_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="original official lockfile"):
        preparation.inspect_source(root, env)


def test_corrected_lock_without_comparison_is_rejected_before_cargo(source, monkeypatch):
    root, env = source
    lock = root / "codex-rs/Cargo.lock"
    lock.write_text(lock.read_text().replace('version="0.0.0"', 'version="0.153.4"'))
    monkeypatch.setattr(preparation, "CORRECTED_LOCK_SHA256", preparation.sha256(lock))
    monkeypatch.setattr(preparation, "COMPARISON", root / "missing-comparison.json")
    with pytest.raises(ValueError, match="comparison evidence missing"):
        preparation.inspect_source(root, env)


def test_later_lock_mutation_rejected_before_build_validation(source):
    root, env = source
    with (root / "codex-rs/Cargo.lock").open("a") as out:
        out.write("# unrelated later mutation\n")
    with pytest.raises(ValueError, match="outside the reviewed correction"):
        preparation.inspect_source(root, env)


@pytest.mark.linux_only
@pytest.mark.parametrize("action", ["apply", "reconcile"])
def test_repeated_preparation_does_not_rewrite_accepted_inputs(source, monkeypatch, capsys, action):
    root, _ = source
    record = {"patched": True, "corrected": True}
    monkeypatch.setattr(preparation, "inspect_source", lambda *args: record)
    monkeypatch.setattr("sys.argv", ["prepare", str(root), str(root), "--action", action])
    def unexpected(*args, **kwargs):
        pytest.fail("accepted preparation must not run another mutation")
    monkeypatch.setattr(preparation.subprocess, "run", unexpected)
    preparation.main()
    assert json.loads(capsys.readouterr().out) == record
