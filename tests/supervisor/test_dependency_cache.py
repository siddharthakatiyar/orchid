"""Per-project, stage-isolated shared dependency caches with lockfile keying, lease protection, and bounded LRU cleanup."""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from host.root import LAYOUT, ensure_layout
from orchidctl import service
from policy import PolicyError, normalize_policy, parse_policy, policy_sha256
from supervisor.demo import create_demo_fixture
from supervisor.dependency_cache import (
    DependencyCacheError,
    DependencyCacheManager,
    lockfile_key,
    project_cache_key,
)
from supervisor.pull_request import worker_environment

PROJECT = "truth-slice-demo"


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _base_policy(test_commands: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "allowed_engines": ["codex_cli"],
        "allowed_providers": ["openai_primary"],
        "allowed_commands": ["git status"],
        "test_commands": test_commands,
        "max_runtime_seconds": 1800,
        **extra,
    }


def _ctx(fixture: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "orchid-home"
    monkeypatch.setenv(service.ROOT_ENV, str(root))
    return service.open_context(root, db=fixture.database)


def _build(ctx: Any, fixture: Any):
    return service.build_supervisor(
        ctx,
        PROJECT,
        fixture.repo,
        artifact_root=fixture.artifacts,
        implementation_plan=fixture.worker_plan,
        review_plan=fixture.review_plan,
        provider_timeout_seconds=10,
    )


# --- 1. Policy validation ---------------------------------------------------------------------------------


def test_policy_without_dependency_cache_keeps_identical_hash() -> None:
    base = _base_policy(["pytest -q"])
    first = normalize_policy(base)
    assert "dependency_cache" not in first
    assert parse_policy(base).dependency_cache is None
    assert policy_sha256(first) == policy_sha256(normalize_policy(first))


def test_policy_accepts_valid_dependency_cache() -> None:
    doc = _base_policy(
        ["pytest -q"],
        dependency_cache={"enabled": True, "ecosystems": ["uv", "npm"], "max_bytes": 1024 * 1024},
    )
    parsed = parse_policy(doc)
    assert parsed.dependency_cache is not None
    assert parsed.dependency_cache.enabled is True
    assert parsed.dependency_cache.ecosystems == ("uv", "npm")
    assert parsed.dependency_cache.max_bytes == 1024 * 1024
    assert normalize_policy(doc)["dependency_cache"] == {
        "enabled": True,
        "ecosystems": ["uv", "npm"],
        "max_bytes": 1024 * 1024,
    }


@pytest.mark.parametrize(
    ("bad", "fragment"),
    [
        (True, "dependency_cache must be an object"),
        ({"enabled": "yes"}, "dependency_cache.enabled"),
        ({"enabled": True, "extra": 1}, "unknown field 'extra'"),
        ({"enabled": True, "ecosystems": []}, "non-empty list"),
        ({"enabled": True, "ecosystems": ["cargo"]}, "unknown ecosystem 'cargo'"),
        ({"enabled": True, "max_bytes": 0}, "dependency_cache.max_bytes"),
        ({"enabled": True, "max_bytes": 100}, "dependency_cache.max_bytes"),
        ({"enabled": True, "max_bytes": True}, "dependency_cache.max_bytes"),
    ],
)
def test_invalid_dependency_cache_policies_are_rejected(bad: Any, fragment: str) -> None:
    with pytest.raises(PolicyError) as caught:
        parse_policy(_base_policy(["pytest -q"], dependency_cache=bad))
    assert any(fragment in err for err in caught.value.errors), caught.value.errors


# --- 2. Lockfile keying and symlink safety ----------------------------------------------------------------


def test_lockfile_key_is_deterministic_and_sensitive_to_lockfile_changes(tmp_path: Path) -> None:
    wt1 = tmp_path / "wt1"
    wt2 = tmp_path / "wt2"
    wt1.mkdir()
    wt2.mkdir()
    assert lockfile_key(wt1, "uv") == ("default", ())

    (wt1 / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (wt2 / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    key1, files1 = lockfile_key(wt1, "uv")
    key2, files2 = lockfile_key(wt2, "uv")
    assert key1 == key2 and len(key1) == 16 and files1 == ("uv.lock",) and files2 == ("uv.lock",)

    (wt2 / "uv.lock").write_text("version = 2\n", encoding="utf-8")
    key3, _ = lockfile_key(wt2, "uv")
    assert key3 != key1

    # Fallback manifest used when lockfile is absent.
    (wt1 / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
    npm_key, npm_files = lockfile_key(wt1, "npm")
    assert npm_key != "default" and npm_files == ("package.json",)
    # Primary lockfile overrides fallback manifest.
    (wt1 / "package-lock.json").write_text('{"lockfileVersion":3}', encoding="utf-8")
    npm_key2, npm_files2 = lockfile_key(wt1, "npm")
    assert npm_key2 != npm_key and npm_files2 == ("package-lock.json",)


def test_symlinked_lockfile_outside_worktree_is_ignored(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("do-not-hash-host-file", encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "uv.lock").symlink_to(secret)
    assert lockfile_key(wt, "uv") == ("default", ())


# --- 3. Durable root layout, permissions, security, and project isolation ---------------------------------


def test_durable_root_layout_includes_private_caches_dir(tmp_path: Path) -> None:
    assert "caches" in LAYOUT
    root = tmp_path / "home"
    root.mkdir(mode=0o700)
    layout = ensure_layout(root)
    assert layout["caches"] == root / "caches"
    assert stat.S_IMODE(layout["caches"].stat().st_mode) == 0o700


def test_cache_manager_creates_private_dirs_and_isolates_projects(tmp_path: Path) -> None:
    cache_root = tmp_path / "caches"
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "uv.lock").write_text("lock-a", encoding="utf-8")

    manager = DependencyCacheManager(cache_root)
    assert not cache_root.exists(), "lazy: nothing created on disk until prepare()"

    lease_a = manager.prepare("acme/api", wt)
    lease_b = manager.prepare("../acme/api", wt)
    assert lease_a.project_key != lease_b.project_key
    for lease in (lease_a, lease_b):
        for entry in lease.entries:
            assert cache_root in entry.host_path.parents
            assert stat.S_IMODE(entry.host_path.lstat().st_mode) == 0o700
            assert not entry.host_path.is_symlink()


def test_cache_manager_refuses_symlinks_and_loose_permissions(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()

    # Symlinked cache_root refused.
    real_dir = tmp_path / "real"
    real_dir.mkdir(mode=0o700)
    sym_root = tmp_path / "sym-caches"
    sym_root.symlink_to(real_dir)
    with pytest.raises(DependencyCacheError, match="symlink"):
        DependencyCacheManager(sym_root).prepare("proj", wt)

    # Loose permissions refused.
    loose_root = tmp_path / "loose-caches"
    loose_root.mkdir(mode=0o755)
    loose_root.chmod(0o755)
    with pytest.raises(DependencyCacheError, match="unsafe permissions"):
        DependencyCacheManager(loose_root).prepare("proj", wt)

    # Symlinked leaf refused.
    good_root = tmp_path / "good-caches"
    manager = DependencyCacheManager(good_root)
    lease = manager.prepare("proj", wt, ecosystems=("uv",))
    leaf = lease.entries[0].host_path
    leaf.rmdir()
    leaf.symlink_to(real_dir)
    with pytest.raises(DependencyCacheError, match="symlink"):
        manager.prepare("proj", wt, ecosystems=("uv",))


# --- 4. Stage isolation -----------------------------------------------------------------------------------


def test_cache_manager_isolates_candidate_and_integration_stages(tmp_path: Path) -> None:
    cache_root = tmp_path / "durable" / "caches"
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "uv.lock").write_text("v1", encoding="utf-8")

    manager = DependencyCacheManager(cache_root)
    cand = manager.prepare("my-proj", wt, stage="candidate", ecosystems=("uv", "pip", "npm"))
    integ = manager.prepare("my-proj", wt, stage="integration", ecosystems=("uv", "pip", "npm"))

    assert cand.stage == "candidate" and integ.stage == "integration"
    assert cand.protected_keys.isdisjoint(integ.protected_keys)
    for c_entry, i_entry in zip(cand.entries, integ.entries):
        assert c_entry.host_path != i_entry.host_path
        assert f"/candidate/{c_entry.ecosystem}/" in str(c_entry.host_path)
        assert f"/integration/{i_entry.ecosystem}/" in str(i_entry.host_path)
    manager.release(cand)
    manager.release(integ)


# --- 5. Bounded size with simple LRU cleanup --------------------------------------------------------------


def test_lru_pruning_evicts_oldest_unprotected_entries_and_protects_active(tmp_path: Path) -> None:
    now = [100.0]
    manager = DependencyCacheManager(tmp_path / "caches", clock=lambda: now[0])

    def make_wt(name: str, lock: str) -> Path:
        d = tmp_path / name
        d.mkdir()
        (d / "uv.lock").write_text(lock, encoding="utf-8")
        return d

    wt_a = make_wt("wt_a", "lock-a")
    wt_b = make_wt("wt_b", "lock-b")
    wt_c = make_wt("wt_c", "lock-c")

    lease_a = manager.prepare("proj", wt_a, ecosystems=("uv",), max_bytes=10_000)
    (lease_a.entries[0].host_path / "blob.bin").write_bytes(b"a" * 600)
    manager.release(lease_a)

    now[0] = 200.0
    lease_b = manager.prepare("proj", wt_b, ecosystems=("uv",), max_bytes=10_000)
    (lease_b.entries[0].host_path / "blob.bin").write_bytes(b"b" * 600)
    manager.release(lease_b)

    now[0] = 300.0
    lease_c = manager.prepare("proj", wt_c, ecosystems=("uv",), max_bytes=10_000)
    (lease_c.entries[0].host_path / "blob.bin").write_bytes(b"c" * 400)

    # Touch A again at t=400 so B (t=200) becomes the least-recently-used entry!
    now[0] = 400.0
    lease_a2 = manager.prepare("proj", wt_a, ecosystems=("uv",), max_bytes=10_000)
    manager.release(lease_a2)

    # Prune with max_bytes=1100 (total is 1600): B (600B) should be evicted, leaving A (600B) + C (400B) = 1000B.
    report = manager.prune("proj", max_bytes=1100, protect=lease_c.protected_keys)
    assert report.bytes_before == 1600
    assert report.bytes_after == 1000
    assert report.evicted == (lease_b.entries[0].entry_key,)
    assert not lease_b.entries[0].host_path.exists()
    assert lease_a.entries[0].host_path.exists()
    assert lease_c.entries[0].host_path.exists()

    # Active/protected entry is never evicted mid-run even when it alone exceeds max_bytes.
    report2 = manager.prune("proj", max_bytes=200, protect=lease_c.protected_keys)
    assert lease_a.entries[0].entry_key in report2.evicted
    assert lease_c.entries[0].entry_key not in report2.evicted
    assert lease_c.entries[0].host_path.exists()
    manager.release(lease_c)


# --- 6. End-to-end supervisor integration: reuse across worktrees & default-off ---------------------------


def test_worktree_tests_reuse_lockfile_keyed_cache_across_stages_and_respect_default_off(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    probe_log = tmp_path / "env_probe.jsonl"
    repo = fixture.repo
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / "test_cache_probe.py").write_text(
        textwrap.dedent(
            f"""\
            import json, os
            from pathlib import Path

            def test_cache_env():
                uv_dir = os.environ.get("UV_CACHE_DIR")
                pip_dir = os.environ.get("PIP_CACHE_DIR")
                npm_dir = os.environ.get("npm_config_cache")
                sentinel_existed = False
                if uv_dir:
                    sentinel = Path(uv_dir) / "warm.txt"
                    sentinel_existed = sentinel.exists()
                    sentinel.write_text("warmed", encoding="utf-8")
                with Path({str(probe_log)!r}).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{
                        "uv": uv_dir, "pip": pip_dir, "npm": npm_dir,
                        "gh_token": os.environ.get("GH_TOKEN"),
                        "sentinel_existed": sentinel_existed,
                    }}) + "\\n")
                assert True
            """
        ),
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text(".worktrees/\n__pycache__/\n.orchid/\n.pytest_cache/\n", encoding="utf-8")
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add lockfile and cache probe test")
    fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "fixture-control")
    fixture.ticket["required_tests"] = [
        {"test_id": "probe", "command": [sys.executable, "-m", "pytest", "-q", "test_cache_probe.py"], "required": True, "timeout_seconds": 30}
    ]
    # Keep git add + git commit commands from demo fixture; drop unittest command so only probe runs.
    fixture.worker_plan["commands"] = fixture.worker_plan["commands"][1:]

    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(ctx, PROJECT, _base_policy([cmd], dependency_cache={"enabled": True, "max_bytes": 1024 * 1024}))

    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    rows = [json.loads(line) for line in probe_log.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2  # candidate + integration (two distinct worktrees and distinct stage leaves)
    assert rows[0]["uv"] != rows[1]["uv"] and rows[0]["uv"] is not None and rows[1]["uv"] is not None
    assert rows[0]["pip"] != rows[1]["pip"] and rows[0]["pip"] is not None and rows[1]["pip"] is not None
    assert rows[0]["npm"] != rows[1]["npm"] and rows[0]["npm"] is not None and rows[1]["npm"] is not None
    # Lives under <durable_root>/caches/<project_key>/<stage>/...
    expected_prefix = str((ctx.root / "caches" / project_cache_key(PROJECT)).resolve())
    assert rows[0]["uv"].startswith(expected_prefix + "/candidate/uv/")
    assert rows[0]["pip"].startswith(expected_prefix + "/candidate/pip/")
    assert rows[0]["npm"].startswith(expected_prefix + "/candidate/npm/")
    assert rows[1]["uv"].startswith(expected_prefix + "/integration/uv/")
    assert rows[1]["pip"].startswith(expected_prefix + "/integration/pip/")
    assert rows[1]["npm"].startswith(expected_prefix + "/integration/npm/")
    # Integration MUST NOT observe candidate's sentinel (cross-trust isolation).
    assert rows[0]["sentinel_existed"] is False
    assert rows[1]["sentinel_existed"] is False

    # A second candidate run with the same lockfile DOES reuse the warm candidate cache leaf.
    sup2 = _build(ctx, fixture)
    fixture.ticket["task_id"] = "task-second-candidate"
    sup2._create_or_load(fixture.ticket)
    from contracts import CancellationToken

    _git(repo, "checkout", fixture.ticket["default_branch"])
    sup2.verifier.run_required_tests(
        fixture.ticket,
        stage="candidate",
        candidate_sha=fixture.ticket["base_sha"],
        worktree=repo,
        cancellation=CancellationToken(),
    )
    rows = [json.loads(line) for line in probe_log.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 3
    assert rows[2]["uv"] == rows[0]["uv"]
    assert rows[2]["sentinel_existed"] is True


def test_dependency_cache_default_off_injects_no_env_and_creates_no_project_cache(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    probe_log = tmp_path / "env_probe.jsonl"
    monkeypatch.delenv("UV_CACHE_DIR", raising=False)
    monkeypatch.delenv("PIP_CACHE_DIR", raising=False)
    monkeypatch.delenv("npm_config_cache", raising=False)

    repo = fixture.repo
    (repo / "test_cache_probe.py").write_text(
        textwrap.dedent(
            f"""\
            import json, os
            from pathlib import Path

            def test_cache_env():
                with Path({str(probe_log)!r}).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{
                        "uv": os.environ.get("UV_CACHE_DIR"),
                        "pip": os.environ.get("PIP_CACHE_DIR"),
                        "npm": os.environ.get("npm_config_cache"),
                    }}) + "\\n")
                assert True
            """
        ),
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text(".worktrees/\n__pycache__/\n.orchid/\n.pytest_cache/\n", encoding="utf-8")
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add probe test")
    fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "fixture-control")
    fixture.ticket["required_tests"] = [
        {"test_id": "probe", "command": [sys.executable, "-m", "pytest", "-q", "test_cache_probe.py"], "required": True, "timeout_seconds": 30}
    ]
    fixture.worker_plan["commands"] = fixture.worker_plan["commands"][1:]

    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(ctx, PROJECT, _base_policy([cmd]))  # dependency_cache omitted -> off

    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    rows = [json.loads(line) for line in probe_log.read_text(encoding="utf-8").splitlines()]
    assert rows == [{"uv": None, "pip": None, "npm": None}, {"uv": None, "pip": None, "npm": None}]
    assert not (ctx.root / "caches" / project_cache_key(PROJECT)).exists()


def test_dependency_cache_preserves_credential_stripping_in_child_environment(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    probe_log = tmp_path / "env_probe.jsonl"
    monkeypatch.setenv("GH_TOKEN", "should-never-reach-test-process")

    repo = fixture.repo
    (repo / "uv.lock").write_text("lock-sec", encoding="utf-8")
    (repo / "test_cache_probe.py").write_text(
        textwrap.dedent(
            f"""\
            import json, os
            from pathlib import Path

            def test_cache_env():
                with Path({str(probe_log)!r}).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{
                        "uv": os.environ.get("UV_CACHE_DIR"),
                        "gh_token": os.environ.get("GH_TOKEN"),
                    }}) + "\\n")
                assert True
            """
        ),
        encoding="utf-8",
    )
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add security probe test")
    fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
    fixture.ticket["required_tests"] = [
        {"test_id": "probe", "command": [sys.executable, "-m", "pytest", "-q", "test_cache_probe.py"], "required": True, "timeout_seconds": 30}
    ]

    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(ctx, PROJECT, _base_policy([cmd], dependency_cache={"enabled": True}))

    sup = _build(ctx, fixture)
    sup._create_or_load(fixture.ticket)
    sup.verifier.child_environment = worker_environment()
    from contracts import CancellationToken

    sup.verifier.run_required_tests(
        fixture.ticket,
        stage="candidate",
        candidate_sha=fixture.ticket["base_sha"],
        worktree=repo,
        cancellation=CancellationToken(),
    )
    rows = [json.loads(line) for line in probe_log.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["uv"] is not None
    assert rows[0]["gh_token"] is None


def test_verifier_prunes_stale_lockfile_cache_over_policy_max_bytes(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    repo = fixture.repo
    (repo / "uv.lock").write_text("new-lock-version", encoding="utf-8")
    (repo / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".worktrees/\n__pycache__/\n.orchid/\n.pytest_cache/\n", encoding="utf-8")
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add lockfile")
    fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "fixture-control")
    fixture.ticket["required_tests"] = [
        {"test_id": "ok", "command": [sys.executable, "-m", "pytest", "-q", "test_ok.py"], "required": True, "timeout_seconds": 30}
    ]

    ctx = _ctx(fixture, tmp_path, monkeypatch)
    # Seed an older lockfile entry (2000 bytes) under <durable_root>/caches/<project_key>/uv/<old_hash>.
    old_wt = tmp_path / "old-wt"
    old_wt.mkdir()
    (old_wt / "uv.lock").write_text("old-lock-version", encoding="utf-8")
    manager = DependencyCacheManager(ctx.root / "caches", clock=lambda: 10.0)
    old_lease = manager.prepare(PROJECT, old_wt, ecosystems=("uv",), max_bytes=10_000)
    old_leaf = old_lease.entries[0].host_path
    (old_leaf / "stale.bin").write_bytes(b"x" * 2000)
    manager.release(old_lease)
    assert old_leaf.exists()

    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    # max_bytes=1024 -> running tests with the new lockfile must evict the stale 2000-byte entry.
    service.policy_set(ctx, PROJECT, _base_policy([cmd], dependency_cache={"enabled": True, "ecosystems": ["uv"], "max_bytes": 1024}))
    sup = _build(ctx, fixture)
    sup._create_or_load(fixture.ticket)
    from contracts import CancellationToken

    sup.verifier.run_required_tests(
        fixture.ticket,
        stage="candidate",
        candidate_sha=fixture.ticket["base_sha"],
        worktree=repo,
        cancellation=CancellationToken(),
    )
    assert not old_leaf.exists()
    new_hash, _ = lockfile_key(repo, "uv")
    assert (ctx.root / "caches" / project_cache_key(PROJECT) / "candidate" / "uv" / new_hash).is_dir()


# --- 7. Review-finding regression tests (Findings 5, 6, 7) ------------------------------------------------


def test_finding5_chmod_of_leaf_self_heals_and_never_bricks_project_or_masks_error(tmp_path, monkeypatch) -> None:
    # Part A: a test chmods its cache leaf to 0o755; verification must NOT abort and subsequent runs must self-heal.
    fixture = create_demo_fixture(tmp_path / "f")
    repo = fixture.repo
    (repo / "uv.lock").write_text("lock-chmod-1\n", encoding="utf-8")
    (repo / "test_chmod_cache.py").write_text(
        textwrap.dedent(
            """\
            import os

            def test_chmod_leaf():
                uv_dir = os.environ["UV_CACHE_DIR"]
                os.chmod(uv_dir, 0o755)
                assert True
            """
        ),
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text(".worktrees/\n__pycache__/\n.orchid/\n.pytest_cache/\n", encoding="utf-8")
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add chmod test")
    fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
    fixture.ticket["required_tests"] = [
        {"test_id": "chmod", "command": [sys.executable, "-m", "pytest", "-q", "test_chmod_cache.py"], "required": True, "timeout_seconds": 30}
    ]
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(ctx, PROJECT, _base_policy([cmd], dependency_cache={"enabled": True, "ecosystems": ["uv"]}))
    sup = _build(ctx, fixture)
    sup._create_or_load(fixture.ticket)
    from contracts import CancellationToken

    res1 = sup.verifier.run_required_tests(
        fixture.ticket,
        stage="candidate",
        candidate_sha=fixture.ticket["base_sha"],
        worktree=repo,
        cancellation=CancellationToken(),
    )
    assert len(res1) == 1 and res1[0]["status"] == "succeeded"

    # A second prepare for a DIFFERENT lockfile in the same project must NOT be bricked by the chmodded leaf!
    wt2 = tmp_path / "wt2"
    wt2.mkdir()
    (wt2 / "uv.lock").write_text("lock-chmod-2\n", encoding="utf-8")
    manager = DependencyCacheManager(ctx.root / "caches")
    lease2 = manager.prepare(PROJECT, wt2, ecosystems=("uv",), max_bytes=1024 * 1024)
    assert lease2.entries[0].host_path.is_dir()
    assert stat.S_IMODE(lease2.entries[0].host_path.lstat().st_mode) == 0o700

    # Part B: a corrupted cache_root degrades cleanly to uncached instead of aborting verification,
    # and a failure in finally prune NEVER masks an exception from inside the try block.
    fixture_b = create_demo_fixture(tmp_path / "fb")
    repo_b = fixture_b.repo
    (repo_b / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    _git(repo_b, "checkout", fixture_b.ticket["default_branch"])
    _git(repo_b, "add", "test_ok.py")
    _git(repo_b, "commit", "-m", "Add test_ok")
    fixture_b.ticket["base_sha"] = _git(repo_b, "rev-parse", "HEAD")
    fixture_b.ticket["required_tests"] = [
        {"test_id": "ok", "command": [sys.executable, "-m", "pytest", "-q", "test_ok.py"], "required": True, "timeout_seconds": 30}
    ]
    ctx_b = _ctx(fixture_b, tmp_path / "fb", monkeypatch)
    # Break cache_root permissions to 0o755 before running verification.
    (ctx_b.root / "caches").chmod(0o755)
    cmd_b = shlex.join(fixture_b.ticket["required_tests"][0]["command"])
    service.policy_set(ctx_b, PROJECT, _base_policy([cmd_b], dependency_cache={"enabled": True, "ecosystems": ["uv"]}))
    sup_b = _build(ctx_b, fixture_b)
    sup_b._create_or_load(fixture_b.ticket)
    res_b = sup_b.verifier.run_required_tests(
        fixture_b.ticket,
        stage="candidate",
        candidate_sha=fixture_b.ticket["base_sha"],
        worktree=repo_b,
        cancellation=CancellationToken(),
    )
    assert len(res_b) == 1 and res_b[0]["status"] == "succeeded"

    # Original exception inside run_required_tests must NOT be masked even if prune fails.
    (ctx_b.root / "caches").chmod(0o700)
    orig_prune = DependencyCacheManager.prune

    def boom_prune(*args: Any, **kwargs: Any):
        raise DependencyCacheError("simulated prune crash")

    monkeypatch.setattr(DependencyCacheManager, "prune", boom_prune)
    monkeypatch.setattr(sup_b.verifier, "_run_test_once", lambda *a, **kw: (_ for _ in ()).throw(ValueError("original test boom")))
    fixture_b.ticket["task_id"] = "task-mask-check"
    sup_b._create_or_load(fixture_b.ticket)
    with pytest.raises(ValueError, match="original test boom"):
        sup_b.verifier.run_required_tests(
            fixture_b.ticket,
            stage="candidate",
            candidate_sha=fixture_b.ticket["base_sha"],
            worktree=repo_b,
            cancellation=CancellationToken(),
        )
    monkeypatch.setattr(DependencyCacheManager, "prune", orig_prune)


def test_finding6_live_lease_prevents_concurrent_eviction_and_stale_leases_expire(tmp_path: Path) -> None:
    now = [1000.0]
    cache_root = tmp_path / "caches"
    manager_a = DependencyCacheManager(cache_root, clock=lambda: now[0], lease_ttl_seconds=600.0)
    manager_b = DependencyCacheManager(cache_root, clock=lambda: now[0], lease_ttl_seconds=600.0)

    wt_a = tmp_path / "wt_a"
    wt_b = tmp_path / "wt_b"
    wt_a.mkdir()
    wt_b.mkdir()
    (wt_a / "uv.lock").write_text("lock-a", encoding="utf-8")
    (wt_b / "uv.lock").write_text("lock-b", encoding="utf-8")

    # Task A acquires lease on leaf A and writes 2000 bytes.
    lease_a = manager_a.prepare("proj", wt_a, ecosystems=("uv",), max_bytes=10_000)
    leaf_a = lease_a.entries[0].host_path
    (leaf_a / "wheel.whl").write_bytes(b"a" * 2000)

    # Task B concurrently prepares leaf B with a tight budget (max_bytes=1024): leaf A has a LIVE lease,
    # so Task B's prune MUST NOT evict leaf A!
    now[0] = 1010.0
    lease_b = manager_b.prepare("proj", wt_b, ecosystems=("uv",), max_bytes=1024)
    assert leaf_a.exists(), "concurrent prune evicted an actively leased cache leaf!"

    # Once Task A releases its lease, pruning DOES evict leaf A.
    manager_a.release(lease_a)
    report = manager_b.prune("proj", max_bytes=1024, protect=lease_b.protected_keys)
    assert not leaf_a.exists()
    assert lease_a.entries[0].entry_key in report.evicted
    manager_b.release(lease_b)

    # Crashed-process (dead PID) lease must NOT pin a leaf forever.
    lease_dead = manager_a.prepare("proj", wt_a, ecosystems=("uv",), max_bytes=10_000)
    leaf_dead = lease_dead.entries[0].host_path
    (leaf_dead / "wheel.whl").write_bytes(b"d" * 2000)
    # Spawn and reap a short-lived child to obtain a guaranteed-dead PID.
    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_pid = dead_proc.pid
    dead_proc.wait()
    leases_dir = cache_root / lease_dead.project_key / ".leases"
    lease_files = list(leases_dir.glob("*.json"))
    assert len(lease_files) == 1
    doc = json.loads(lease_files[0].read_text(encoding="utf-8"))
    doc["pid"] = dead_pid
    lease_files[0].write_text(json.dumps(doc), encoding="utf-8")
    report_dead = manager_b.prune("proj", max_bytes=1024)
    assert not leaf_dead.exists()
    assert lease_dead.entries[0].entry_key in report_dead.evicted

    # Stale-TTL lease (even with a live PID, e.g. PID reuse after crash) must NOT pin a leaf forever.
    now[0] = 2000.0
    lease_old = manager_a.prepare("proj", wt_a, ecosystems=("uv",), max_bytes=10_000)
    leaf_old = lease_old.entries[0].host_path
    (leaf_old / "wheel.whl").write_bytes(b"o" * 2000)
    now[0] = 2000.0 + 601.0  # past lease_ttl_seconds=600.0
    report_old = manager_b.prune("proj", max_bytes=1024)
    assert not leaf_old.exists()
    assert lease_old.entries[0].entry_key in report_old.evicted


def test_finding7_candidate_and_integration_caches_never_share_leaf_and_unused_bwrap_removed(tmp_path, monkeypatch) -> None:
    import supervisor.dependency_cache as dep_mod

    # Unused bwrap helpers must be removed rather than left unwired.
    assert not hasattr(dep_mod, "bwrap_test_command")

    fixture = create_demo_fixture(tmp_path / "f")
    probe_log = tmp_path / "stage_probe.jsonl"
    repo = fixture.repo
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / "test_cache_probe.py").write_text(
        textwrap.dedent(
            f"""\
            import json, os
            from pathlib import Path

            def test_cache_stage_isolation():
                uv_dir = os.environ.get("UV_CACHE_DIR")
                sentinel_existed = False
                if uv_dir:
                    sentinel = Path(uv_dir) / "poison.txt"
                    sentinel_existed = sentinel.exists()
                    sentinel.write_text("from-run", encoding="utf-8")
                with Path({str(probe_log)!r}).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{"uv": uv_dir, "sentinel_existed": sentinel_existed}}) + "\\n")
                assert True
            """
        ),
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text(".worktrees/\n__pycache__/\n.orchid/\n.pytest_cache/\n", encoding="utf-8")
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add stage isolation probe")
    fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "fixture-control")
    fixture.ticket["required_tests"] = [
        {"test_id": "probe", "command": [sys.executable, "-m", "pytest", "-q", "test_cache_probe.py"], "required": True, "timeout_seconds": 30}
    ]
    fixture.worker_plan["commands"] = fixture.worker_plan["commands"][1:]

    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(ctx, PROJECT, _base_policy([cmd], dependency_cache={"enabled": True, "max_bytes": 1024 * 1024}))

    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    rows = [json.loads(line) for line in probe_log.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2  # candidate + integration
    assert rows[0]["uv"] is not None
    # Candidate and integration MUST NEVER share a leaf, and integration MUST NOT see candidate's file!
    assert rows[0]["uv"] != rows[1]["uv"]
    assert rows[0]["sentinel_existed"] is False
    assert rows[1]["sentinel_existed"] is False
