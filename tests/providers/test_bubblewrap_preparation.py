"""Generated source and fake tool runners: never a native qualification."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile

import pytest

from tools import prepare_bubblewrap as prep


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    evidence = tmp_path / "evidence"
    evidence.mkdir(mode=0o700)
    payload = b"generated source; never compiled\n"
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w:xz") as archive:
        member = tarfile.TarInfo("bubblewrap-0.12.0/bubblewrap.c")
        member.size = len(payload)
        archive.addfile(member, io.BytesIO(payload))
    members = {"bubblewrap.c": {"mode": "100644", "sha256": prep.sha(payload),
               "git_blob": hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()}}
    tag = (f"object {prep.COMMIT}\ntype commit\ntag v0.12.0\n\n"
           "generated signature fixture\n-----BEGIN PGP SIGNATURE-----\nfake\n").encode()
    files = {"bubblewrap-0.12.0.tar.xz": tar.getvalue(), "maintainer.asc": b"generated key",
             "tag.raw": tag, "source-files.json": json.dumps(members).encode()}
    for name, content in files.items():
        (evidence / name).write_bytes(content)
    monkeypatch.setattr(prep, "INPUT_HASHES", {name: prep.sha(value) for name, value in files.items()})
    monkeypatch.setattr(prep, "TAG", hashlib.sha1(b"tag " + str(len(tag)).encode() + b"\0" + tag).hexdigest())
    monkeypatch.setattr(prep.platform, "machine", lambda: "x86_64")
    original = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda p: True if str(p) in {"/usr/bin/" + t for t in prep.TOOLS} else original(p))
    calls = []

    def runner(argv, *, cwd, env):
        calls.append((argv, env))
        stdout = "1.12.0\n"
        if "--verify" in argv:
            stdout = "[GNUPG:] VALIDSIG " + prep.SIGNER + " 2026-08-26\n"
        elif argv[:2] == ["/usr/bin/pkg-config", "--modversion"]:
            stdout = "3.9\n"
        elif argv[0] == "/usr/bin/ninja" and "-C" in argv:
            artifact = cwd / "build/bwrap"
            artifact.write_bytes(b"generated nonexecutable ELF stand-in")
            artifact.chmod(0o700)
        elif argv[:2] == ["/usr/bin/readelf", "-h"]:
            stdout = "ELF64 Advanced Micro Devices X86-64\n"
        elif argv[:2] == ["/usr/bin/readelf", "-l"]:
            stdout = "Requesting program interpreter: /lib64/ld-linux-x86-64.so.2\n"
        elif argv[:2] == ["/usr/bin/readelf", "-d"]:
            stdout = "\n".join("(NEEDED) Shared library: [" + x + "]" for x in ("libcap.so.2", "libselinux.so.1", "libc.so.6"))
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    return evidence, evidence / "prepared", runner, calls


@pytest.mark.parametrize("name", list(prep.INPUT_HASHES))
def test_wrong_provenance_hash_never_runs_a_command(fixture, name):
    evidence, output, runner, calls = fixture
    (evidence / name).write_bytes(b"changed")
    with pytest.raises(prep.PreparationError, match="hash mismatch"):
        prep.prepare(evidence, output, runner=runner)
    assert not calls and not output.exists()


def test_missing_provenance_never_runs(fixture):
    evidence, output, runner, calls = fixture
    (evidence / "tag.raw").unlink()
    with pytest.raises(prep.PreparationError, match="missing regular"):
        prep.prepare(evidence, output, runner=runner)
    assert not calls


@pytest.mark.parametrize("kind", ["failed", "missing", "wrong_signer"])
def test_required_signature_cannot_be_faked_by_success_exit(fixture, kind):
    evidence, output, runner, calls = fixture
    def changed(argv, **kwargs):
        result = runner(argv, **kwargs)
        if "--verify" in argv:
            result.returncode = 1 if kind == "failed" else 0
            result.stdout = "" if kind != "wrong_signer" else "[GNUPG:] VALIDSIG " + "0" * 40 + " rest"
        return result
    result = prep.prepare(evidence, output, runner=changed)
    assert result["status"] == "blocked" and result["artifact"] is None
    assert not any(a[0] == "/usr/bin/meson" for a, _ in calls)


@pytest.mark.linux_only
@pytest.mark.parametrize("kind", ["host_arch", "artifact_arch", "library", "interpreter", "rpath", "old_selinux"])
def test_architecture_and_dependency_rejections(fixture, monkeypatch, kind):
    evidence, output, runner, _ = fixture
    if kind == "host_arch":
        monkeypatch.setattr(prep.platform, "machine", lambda: "aarch64")
    def changed(argv, **kwargs):
        result = runner(argv, **kwargs)
        if kind == "artifact_arch" and argv[:2] == ["/usr/bin/readelf", "-h"]:
            result.stdout = "ELF64 AArch64"
        if kind == "library" and argv[:2] == ["/usr/bin/readelf", "-d"]:
            result.stdout += "\n(NEEDED) Shared library: [libunexpected.so.1]"
        if kind == "rpath" and argv[:2] == ["/usr/bin/readelf", "-d"]:
            result.stdout += "\n(RUNPATH) Library runpath: [/untrusted]"
        if kind == "interpreter" and argv[:2] == ["/usr/bin/readelf", "-l"]:
            result.stdout = "/unexpected/loader"
        if kind == "old_selinux" and argv == ["/usr/bin/pkg-config", "--modversion", "libselinux"]:
            result.stdout = "2.0.0\n"
        return result
    result = prep.prepare(evidence, output, runner=changed)
    assert result["status"] == "blocked" and result["artifact"] is None
    assert not (output / "stage/bwrap").exists()


@pytest.mark.parametrize("kind", ["existing", "symlink", "substitution"])
def test_output_root_is_exclusive_and_bound(fixture, kind):
    evidence, output, runner, calls = fixture
    if kind == "existing":
        output.mkdir(mode=0o700)
    elif kind == "symlink":
        other = evidence / "other"
        other.mkdir(mode=0o700)
        output.symlink_to(other)
    def changed(argv, **kwargs):
        result = runner(argv, **kwargs)
        output.rename(evidence / "original")
        output.mkdir(mode=0o700)
        return result
    with pytest.raises((FileExistsError, prep.PreparationError)):
        prep.prepare(evidence, output, runner=changed if kind == "substitution" else runner)
    assert not (output / "manifest.json").exists()


def test_missing_build_tools_do_not_trigger_install_or_network(fixture, monkeypatch):
    evidence, output, runner, calls = fixture
    original = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda p: False if str(p) in {"/usr/bin/meson", "/usr/bin/ninja"} else original(p))
    result = prep.prepare(evidence, output, runner=runner)
    assert result["missing_packages"] == ["meson", "ninja-build"]
    assert result["status"] == "blocked" and result["artifact"] is None
    assert all(argv[0] in {"/usr/bin/gpg", "/usr/bin/pkg-config"} for argv, _ in calls)


@pytest.mark.parametrize("tool", ["meson", "ninja"])
def test_build_failure_never_creates_ready_artifact(fixture, tool):
    evidence, output, runner, calls = fixture
    def failed(argv, **kwargs):
        result = runner(argv, **kwargs)
        if argv[0] == "/usr/bin/" + tool and "--version" not in argv:
            result.returncode = 1
        return result
    result = prep.prepare(evidence, output, runner=failed)
    assert result["status"] == "blocked" and result["artifact"] is None
    assert not (output / "stage/bwrap").exists()


@pytest.mark.linux_only
def test_preparation_only_uses_fixed_offline_commands_and_private_environment(fixture, monkeypatch):
    evidence, output, runner, calls = fixture
    for name in ("OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY", "SSH_AUTH_SOCK", "CC", "LD_PRELOAD", "CFLAGS"):
        monkeypatch.setenv(name, "must-not-be-inherited")
    before_env = dict(os.environ)
    repo = Path(prep.__file__).resolve().parents[1]
    protected = [repo / "src/providers/codex_launch.py", repo / "docs/phase2a3d_codex_containment_qualification.json"]
    before = {p: p.read_bytes() for p in protected}
    result = prep.prepare(evidence, output, runner=runner)
    assert result["status"] == "prepared_not_qualified"
    assert result["qualified"] is result["installed"] is False
    assert result["artifact"]["sha256"] == prep.sha((output / "stage/bwrap").read_bytes())
    assert dict(os.environ) == before_env
    assert all(p.read_bytes() == content for p, content in before.items())
    allowed = {"/usr/bin/gpg", "/usr/bin/pkg-config", "/usr/bin/cc", "/usr/bin/meson", "/usr/bin/ninja", "/usr/bin/readelf"}
    for argv, env in calls:
        assert argv[0] in allowed
        assert not {"sudo", "install", "test", "ldd", "--not-a-security-boundary"}.intersection(argv)
        assert env["PATH"] == "/usr/bin:/bin" and env["HOME"] == str(output / "home")
        assert set(env) == {"PATH", "HOME", "TMPDIR", "GNUPGHOME", "LC_ALL", "TZ", "CC", "SOURCE_DATE_EPOCH", "PYTHONNOUSERSITE"}
        assert env["CC"] == "/usr/bin/cc"
    setup = next(argv for argv, _ in calls if argv[:2] == ["/usr/bin/meson", "setup"])
    assert "--wrap-mode=nodownload" in setup and "-Dtests=false" in setup
    assert "-Dassume_kernel=5.6.0" in setup
    assert next(argv for argv, _ in calls if argv[:2] == ["/usr/bin/ninja", "-C"])[-2:] == ["-j2", "bwrap"]


def test_archive_member_hash_mismatch_is_not_a_source_review(fixture):
    evidence, _, _, _ = fixture
    mapping = json.loads((evidence / "source-files.json").read_text())
    mapping["bubblewrap.c"]["sha256"] = "0" * 64
    with pytest.raises(prep.PreparationError, match="source member identity"):
        prep.archive_members((evidence / "bubblewrap-0.12.0.tar.xz").read_bytes(), mapping)


@pytest.mark.linux_only
def test_changed_artifact_during_staging_is_not_ready(fixture, monkeypatch):
    evidence, output, runner, _ = fixture
    original = prep.inspect_elf
    def inspect_then_change(path, call):
        result = original(path, call)
        path.write_bytes(b"replacement after inspection")
        return result
    monkeypatch.setattr(prep, "inspect_elf", inspect_then_change)
    result = prep.prepare(evidence, output, runner=runner)
    assert result["status"] == "blocked" and result["artifact"] is None
    assert "artifact changed" in result["reason"]


@pytest.mark.parametrize("option", ["--install", "--sudo", "--download", "--wrap-mode=default", "--run-tests"])
def test_no_cli_network_install_or_workload_escape(option):
    with pytest.raises(SystemExit) as error:
        prep.parse_args(["/evidence", "/evidence/output", option])
    assert error.value.code == 2
