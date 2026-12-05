"""PR-mode integration through the service loop, against a bare remote and fake gh."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from orchidctl import service
from tests.orchidctl.conftest import assert_valid
from tests.orchidctl.test_loop import REMOTE_URL, TASK, Rig, _loop

GITHUB_URL = "https://github.com/acme/demo"
PR_URL = f"{GITHUB_URL}/pull/42"
SECRET = "secret-should-never-reach-orchid-events"


@pytest.fixture
def pr_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    rig = Rig(tmp_path, monkeypatch)
    config = tmp_path / "gitconfig"
    config.write_text(config.read_text().replace(REMOTE_URL, GITHUB_URL))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n" + """
import json
import os
import subprocess
import sys
from pathlib import Path

assert sys.argv[1:5] == ["api", "--hostname", "github.com", "--method"]
assert sys.argv[6] == "repos/acme/demo/pulls"
assert os.environ["GH_PROMPT_DISABLED"] == "1"
root = Path(__file__).resolve().parent.parent
created = root / "created"
method = sys.argv[5]
if method == "POST":
    if (root / "fail-create").exists():
        print(os.environ["GH_TOKEN"], file=sys.stderr)
        sys.exit(17)
    assert not created.exists(), "duplicate PR creation"
    created.touch()
    if (root / "lose-create-response").exists():
        sys.exit(18)
    assert "head=orchid/DEMO-1-r1" in sys.argv and "base=main" in sys.argv
elif not created.exists():
    print("[]")
    sys.exit(0)
sha = subprocess.check_output(
    ["git", "-C", str(root / "remote.git"), "rev-parse", "refs/heads/orchid/DEMO-1-r1"],
    text=True,
).strip()
data = {
    "number": 42, "html_url": "https://github.com/acme/demo/pull/42", "draft": False, "state": "open",
    "head": {"sha": sha, "ref": "orchid/DEMO-1-r1", "repo": {"full_name": "acme/demo"}},
    "base": {"ref": "main"},
}
print(json.dumps(data if method == "POST" else [data]))
""")
    gh.chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GH_TOKEN", SECRET)
    document = rig.submission()
    document["repo"]["url"] = GITHUB_URL
    task, _ = service.submit(rig.ctx, document)
    service.policy_set(rig.ctx, task["project_id"], {
        "max_runtime_seconds": 60,
        "test_commands": [f"{sys.executable} -m unittest -v"],
        "integration_mode": "pull_request",
    })
    return rig


def _pr_events(rig: Rig) -> list[dict]:
    page = service.global_event_page(rig.ctx)
    assert_valid(page, "event_page")
    assert all(event["type"] != "done" for event in page["events"])
    return [event for event in page["events"] if event["type"] in {"pr_opened", "pr_updated"}]


def _git(path: Path | str, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


def test_open_revision_and_replay_keep_one_pr_and_leave_main_alone(pr_rig: Rig, tmp_path: Path) -> None:
    rig = pr_rig
    store = rig.ctx.store
    assert _loop(rig).tick() == 1
    assert store.get_task(TASK)["state"] == "DONE"
    assert _loop(rig).tick() == 0
    opened, = _pr_events(rig)
    head = opened["payload"]["head_sha"]
    assert opened["type"] == "pr_opened"
    assert opened["payload"] == {"url": PR_URL, "number": 42, "head_sha": head, "draft": False, "branch": f"orchid/{TASK}"}
    assert _git(tmp_path / "remote.git", "rev-parse", f"refs/heads/orchid/{TASK}") == head
    assert any(test["status"] == "succeeded" for test in store.list_test_results(TASK, stage="integration", candidate_sha=head))

    service.revise(rig.ctx, TASK, feedback="Use the same greeting with the reviewed revision.")
    assert _loop(rig).tick() == 1
    assert store.get_task(TASK)["state"] == "DONE"
    first, amended = _pr_events(rig)
    assert first == opened and amended["type"] == "pr_updated"
    assert amended["payload"]["url"] == PR_URL
    amended_head = amended["payload"]["head_sha"]
    assert amended_head != head
    bare = tmp_path / "remote.git"
    assert _git(bare, "rev-parse", f"refs/heads/orchid/{TASK}") == amended_head
    project = store.get_project(store.get_task(TASK)["project_id"])
    assert _git(bare, "rev-parse", "main") == rig.fixture.base_sha
    assert _git(project["repo_path"], "rev-parse", "main") == rig.fixture.base_sha


@pytest.mark.parametrize("fail_stage", ["push", "open"])
def test_publication_failure_is_retryable_without_rerunning_worker(pr_rig: Rig, tmp_path: Path, fail_stage: str) -> None:
    rig = pr_rig
    if fail_stage == "push":
        failure = tmp_path / "remote.git" / "hooks" / "pre-receive"
        failure.write_text('#!/bin/sh\nprintf "%s\\n" "$GH_TOKEN" >&2\nexit 1\n')
        failure.chmod(0o700)
    else:
        failure = tmp_path / "fail-create"
        failure.touch()

    assert _loop(rig).tick() == 1
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED"
    operation = "pushing the task branch" if fail_stage == "push" else "opening the pull request"
    assert task["state_reason"].startswith(f"pull_request_failed: {operation}")
    assert not _pr_events(rig)
    assert SECRET not in str(rig.ctx.store.list_events(task_id=TASK))
    failure.unlink()
    service.retry(rig.ctx, TASK, reason="Publication is available again")
    assert _loop(rig).tick() == 1
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "DONE" and len(task["attempts"]) == 1
    event, = _pr_events(rig)
    assert event["type"] == "pr_opened"


def test_retry_adopts_pr_created_before_response_was_lost(pr_rig: Rig, tmp_path: Path) -> None:
    (tmp_path / "lose-create-response").touch()
    assert _loop(pr_rig).tick() == 1
    assert (tmp_path / "created").is_file()
    assert pr_rig.ctx.store.get_task(TASK)["state"] == "BLOCKED"
    assert not _pr_events(pr_rig)

    service.retry(pr_rig.ctx, TASK)
    assert _loop(pr_rig).tick() == 1
    assert pr_rig.ctx.store.get_task(TASK)["state"] == "DONE"
    opened, = _pr_events(pr_rig)
    assert opened["type"] == "pr_opened" and opened["payload"]["url"] == PR_URL


def test_revision_does_not_overwrite_an_external_branch_update(pr_rig: Rig, tmp_path: Path) -> None:
    assert _loop(pr_rig).tick() == 1
    ref = f"refs/heads/orchid/{TASK}"
    bare = tmp_path / "remote.git"
    _git(bare, "update-ref", ref, pr_rig.fixture.base_sha)
    service.revise(pr_rig.ctx, TASK, feedback="Produce a new revision.")
    assert _loop(pr_rig).tick() == 1
    task = pr_rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED" and task["state_reason"].startswith("pull_request_failed: pushing")
    assert _git(bare, "rev-parse", ref) == pr_rig.fixture.base_sha
    opened, = _pr_events(pr_rig)
    assert opened["type"] == "pr_opened"
