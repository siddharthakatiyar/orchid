from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from execution.candidate import CandidateError, CandidateInputs
from execution.candidate_finalize import CandidateFinalizer, CommitIdentity, FinalizationInterrupted
from git.candidate import CandidateGit
from tests.execution.test_candidate_inputs import finish_editor, setup_inputs
from supervisor.demo import UPDATED_IMPLEMENTATION


AUTHOR = CommitIdentity("Orchid Fixture", "orchid-fixture@example.invalid", 1788134400)
COMMITTER = CommitIdentity("Orchid Finalizer", "orchid-finalizer@example.invalid", 1788134401)


def admitted(tmp_path, *, read_scope=("greeting.py", "test_greeting.py", "README.md"), required_checks=None):
    fixture, inputs, view = setup_inputs(tmp_path, read_scope=read_scope, required_checks=required_checks)
    result = finish_editor(inputs, view)
    capture = inputs.capture(view, result)
    decision = inputs.admit(view, capture)
    return fixture, inputs, view, capture, decision


def finalize(finalizer, view, capture, decision, **overrides):
    arguments = dict(candidate_ref=finalizer.candidate_ref(view.operation_id), expected_old_sha=None,
                     author=AUTHOR, committer=COMMITTER)
    arguments.update(overrides)
    return finalizer.finalize(view, capture, decision, **arguments)


def test_trusted_finalization_creates_exact_commit_preserves_checkout_and_unexposed_files(tmp_path):
    fixture, inputs, view, capture, decision = admitted(tmp_path, read_scope=("greeting.py", "test_greeting.py"))
    finalizer = CandidateFinalizer(inputs)
    primary_index = (fixture.repo / ".git/index").read_bytes()
    primary_source = (fixture.repo / "greeting.py").read_bytes()
    (Path(view.directory) / "greeting.py").write_text("mutable bytes are not committed")
    receipt = finalize(finalizer, view, capture, decision)
    assert receipt.commit_id != fixture.base_sha
    assert receipt.provenance == "orchid_trusted_finalizer"
    assert inputs.git.text("rev-parse", "HEAD") == fixture.base_sha
    assert inputs.git.text("rev-parse", "refs/heads/main") == fixture.base_sha
    assert (fixture.repo / ".git/index").read_bytes() == primary_index
    assert (fixture.repo / "greeting.py").read_bytes() == primary_source
    actual = {item.path: item for item in inputs.revision_files(receipt.commit_id)}
    assert inputs.git.read_object(actual["greeting.py"].object_id, "blob", limit=1024) == UPDATED_IMPLEMENTATION.encode()
    for path in ("README.md", ".gitignore"):
        assert actual[path] == next(item for item in view.base_entries if item.path == path)
    evidence = finalizer.verify(view, capture, decision, receipt)
    assert evidence.verified
    assert evidence.changed_paths == ("greeting.py", "test_greeting.py")
    assert inputs.store.get_task(view.task_id)["state"] == "DRAFT"
    assert inputs.store.list_reviews(view.task_id) == []
    assert inputs.store.list_actions(view.task_id) == []


def test_idempotent_repeated_finalization_has_one_commit_not_a_chain(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    first = finalize(finalizer, view, capture, decision)
    second = finalize(finalizer, view, capture, decision)
    assert first == second
    raw = inputs.git.read_object(second.commit_id, "commit", limit=4096)
    assert raw.split(b"\n\n", 1)[0].splitlines().count(f"parent {view.base_sha}".encode()) == 1
    assert f"parent {first.commit_id}".encode() not in raw


@pytest.mark.parametrize("stage", ["capture", "objects", "publication"])
def test_recovery_reconciles_stored_objects_and_ref_without_redispatch(tmp_path, stage):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    candidate_ref = finalizer.candidate_ref(view.operation_id)
    if stage != "capture":
        with pytest.raises(FinalizationInterrupted):
            finalize(finalizer, view, capture, decision, interrupt_after=stage)
    if stage == "objects":
        assert inputs.store.get_artifact("candidate-v1-offline-1-objects") is None
        assert finalizer._current_ref(candidate_ref) is None
    elif stage == "publication":
        assert finalizer._current_ref(candidate_ref) is not None
        assert inputs.store.get_artifact("candidate-v1-offline-1-receipt") is None
    # Fresh orchestration objects reload persisted source/capture evidence.
    restarted = CandidateInputs(task=inputs.task, store=inputs.store,
                                git=CandidateGit(inputs.git.repository, inputs.git.control), authority=inputs.authority)
    source = restarted.load_source(view.operation_id)
    captured = restarted.load_capture(source)
    decision2 = restarted.admit(source, captured)
    recovered = finalize(CandidateFinalizer(restarted), source, captured, decision2)
    assert recovered == finalize(CandidateFinalizer(restarted), source, captured, decision2)
    assert restarted.store.get_artifact("candidate-v1-offline-1-receipt") is not None


@pytest.mark.parametrize("field", ["author", "committer", "expected_old_sha"])
def test_operation_identity_cannot_be_reused_with_different_inputs(tmp_path, field):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    first = finalize(finalizer, view, capture, decision)
    changes = {"author": replace(AUTHOR, timestamp=AUTHOR.timestamp + 1),
               "committer": replace(COMMITTER, name="Other Finalizer"),
               "expected_old_sha": view.base_sha}
    with pytest.raises(CandidateError, match="operation_conflict"):
        finalize(finalizer, view, capture, decision, **{field: changes[field]})
    assert finalizer._current_ref(first.candidate_ref) == first.commit_id


def test_conflicting_ref_is_not_overwritten(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    ref = finalizer.candidate_ref(view.operation_id)
    inputs.git.run("update-ref", ref, view.base_sha)
    with pytest.raises(CandidateError, match="ref_conflict"):
        finalize(finalizer, view, capture, decision)
    assert finalizer._current_ref(ref) == view.base_sha


def test_symbolic_candidate_ref_cannot_redirect_to_main(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    ref = finalizer.candidate_ref(view.operation_id)
    inputs.git.run("symbolic-ref", ref, "refs/heads/main")
    with pytest.raises(CandidateError, match="ref_symbolic"):
        finalize(finalizer, view, capture, decision)
    assert inputs.git.text("rev-parse", "refs/heads/main") == view.base_sha
    assert inputs.git.text("symbolic-ref", ref) == "refs/heads/main"


@pytest.mark.parametrize("name", ["refs/heads/main", "HEAD", "refs/heads/integration/mvp-foundation", "refs/orchid/candidates/other/op"])
def test_only_explicit_operation_candidate_namespace_is_allowed(tmp_path, name):
    _, inputs, view, capture, decision = admitted(tmp_path)
    with pytest.raises(CandidateError, match="ref_not_authorized"):
        finalize(CandidateFinalizer(inputs), view, capture, decision, candidate_ref=name)


@pytest.mark.parametrize("stage", ["capture", "admission", "intent", "objects"])
def test_finalization_tampering_fails_closed(tmp_path, stage):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    if stage in {"intent", "objects"}:
        with pytest.raises(FinalizationInterrupted):
            finalize(finalizer, view, capture, decision, interrupt_after="publication")
        path = inputs.authority / "manifests" / f"candidate-v1-offline-1-{stage}.json"
        path.write_text("{}")
    elif stage == "capture":
        (Path(capture.staging) / capture.files[0].sha256).write_text("tampered")
    else:
        decision = replace(decision, changed_paths=("README.md",))
    with pytest.raises(CandidateError):
        finalize(finalizer, view, capture, decision)


def test_recovery_ref_conflict_after_object_creation_fails(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    with pytest.raises(FinalizationInterrupted):
        finalize(finalizer, view, capture, decision, interrupt_after="objects")
    ref = finalizer.candidate_ref(view.operation_id)
    inputs.git.run("update-ref", ref, view.base_sha)
    with pytest.raises(CandidateError, match="ref_conflict"):
        finalize(finalizer, view, capture, decision)
    assert finalizer._current_ref(ref) == view.base_sha


def test_primary_checkout_mutation_blocks_recovery(tmp_path):
    fixture, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    with pytest.raises(FinalizationInterrupted):
        finalize(finalizer, view, capture, decision, interrupt_after="objects")
    (fixture.repo / "README.md").write_text("concurrent owner change")
    with pytest.raises(CandidateError, match="protected_checkout_changed"):
        finalize(finalizer, view, capture, decision)
    assert finalizer._current_ref(finalizer.candidate_ref(view.operation_id)) is None


def test_hooks_filters_signing_and_ambient_git_authority_are_not_executed(tmp_path, monkeypatch):
    fixture, inputs, view, capture, decision = admitted(tmp_path)
    sentinel = tmp_path / "generated-hook-filter-sentinel"
    hooks = fixture.repo / ".git/hooks"
    hooks.mkdir(exist_ok=True)
    command = f"#!/bin/sh\nprintf generated >> '{sentinel}'\n"
    for name in ("reference-transaction", "post-commit", "pre-commit"):
        (hooks / name).write_text(command)
        (hooks / name).chmod(0o755)
    config = fixture.repo / ".git/config"
    config.write_text(config.read_text() + f'\n[core]\n\thooksPath = {hooks}\n[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = {hooks / "pre-commit"}\n[filter "generated"]\n\tclean = {hooks / "pre-commit"}\n\trequired = true\n')
    # Owner attributes are deliberately outside the pinned source view.
    (fixture.repo / ".gitattributes").write_text("*.py filter=generated text eol=crlf\n")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "wrong"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "ambient-index"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.hooksPath")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(hooks))
    receipt = finalize(CandidateFinalizer(inputs), view, capture, decision)
    assert not sentinel.exists()
    assert not (tmp_path / "ambient-index").exists()
    assert receipt.provenance == "orchid_trusted_finalizer"
    assert inputs.git.text("rev-parse", "HEAD") == view.base_sha


def test_cas_detects_change_between_inspection_and_publication(tmp_path, monkeypatch):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    ref = finalizer.candidate_ref(view.operation_id)
    original = inputs.git.run

    def move_ref(*args, **kwargs):
        if args[:2] == ("update-ref", "--no-deref"):
            original("update-ref", ref, view.base_sha)
        return original(*args, **kwargs)

    monkeypatch.setattr(inputs.git, "run", move_ref)
    with pytest.raises(CandidateError, match="ref_conflict"):
        finalize(finalizer, view, capture, decision)
    assert finalizer._current_ref(ref) == view.base_sha
    assert inputs.git.text("rev-parse", "refs/heads/main") == view.base_sha


def test_symbolic_race_never_redirects_publication_to_protected_ref(tmp_path, monkeypatch):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    ref = finalizer.candidate_ref(view.operation_id)
    original = inputs.git.run

    def redirect(*args, **kwargs):
        if args[:2] == ("update-ref", "--no-deref"):
            original("symbolic-ref", ref, "refs/heads/main")
        return original(*args, **kwargs)

    monkeypatch.setattr(inputs.git, "run", redirect)
    with pytest.raises(CandidateError, match="ref_conflict"):
        finalize(finalizer, view, capture, decision)
    assert inputs.git.text("rev-parse", "refs/heads/main") == view.base_sha


def test_missing_receipted_commit_is_not_silently_recreated(tmp_path, monkeypatch):
    _, inputs, view, capture, decision = admitted(tmp_path)
    finalizer = CandidateFinalizer(inputs)
    receipt = finalize(finalizer, view, capture, decision)
    obj = inputs.git.git_dir / "objects" / receipt.commit_id[:2] / receipt.commit_id[2:]
    assert obj.is_file()
    obj.unlink()  # Only a generated disposable object's integrity is attacked.
    original = inputs.git.run

    def forbid_repair(*args, **kwargs):
        assert args[0] not in {"hash-object", "commit-tree", "update-ref"}
        return original(*args, **kwargs)

    monkeypatch.setattr(inputs.git, "run", forbid_repair)
    with pytest.raises(ValueError):
        finalize(finalizer, view, capture, decision)
    assert not obj.exists()


def test_finalization_rechecks_terminal_editor_evidence(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path)
    terminal = inputs.store.get_artifact("candidate-v1-offline-1-editor-terminal")["payload"]
    path = Path(terminal["journal_path"])
    journal = json.loads(path.read_text())
    journal["state"] = "running"
    path.write_text(json.dumps(journal))
    with pytest.raises(CandidateError, match="evidence_uncertain"):
        finalize(CandidateFinalizer(inputs), view, capture, decision)


def test_empty_hook_directory_is_verified_before_every_git_operation(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path)
    (inputs.git.hooks / "reference-transaction").write_text("generated sentinel")
    with pytest.raises(ValueError, match="hooks_directory_not_empty"):
        finalize(CandidateFinalizer(inputs), view, capture, decision)


def test_binary_and_crlf_bytes_are_preserved_without_filters(tmp_path):
    _, inputs, view = setup_inputs(tmp_path)
    content = b"opaque\x00bytes\r\nnot executed\r\n"
    result = finish_editor(inputs, view, script=f"Path('greeting.py').write_bytes({content!r})")
    capture = inputs.capture(view, result)
    decision = inputs.admit(view, capture)
    receipt = finalize(CandidateFinalizer(inputs), view, capture, decision)
    file = next(item for item in inputs.revision_files(receipt.commit_id) if item.path == "greeting.py")
    assert inputs.git.read_object(file.object_id, "blob", limit=1024) == content
    assert inputs.store.list_reviews(view.task_id) == []


def test_sha256_repository_uses_full_native_object_ids(tmp_path):
    _, inputs, view = setup_inputs(tmp_path, object_format="sha256")
    result = finish_editor(inputs, view)
    capture = inputs.capture(view, result)
    decision = inputs.admit(view, capture)
    receipt = finalize(CandidateFinalizer(inputs), view, capture, decision)
    assert view.object_format == "sha256"
    assert all(len(value) == 64 for value in (view.base_sha, receipt.tree_id, receipt.commit_id))
    assert CandidateFinalizer(inputs).verify(view, capture, decision, receipt).verified


def test_candidate_ref_namespace_directory_alias_is_rejected(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path)
    (inputs.git.git_dir / "refs/orchid").symlink_to(inputs.git.git_dir / "refs/heads", target_is_directory=True)
    with pytest.raises(CandidateError, match="ref_aliased"):
        finalize(CandidateFinalizer(inputs), view, capture, decision)
    assert inputs.git.text("rev-parse", "refs/heads/main") == view.base_sha


def test_unexposed_empty_base_subtree_is_preserved(tmp_path):
    _, inputs, _ = setup_inputs(tmp_path)
    base = inputs.git.read_object(inputs.task["base_sha"], "commit", limit=4096)
    old_tree = base.splitlines()[0][5:].decode()
    raw_tree = inputs.git.read_object(old_tree, "tree", limit=4096)
    empty_tree = inputs.git.run("hash-object", "-w", "-t", "tree", "--stdin", data=b"").stdout.decode().strip()
    # In this fixture 'empty/' sorts immediately before greeting.py.
    before = raw_tree.index(b"100644 greeting.py\0")
    new_tree_bytes = raw_tree[:before] + b"40000 empty\0" + bytes.fromhex(empty_tree) + raw_tree[before:]
    tree = inputs.git.run("hash-object", "-w", "-t", "tree", "--stdin", data=new_tree_bytes).stdout.decode().strip()
    commit_bytes = base.replace(old_tree.encode(), tree.encode(), 1)
    new_base = inputs.git.run("hash-object", "-w", "-t", "commit", "--stdin", data=commit_bytes).stdout.decode().strip()
    task = inputs.task
    task["base_sha"] = new_base
    task["task_id"] = "EMPTY"
    task["required_commit"]["trailers"]["Orchid-Task"] = "EMPTY"
    inputs.store.create_task("EMPTY", task["project_id"], "Empty subtree", new_base, contract=task)
    scoped = CandidateInputs(task=task, store=inputs.store, git=inputs.git, authority=inputs.authority)
    view = scoped.prepare(operation_id="with-empty", directory=tmp_path / "with-empty", read_scope=("greeting.py", "test_greeting.py"))
    result = finish_editor(scoped, view)
    capture = scoped.capture(view, result)
    decision = scoped.admit(view, capture)
    receipt = finalize(CandidateFinalizer(scoped), view, capture, decision)
    final_tree = scoped.git.read_object(receipt.tree_id, "tree", limit=4096)
    assert b"40000 empty\0" + bytes.fromhex(empty_tree) in final_tree


def test_missing_promisor_blob_cannot_trigger_a_remote_helper(tmp_path):
    _, inputs, view, _, _ = admitted(tmp_path)
    sentinel = tmp_path / "generated-remote-sentinel"
    helper = tmp_path / "generated-remote-helper"
    helper.write_text(f"#!/bin/sh\nprintf generated > '{sentinel}'\n")
    helper.chmod(0o755)
    config = inputs.git.git_dir / "config"
    config.write_text(config.read_text() + f'\n[extensions]\n\tpartialClone = origin\n'
                      f'[remote "origin"]\n\turl = ext::{helper}\n\tpromisor = true\n\tpartialCloneFilter = blob:none\n')
    oid = view.files[0].object_id
    (inputs.git.git_dir / "objects" / oid[:2] / oid[2:]).unlink()
    with pytest.raises(ValueError):
        inputs.git.read_object(oid, "blob", limit=4096)
    assert not sentinel.exists()
