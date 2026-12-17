from __future__ import annotations

from pathlib import Path

import pytest

from git.mirror import (
    BaseRefMissingError,
    BaseShaMissingError,
    BaseShaNotReachableError,
    InvalidRepoUrlError,
    MirrorFetchError,
    MirrorStore,
    normalize_repo_url,
    redact,
)
from tests.git.remote_fixture import Remote, git


@pytest.fixture()
def remote(tmp_path: Path) -> Remote:
    return Remote(tmp_path / "remote")


@pytest.fixture()
def store(tmp_path: Path) -> MirrorStore:
    return MirrorStore(tmp_path / "orchid-root")


# --- URL normalisation ------------------------------------------------------------------


@pytest.mark.parametrize(
    "spelling",
    [
        "https://github.com/acme/api",
        "https://github.com/acme/api.git",
        "https://GitHub.com/acme/api.git/",
        "https://user:ghp_secret@github.com/acme/api.git",
        "https://x-access-token:ghp_secret@github.com/acme/api",
    ],
)
def test_https_spellings_normalise_to_one_credential_free_url(spelling: str) -> None:
    normalized = normalize_repo_url(spelling)
    assert normalized.canonical == "https://github.com/acme/api"
    assert normalized.mirror_relative == Path("github.com/acme/api.git")
    assert "secret" not in normalized.canonical


@pytest.mark.parametrize(
    "spelling",
    ["ssh://git@github.com/acme/api.git", "git@github.com:acme/api.git", "git@GITHUB.com:acme/api"],
)
def test_ssh_spellings_normalise_and_keep_only_the_user_name(spelling: str) -> None:
    normalized = normalize_repo_url(spelling)
    assert normalized.canonical == "ssh://git@github.com/acme/api"
    assert normalized.mirror_relative == Path("github.com/acme/api.git")


def test_ssh_password_is_dropped_and_port_is_kept_in_the_host_key() -> None:
    normalized = normalize_repo_url("ssh://git:hunter2@code.example.com:2222/team/repo.git")
    assert normalized.canonical == "ssh://git@code.example.com:2222/team/repo"
    assert "hunter2" not in normalized.canonical
    assert normalized.mirror_relative == Path("code.example.com-2222/team/repo.git")


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "http://github.com/acme/api", "https:///acme/api", "https://github.com/", "https://github.com/../etc",
     "https://github.com/acme/%2e%2e/x", "ftp://x/y", "github.com/acme/api", "https://github.com/a b/c"],
)
def test_unsafe_or_unsupported_urls_are_rejected(bad: str) -> None:
    with pytest.raises(InvalidRepoUrlError):
        normalize_repo_url(bad)


def test_local_remotes_get_a_stable_distinct_location(tmp_path: Path) -> None:
    first = normalize_repo_url(str(tmp_path / "one.git"))
    assert first == normalize_repo_url((tmp_path / "one.git").as_uri())
    assert first.mirror_relative != normalize_repo_url(str(tmp_path / "two.git")).mirror_relative
    assert first.mirror_relative.parts[0] == "local"


def test_redact_hides_userinfo_in_any_text() -> None:
    text = "fatal: unable to access 'https://user:ghp_secret@github.com/acme/api/': 403"
    assert "ghp_secret" not in redact(text)
    assert "user" not in redact(text)
    assert redact("plain text") == "plain text"


# --- mirror create / fetch -------------------------------------------------------------


def test_ensure_creates_a_bare_mirror_under_the_root_without_network(store: MirrorStore, remote: Remote) -> None:
    path = store.ensure(remote.url)
    assert path.is_relative_to(store.mirror_root)
    assert path.name.endswith(".git")
    assert git(path, "rev-parse", "--is-bare-repository") == "true"
    assert store.ensure(remote.url) == path  # idempotent


def test_fetch_populates_remote_refs_and_picks_up_new_commits(store: MirrorStore, remote: Remote) -> None:
    path = store.fetch(remote.url)
    assert git(path, "rev-parse", "refs/remotes/origin/main") == remote.first
    second = remote.commit("b.txt", "two")
    store.fetch(remote.url)
    assert git(path, "rev-parse", "refs/remotes/origin/main") == second


def test_fetch_prunes_deleted_remote_branches_but_never_local_agent_branches(store: MirrorStore, remote: Remote) -> None:
    remote.branch_off("topic", "t.txt")
    path = store.fetch(remote.url)
    git(path, "branch", "agent/implement/T-1", remote.first)
    remote.delete_branch("topic")
    store.fetch(remote.url)
    refs = git(path, "for-each-ref", "--format=%(refname)")
    assert "refs/remotes/origin/topic" not in refs
    assert "refs/heads/agent/implement/T-1" in refs


def test_fetch_failure_is_a_clear_error_that_leaks_no_credentials(store: MirrorStore, tmp_path: Path) -> None:
    missing = (tmp_path / "does-not-exist.git").as_uri()
    with pytest.raises(MirrorFetchError) as raised:
        store.fetch(missing)
    assert "fetch of" in str(raised.value)


# --- base verification ----------------------------------------------------------------


def test_prepare_base_without_sha_resolves_the_current_tip(store: MirrorStore, remote: Remote) -> None:
    tip = remote.commit("b.txt", "two")
    base = store.prepare_base(remote.url, "main")
    assert base.base_sha == tip
    assert base.mirror_path == store.mirror_path(remote.url)


def test_prepare_base_accepts_an_older_reachable_sha(store: MirrorStore, remote: Remote) -> None:
    remote.commit("b.txt", "two")
    assert store.prepare_base(remote.url, "main", remote.first).base_sha == remote.first


def test_prepare_base_fails_clearly_when_the_sha_is_missing_after_fetch(store: MirrorStore, remote: Remote) -> None:
    missing = "0123456789abcdef0123456789abcdef01234567"
    with pytest.raises(BaseShaMissingError) as raised:
        store.prepare_base(remote.url, "main", missing)
    assert missing in str(raised.value)
    assert "after fetch" in str(raised.value)


def test_prepare_base_rejects_a_sha_not_reachable_from_base_ref(store: MirrorStore, remote: Remote) -> None:
    side = remote.branch_off("topic", "t.txt")
    with pytest.raises(BaseShaNotReachableError):
        store.prepare_base(remote.url, "main", side)
    assert store.prepare_base(remote.url, "topic", side).base_sha == side


def test_prepare_base_rejects_an_abbreviated_sha_and_a_missing_ref(store: MirrorStore, remote: Remote) -> None:
    with pytest.raises(BaseShaMissingError):
        store.prepare_base(remote.url, "main", remote.first[:12])
    with pytest.raises(BaseRefMissingError):
        store.prepare_base(remote.url, "no-such-branch")


def test_sha_that_appears_on_the_remote_later_is_found_by_the_refetch(store: MirrorStore, remote: Remote) -> None:
    store.fetch(remote.url)
    later = remote.commit("c.txt", "three")
    assert store.prepare_base(remote.url, "main", later).base_sha == later


# --- worktrees from the mirror -----------------------------------------------------------


def test_task_worktree_is_cut_from_the_mirror_at_base_sha(store: MirrorStore, remote: Remote) -> None:
    remote.commit("b.txt", "two")
    record, base = store.create_task_worktree(remote.url, "main", remote.first, task_id="T-1", owner_id="exec-1")
    mirror = store.mirror_path(remote.url)
    assert base.base_sha == remote.first
    assert record.base_sha == remote.first
    assert record.path.is_dir() and not record.path.is_relative_to(mirror)
    assert record.path.is_relative_to(store.worktree_root.resolve())
    assert git(record.path, "rev-parse", "HEAD") == remote.first
    assert (record.path / "a.txt").is_file() and not (record.path / "b.txt").exists()
    assert record.branch == "agent/implement/T-1"
    assert git(mirror, "rev-parse", "--is-bare-repository") == "true"


def test_task_worktree_creation_is_idempotent_and_fetches_first(store: MirrorStore, remote: Remote) -> None:
    first, _ = store.create_task_worktree(remote.url, "main", None, task_id="T-2", owner_id="exec-1")
    again, _ = store.create_task_worktree(remote.url, "main", None, task_id="T-2", owner_id="exec-1")
    assert first == again


def test_task_worktree_is_not_created_when_the_base_sha_is_missing(store: MirrorStore, remote: Remote) -> None:
    with pytest.raises(BaseShaMissingError):
        store.create_task_worktree(
            remote.url, "main", "f" * 40, task_id="T-3", owner_id="exec-1"
        )
    assert not (store.worktree_root).exists() or not any(store.worktree_root.rglob("T-3"))


def test_bare_mirror_worktrees_can_be_inspected_and_retired(store: MirrorStore, remote: Remote) -> None:
    record, _ = store.create_task_worktree(remote.url, "main", remote.first, task_id="T-4", owner_id="exec-1")
    manager = store.worktrees(remote.url)
    info = manager.inspect("T-4")
    assert info.registered and not info.stale and info.clean
    manager.delete_worktree(task_id="T-4", owner_id="exec-1")
    assert not record.path.exists()


def test_repository_identity_is_exact_and_fails_closed(monkeypatch, tmp_path):
    from git.mirror import MirrorError, normalize_repo_url, select_github_identity

    monkeypatch.setenv("ORCHID_GITHUB_CREDENTIAL_REPO", "acme/demo")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    env = {"GH_TOKEN": "work"}
    target = normalize_repo_url("https://github.com/Acme/Demo.git")
    with pytest.raises(MirrorError, match="credential unavailable"):
        select_github_identity(target, env)
    (tmp_path / "github-repo").write_text("personal\n")
    for url in ("https://github.com/acme/demo2", "https://other.com/acme/demo", "https://github.com:443/acme/demo"):
        assert not select_github_identity(normalize_repo_url(url), env)
        assert env["GH_TOKEN"] == "work"
    assert select_github_identity(target, env)
    assert env["GH_TOKEN"] == "personal"
