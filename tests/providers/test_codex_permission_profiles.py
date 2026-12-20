from __future__ import annotations

import os
from pathlib import Path

import pytest

from contracts import ProviderRequest, WorkerInput
from providers import (
    CodexInvocationScratch,
    CodexPermissionError,
    ORCHID_READ_ONLY_PROFILE,
    ORCHID_WORKSPACE_PROFILE,
    PERMISSION_GLOB_SCAN_MAX_DEPTH,
    authorized_worktree_write_paths,
    build_permission_profile,
    validate_repository_boundary,
)


def _paths(tmp_path: Path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    runtime = tmp_path / "trusted-codex-runtime"
    runtime.write_text("fixture", encoding="utf-8")
    scratch = CodexInvocationScratch.create(
        scratch_base=tmp_path / "scratch-base",
        invocation_id="invocation-1",
        worktree_path=worktree,
    )
    return worktree, runtime, scratch


def _request(worktree: Path, *, context_packet=None, task_changes=None):
    task = {
        "contract_version": "1",
        "task_id": "CP-PERMISSION",
        "owned_files": ["src/**"],
        "prohibited_files": [".env"],
    }
    task.update(task_changes or {})
    worker = WorkerInput(
        execution_id="exec-permission",
        task=task,
        repository_path=worktree,
        worktree_path=worktree,
        context_packet=context_packet or {"context_manifest": {"items": []}},
        permitted_tools=("filesystem.write",),
        timeout_seconds=1,
        maximum_attempts=1,
        role="implement",
        input_sha="a" * 40,
    )
    return ProviderRequest("invoke-permission", worker, "openai_primary")


def test_workspace_profile_has_exact_containment_rules(tmp_path):
    worktree, runtime, scratch = _paths(tmp_path)
    authorized = worktree / "owned.py"
    authorized.write_text("value = 1\n", encoding="utf-8")
    profile = build_permission_profile(
        lifecycle_role="implement",
        worktree_path=worktree,
        scratch=scratch,
        trusted_runtime_paths=(runtime,),
        authorized_write_paths=(authorized,),
    )

    workspace = profile.filesystem[":workspace_roots"]
    assert profile.name == ORCHID_WORKSPACE_PROFILE
    assert profile.extends == ":workspace"
    assert profile.filesystem[":root"] == "deny"
    assert profile.filesystem[":minimal"] == "read"
    assert profile.filesystem[":tmpdir"] == "deny"
    assert profile.filesystem[":slash_tmp"] == "deny"
    assert workspace["."] == "read"
    assert workspace[".git"] == "read"
    assert workspace[".codex/**"] == "deny"
    assert workspace[".env"] == "deny"
    assert workspace["**/.env.*"] == "deny"
    assert profile.filesystem["glob_scan_max_depth"] == PERMISSION_GLOB_SCAN_MAX_DEPTH
    assert workspace["owned.py"] == "write"
    assert profile.filesystem[str(scratch.root)] == "write"
    assert profile.filesystem[str(runtime.resolve())] == "read"
    assert profile.network == {
        "dangerously_allow_all_unix_sockets": False,
        "enabled": False,
        "unix_sockets": {},
    }


def test_review_profile_is_read_only_except_exact_scratch(tmp_path):
    worktree, runtime, scratch = _paths(tmp_path)
    profile = build_permission_profile(
        lifecycle_role="review",
        worktree_path=worktree,
        scratch=scratch,
        trusted_runtime_paths=(runtime,),
    )

    assert profile.name == ORCHID_READ_ONLY_PROFILE
    assert profile.extends is None
    assert profile.filesystem[":workspace_roots"]["."] == "read"
    assert ".git" not in profile.filesystem[":workspace_roots"]
    write_rules = [
        path for path, access in profile.filesystem.items() if access == "write"
    ]
    assert write_rules == [str(scratch.root)]


def test_shell_environment_is_execution_local_and_strict(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/real/home/must-not-be-in-shell-policy")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/agent/socket")
    monkeypatch.setenv("UNRELATED_SECRET", "sk-orchid-fake-secret")
    worktree, runtime, scratch = _paths(tmp_path)
    profile = build_permission_profile(
        lifecycle_role="implement",
        worktree_path=worktree,
        scratch=scratch,
        trusted_runtime_paths=(runtime,),
    )

    assert profile.shell_environment == {
        "HOME": str(scratch.home),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PATH": "/usr/bin:/bin",
        "TMPDIR": str(scratch.tmp),
        "XDG_CACHE_HOME": str(scratch.cache),
        "XDG_CONFIG_HOME": str(scratch.config),
    }
    assert 'shell_environment_policy.inherit="none"' in profile.config_overrides
    for forbidden in (
        "/real/home/must-not-be-in-shell-policy",
        "/agent/socket",
        "sk-orchid-fake-secret",
        "SSH_AUTH_SOCK",
        "CODEX_HOME",
        "DBUS_SESSION_BUS_ADDRESS",
        "GPG_AGENT_INFO",
    ):
        assert forbidden not in profile.canonical_config


def test_generated_config_is_byte_deterministic_and_contains_no_credentials(tmp_path):
    worktree, runtime, scratch = _paths(tmp_path)
    first = build_permission_profile(
        lifecycle_role="implement",
        worktree_path=worktree,
        scratch=scratch,
        trusted_runtime_paths=(runtime,),
    )
    second = build_permission_profile(
        lifecycle_role="implement",
        worktree_path=worktree,
        scratch=scratch,
        trusted_runtime_paths=(runtime,),
    )

    assert first.canonical_config == second.canonical_config
    assert first.canonical_sha256 == second.canonical_sha256
    assert "credential" not in first.canonical_config.lower()
    assert "token" not in first.canonical_config.lower()
    assert "auth.json" not in first.canonical_config


def test_scratch_is_private_outside_worktree_and_success_cleanup_is_exact(tmp_path):
    worktree, _, scratch = _paths(tmp_path)
    assert worktree not in scratch.root.parents
    assert scratch.root.stat().st_mode & 0o077 == 0
    assert {path.name for path in scratch.root.iterdir()} == {
        "home",
        "tmp",
        "cache",
        "config",
    }
    scratch.cleanup()
    assert not scratch.root.exists()
    assert scratch.root.parent.is_dir()


def test_scratch_inside_worktree_is_rejected(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    with pytest.raises(CodexPermissionError) as error:
        CodexInvocationScratch.create(
            scratch_base=worktree / "scratch",
            invocation_id="invocation-1",
            worktree_path=worktree,
        )
    assert error.value.code == "codex_scratch_inside_worktree"


def test_external_repository_symlink_is_rejected_but_internal_symlink_is_allowed(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    internal = worktree / "internal.txt"
    internal.write_text("safe", encoding="utf-8")
    (worktree / "internal-link").symlink_to(internal)
    request = _request(worktree)
    assert validate_repository_boundary(request) == ()

    external = tmp_path / "external.txt"
    external.write_text("sentinel", encoding="utf-8")
    (worktree / "external-link").symlink_to(external)
    with pytest.raises(CodexPermissionError) as error:
        validate_repository_boundary(request)
    assert error.value.code == "codex_repository_symlink_escape"


@pytest.mark.parametrize(
    ("request_changes", "code"),
    [
        ({"task_changes": {"owned_files": ["../outside"]}}, "codex_repository_path_escape"),
        (
            {"context_packet": {"item": {"path": "../../outside"}}},
            "codex_context_path_escape",
        ),
    ],
)
def test_parent_traversal_and_context_escape_are_rejected(
    tmp_path, request_changes, code
):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    with pytest.raises(CodexPermissionError) as error:
        validate_repository_boundary(_request(worktree, **request_changes))
    assert error.value.code == code


def test_git_control_path_is_read_only_profile_input(tmp_path):
    worktree, runtime, scratch = _paths(tmp_path)
    dot_git = worktree / ".git"
    dot_git.mkdir()
    request = _request(worktree)
    git_paths = validate_repository_boundary(request)
    profile = build_permission_profile(
        lifecycle_role="implement",
        worktree_path=worktree,
        scratch=scratch,
        trusted_runtime_paths=(runtime,),
        git_read_paths=git_paths,
    )
    assert git_paths == ()
    assert str(dot_git.resolve()) not in profile.filesystem
    assert profile.filesystem[":workspace_roots"]["."] == "read"
    assert profile.filesystem[":workspace_roots"][".git"] == "read"


def test_owned_patterns_resolve_only_existing_regular_files(tmp_path):
    worktree = tmp_path / "worktree"
    (worktree / "src").mkdir(parents=True)
    owned = worktree / "src" / "owned.py"
    owned.write_text("value = 1\n", encoding="utf-8")
    (worktree / "src" / "directory").mkdir()
    request = _request(
        worktree, task_changes={"owned_files": ["src/**", "future.py"]}
    )
    assert authorized_worktree_write_paths(request) == (owned.resolve(),)


def test_owned_recursive_tail_includes_nested_files_but_not_siblings(tmp_path):
    worktree = tmp_path / "worktree"
    nested = worktree / "src" / "feature" / "model.py"
    nested.parent.mkdir(parents=True)
    nested.write_text("value = 1\n", encoding="utf-8")
    adjacent = worktree / "src" / "view.py"
    adjacent.write_text("value = 2\n", encoding="utf-8")
    (worktree / "elsewhere.py").write_text("value = 3\n", encoding="utf-8")
    request = _request(worktree, task_changes={"owned_files": ["src/**", "src/view.py"]})
    assert authorized_worktree_write_paths(request) == (nested.resolve(), adjacent.resolve())
    exact = _request(worktree, task_changes={"owned_files": ["src/*.py"]})
    assert authorized_worktree_write_paths(exact) == (adjacent.resolve(),)


def test_repository_beyond_qualified_glob_depth_is_rejected(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    current = worktree
    for _ in range(PERMISSION_GLOB_SCAN_MAX_DEPTH):
        current = current / "d"
        current.mkdir()
    (current / ".env").write_text("generated\n", encoding="utf-8")
    with pytest.raises(CodexPermissionError) as error:
        validate_repository_boundary(_request(worktree))
    assert error.value.code == "codex_repository_depth_exceeded"


def test_scratch_base_with_group_access_is_rejected(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    base = tmp_path / "scratch-base"
    base.mkdir(mode=0o770)
    os.chmod(base, 0o770)
    with pytest.raises(CodexPermissionError) as error:
        CodexInvocationScratch.create(
            scratch_base=base,
            invocation_id="invocation-1",
            worktree_path=worktree,
        )
    assert error.value.code == "codex_scratch_base_unsafe"
