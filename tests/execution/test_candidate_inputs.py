from __future__ import annotations

import json
import os
import signal
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from execution.candidate import CandidateError, CandidateInputs, CandidateLimits, source_path
from execution.process import LocalProcessRunner, ProcessJournalContext, ProcessState
from git.candidate import CandidateGit, CandidateGitError
from state import StateStore
from supervisor.demo import create_demo_fixture, UPDATED_IMPLEMENTATION, UPDATED_TEST


def setup_inputs(tmp_path, *, limits=CandidateLimits(), read_scope=("greeting.py", "test_greeting.py", "README.md"), object_format="sha1", required_checks=None):
    hooks = tmp_path / "empty-fixture-hooks"
    hooks.mkdir()
    fixture = create_demo_fixture(tmp_path / "fixture", git_environment={
        "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": str(hooks),
        "GIT_CONFIG_KEY_1": "init.templateDir", "GIT_CONFIG_VALUE_1": str(hooks),
        "GIT_DEFAULT_HASH": object_format,
    })
    authority = tmp_path / "authority"
    authority.mkdir()
    if required_checks is not None:
        from execution.candidate_checks import python_check_command
        fixture.ticket["required_tests"] = [
            {"test_id": check.check_id, "command": list(python_check_command(check)),
             "timeout_seconds": 10, "required": True} for check in required_checks
        ]
    store = StateStore(authority / "state.sqlite")
    store.create_project(fixture.ticket["project_id"], str(fixture.repo), "main")
    store.create_task(fixture.ticket["task_id"], fixture.ticket["project_id"], "Offline greeting",
                      fixture.base_sha, contract=fixture.ticket)
    git = CandidateGit(fixture.repo, authority)
    inputs = CandidateInputs(task=fixture.ticket, store=store, git=git, authority=authority, limits=limits)
    view = inputs.prepare(operation_id="offline-1", directory=tmp_path / "editable", read_scope=read_scope)
    return fixture, inputs, view


def finish_editor(inputs, view, *, script=None):
    # Explicitly trusted deterministic editor. Never import candidate code/tests.
    if script is None:
        script = (f"Path('greeting.py').write_text({UPDATED_IMPLEMENTATION!r})\n"
                  f"Path('test_greeting.py').write_text({UPDATED_TEST!r})\n")
    runner = LocalProcessRunner(inputs.authority / "process", cancellation_grace_seconds=.05)
    handle = runner.start((sys.executable, "-I", "-c", "from pathlib import Path\nimport os, time\nos.umask(0o022)\ntime.sleep(.03)\n" + script),
                          cwd=Path(view.directory), timeout_seconds=3,
                          environment={"PATH": "/usr/bin:/bin"}, inherit_ambient_environment=False,
                          run_id=view.operation_id,
                          journal_context=ProcessJournalContext(view.operation_id, view.sha256))
    result = runner.wait(handle)
    assert result.state is ProcessState.SUCCEEDED
    return result


def test_pinned_source_excludes_dirty_untracked_metadata_and_records_omissions(tmp_path):
    fixture, inputs, view = setup_inputs(tmp_path, read_scope=("greeting.py",))
    (fixture.repo / "greeting.py").write_text("dirty checkout")
    (fixture.repo / "untracked.txt").write_text("untracked checkout")
    second = inputs.prepare(operation_id="offline-2", directory=tmp_path / "second", read_scope=("greeting.py",))
    assert (Path(second.directory) / "greeting.py").read_bytes() == (Path(view.directory) / "greeting.py").read_bytes()
    assert sorted(p.name for p in Path(second.directory).iterdir()) == ["greeting.py"]
    assert second.omissions == (".gitignore", "README.md", "test_greeting.py")
    assert second.base_sha == fixture.base_sha
    assert second.object_format == "sha1"
    assert second.project_id == fixture.ticket["project_id"]
    assert len(second.sha256) == 64
    assert not (Path(second.directory) / ".git").exists()


def test_authorized_edits_are_sealed_admitted_and_recoverable_without_editor(tmp_path):
    fixture, inputs, view = setup_inputs(tmp_path)
    result = finish_editor(inputs, view)
    capture = inputs.capture(view, result, claimed_changes=("greeting.py", "test_greeting.py"))
    decision = inputs.admit(view, capture)
    assert decision.accepted and not decision.violations
    assert decision.changed_paths == ("greeting.py", "test_greeting.py")
    assert ".gitignore" in view.omissions
    assert ".gitignore" not in decision.changed_paths
    (Path(view.directory) / "greeting.py").write_text("mutation after capture")
    assert inputs.load_source(view.operation_id) == view
    recovered = inputs.load_capture(view)
    assert recovered == capture
    assert inputs.admitted_bytes(view, recovered, decision)["greeting.py"] == UPDATED_IMPLEMENTATION.encode()
    assert inputs.store.get_task(fixture.ticket["task_id"])["state"] == "DRAFT"
    assert not inputs.store.list_executions(fixture.ticket["task_id"])
    assert not (Path(view.directory) / ".orchid").exists()


@pytest.mark.parametrize("script,violation", [
    ("Path('README.md').write_text('changed')", "outside_owned_scope:README.md"),
    ("Path('new.py').write_text('new')", "addition_not_authorized:new.py"),
    ("Path('greeting.py').unlink()", "deletion_not_authorized:greeting.py"),
    ("Path('nested').mkdir(); Path('nested/.env').write_text('GENERATED=sentinel')", "control_path:nested/.env"),
    ("Path('.codex').mkdir(); Path('.codex/config.toml').write_text('generated=true')", "control_path:.codex/config.toml"),
    ("Path('greeting.py').chmod(0o755)", "mode_change_unsupported:greeting.py"),
    ("Path('empty').mkdir()", "unexpected_directory:empty"),
])
def test_whole_candidate_rejected_for_unauthorized_inventory(tmp_path, script, violation):
    _, inputs, view = setup_inputs(tmp_path)
    result = finish_editor(inputs, view, script=script)
    capture = inputs.capture(view, result)
    decision = inputs.admit(view, capture)
    assert not decision.accepted
    assert violation in decision.violations
    with pytest.raises(CandidateError, match="candidate_not_admitted"):
        inputs.admitted_bytes(view, capture, decision)
    # Retained evidence is not silently repaired to make admission pass.
    assert Path(capture.staging).exists()
    inputs.verify_capture(view, capture)


@pytest.mark.parametrize("script", [
    "Path('greeting.py').unlink(); Path('greeting.py').symlink_to('../generated-sentinel')",
    "import os; os.link('greeting.py', 'linked.py')",
    "import os; os.mkfifo('pipe')",
    "import socket; s=socket.socket(socket.AF_UNIX); s.bind('socket')",
    "Path('greeting.py').chmod(0o600)",
    "Path('.git').mkdir()",
])
def test_links_special_files_unsupported_modes_and_git_paths_fail_capture(tmp_path, script):
    _, inputs, view = setup_inputs(tmp_path)
    (tmp_path / "generated-sentinel").write_text("generated; never a credential")
    result = finish_editor(inputs, view, script=script)
    with pytest.raises((CandidateError, ValueError)):
        inputs.capture(view, result)
    assert inputs.store.get_artifact("candidate-v1-offline-1-rejection") is not None
    assert inputs.store.get_artifact("candidate-v1-offline-1-capture") is None


@pytest.mark.parametrize("path", ["../escape", "/absolute", "a/../b", "a//b", "./a", "a\\b", "a/./b"])
def test_concrete_paths_reject_traversal_and_ambiguity(path):
    with pytest.raises(ValueError):
        source_path(path, CandidateLimits())


@pytest.mark.parametrize("kind", ["file", "total", "count", "depth"])
def test_candidate_limits_fail_closed(tmp_path, kind):
    limits = CandidateLimits(max_file_bytes=1024, max_total_bytes=2048, max_entries=8, max_depth=3)
    _, inputs, view = setup_inputs(tmp_path, limits=limits)
    scripts = {
        "file": "Path('large').write_bytes(b'x'*1025)",
        "total": "Path('a').write_bytes(b'x'*1024); Path('b').write_bytes(b'y'*1024)",
        "count": "[Path('new'+str(i)).write_text('') for i in range(6)]",
        "depth": "Path('a/b/c/d').mkdir(parents=True)",
    }
    result = finish_editor(inputs, view, script=scripts[kind])
    with pytest.raises((CandidateError, CandidateGitError)):
        inputs.capture(view, result)


def test_incomplete_editor_change_claim_does_not_override_inventory(tmp_path):
    _, inputs, view = setup_inputs(tmp_path)
    result = finish_editor(inputs, view)
    capture = inputs.capture(view, result, claimed_changes=("greeting.py",))
    decision = inputs.admit(view, capture)
    assert not decision.accepted
    assert decision.changed_paths == ("greeting.py", "test_greeting.py")
    assert "change_claim_mismatch" in decision.violations


@pytest.mark.parametrize("mutation", ["result", "journal", "binding"])
def test_uncertain_terminal_evidence_blocks_capture(tmp_path, mutation):
    _, inputs, view = setup_inputs(tmp_path)
    result = finish_editor(inputs, view)
    if mutation == "result":
        result = replace(result, state=ProcessState.RUNNING)
    else:
        journal = json.loads(result.metadata_path.read_text())
        if mutation == "journal":
            journal["state"] = "running"
        else:
            journal["selected_snapshot_id"] = "other-authority"
        result.metadata_path.write_text(json.dumps(journal))
    with pytest.raises(CandidateError):
        inputs.capture(view, result)
    assert not (inputs.authority / "captures" / view.operation_id).exists()


def test_surviving_editor_child_blocks_capture(tmp_path):
    _, inputs, view = setup_inputs(tmp_path)
    script = ("import subprocess, sys\n"
              "subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)'])\n")
    result = finish_editor(inputs, view, script=script)
    pgid = json.loads(result.metadata_path.read_text())["pgid"]
    try:
        with pytest.raises(CandidateError, match="still_active"):
            inputs.capture(view, result)
    finally:
        os.killpg(pgid, signal.SIGKILL)


def test_detected_mutation_during_capture_fails(tmp_path, monkeypatch):
    import execution.candidate as module
    _, inputs, view = setup_inputs(tmp_path)
    result = finish_editor(inputs, view)
    original = module._read_file
    changed = False

    def mutate(parent, name, limit):
        nonlocal changed
        data = original(parent, name, limit)
        if name == "greeting.py" and not changed:
            changed = True
            (Path(view.directory) / name).write_text("changed after read")
        return data

    monkeypatch.setattr(module, "_read_file", mutate)
    with pytest.raises(CandidateError, match="capture_race"):
        inputs.capture(view, result)


@pytest.mark.parametrize("target", ["content", "file_manifest", "record", "admission"])
def test_captured_content_or_manifest_tampering_detected(tmp_path, target):
    _, inputs, view = setup_inputs(tmp_path)
    result = finish_editor(inputs, view)
    capture = inputs.capture(view, result)
    admission = inputs.admit(view, capture)
    if target == "content":
        (Path(capture.staging) / capture.files[0].sha256).write_bytes(b"tampered")
    elif target == "file_manifest":
        (inputs.authority / "manifests/candidate-v1-offline-1-capture.json").write_text("{}")
    elif target == "record":
        capture = replace(capture, files=capture.files[1:])
    else:
        admission = replace(admission, changed_paths=("README.md",))
    with pytest.raises(CandidateError):
        inputs.admitted_bytes(view, capture, admission)


def test_source_manifest_and_task_authority_cannot_be_replaced(tmp_path):
    _, inputs, view = setup_inputs(tmp_path)
    with pytest.raises(CandidateError, match="manifest_mismatch"):
        inputs.verify_source(replace(view, omissions=()))
    changed_task = inputs.task
    changed_task["owned_files"] = ["*"]
    with pytest.raises(CandidateError, match="task_authority_mismatch"):
        CandidateInputs(task=changed_task, store=inputs.store, git=inputs.git, authority=inputs.authority)


def test_symlinked_editing_root_and_overlapping_authority_rejected(tmp_path):
    _, inputs, view = setup_inputs(tmp_path)
    with pytest.raises(CandidateError, match="overlaps_authority"):
        inputs.prepare(operation_id="overlap", directory=inputs.authority / "edit", read_scope=("greeting.py",))
    result = finish_editor(inputs, view)
    original = Path(view.directory)
    moved = tmp_path / "moved"
    original.rename(moved)
    original.symlink_to(moved, target_is_directory=True)
    with pytest.raises(OSError):
        inputs.capture(view, result)


def test_unsupported_base_type_rejected(tmp_path):
    fixture, inputs, _ = setup_inputs(tmp_path)
    # Build only generated disposable objects with plumbing, no worktree/filter execution.
    link = inputs.git.run("hash-object", "-w", "--stdin", data=b"generated-target").stdout.strip()
    tree_data = b"120000 link\0" + bytes.fromhex(link.decode())
    tree = inputs.git.run("hash-object", "-w", "-t", "tree", "--stdin", data=tree_data).stdout.strip().decode()
    commit_data = f"tree {tree}\nauthor Fixture <f@example.invalid> 1 +0000\ncommitter Fixture <f@example.invalid> 1 +0000\n\nBase\n".encode()
    commit = inputs.git.run("hash-object", "-w", "-t", "commit", "--stdin", data=commit_data).stdout.strip().decode()
    task = inputs.task
    task["base_sha"] = commit
    task["task_id"] = "UNSUPPORTED"
    inputs.store.create_task(task["task_id"], task["project_id"], "Unsupported base", commit, contract=task)
    unsupported = CandidateInputs(task=task, store=inputs.store, git=inputs.git, authority=inputs.authority)
    with pytest.raises(CandidateError, match="base_type_unsupported"):
        unsupported.prepare(operation_id="unsupported", directory=tmp_path / "unsupported", read_scope=("*",))


def test_failed_capture_cannot_be_recovered_as_success_by_repairing_evidence(tmp_path, monkeypatch):
    _, inputs, view = setup_inputs(tmp_path)
    result = finish_editor(inputs, view)
    original = inputs.verify_capture

    def reject(*args):
        raise CandidateError("injected_postseal_failure")

    monkeypatch.setattr(inputs, "verify_capture", reject)
    with pytest.raises(CandidateError, match="injected_postseal_failure"):
        inputs.capture(view, result)
    monkeypatch.setattr(inputs, "verify_capture", original)
    with pytest.raises(CandidateError, match="operation_rejected"):
        inputs.load_capture(view)
