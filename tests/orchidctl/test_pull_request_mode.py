"""PR-mode integration through the service loop, against a bare remote and fake gh."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from orchidctl import service
from supervisor.supervisor import TruthSliceSupervisor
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
assert sys.argv[6] in {"repos/acme/demo/pulls", "repos/acme/demo/pulls/42"}
assert os.environ["GH_PROMPT_DISABLED"] == "1"
if (Path(__file__).resolve().parent.parent / "github-repo").exists():
    assert os.environ["GH_TOKEN"] == "sandbox-only"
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
seen = root / "seen-sha"
lag = root / "lag-head-once"
previous = seen.read_text() if seen.exists() else sha
seen.write_text(sha)
if method == "GET" and lag.exists() and sha != previous:
    sha = previous
    lag.unlink()

closed = root / "closed"
data = {
    "number": 42, "html_url": "https://github.com/acme/demo/pull/42", "draft": False,
    "state": "closed" if closed.exists() else "open",
    "head": {"sha": sha, "ref": "orchid/DEMO-1-r1", "repo": {"full_name": "acme/demo"}},
    "base": {"ref": "main"},
}
if sys.argv[6].endswith("/42"):
    data["merged"] = closed.read_text() == "merged"
    print(json.dumps(data))
else:
    print(json.dumps(data if method == "POST" else [data]))
""")
    gh.chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GH_TOKEN", SECRET)
    document = rig.submission()
    document["publication"] = "pull_request"
    document["budget"]["wall_clock_seconds"] = 3600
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
    completion = [e for e in page["events"] if e["type"] in {"pr_opened", "pr_updated", "done"}]
    assert len(completion) % 2 == 0
    for pr, done in zip(completion[::2], completion[1::2]):
        assert pr["type"] in {"pr_opened", "pr_updated"} and done["type"] == "done"
        assert done["sequence"] == pr["sequence"] + 1
        assert "integrated_sha" not in done["payload"]
    return completion[::2]


def _git(path: Path | str, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


def test_open_revision_and_replay_keep_one_pr_despite_a_delayed_head_update(pr_rig: Rig, tmp_path: Path) -> None:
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

    lag_marker = tmp_path / "lag-head-once"
    lag_marker.touch()
    service.revise(rig.ctx, TASK, feedback="Use the same greeting with the reviewed revision.")
    assert _loop(rig).tick() == 1
    assert not lag_marker.exists()
    assert store.get_task(TASK)["state"] == "DONE"
    first, amended = _pr_events(rig)
    assert first == opened and amended["type"] == "pr_updated"
    assert amended["payload"]["url"] == PR_URL
    amended_head = amended["payload"]["head_sha"]
    assert amended_head != head
    doc = service.task_document(rig.ctx, TASK, history=True)
    assert_valid(doc, "task")
    assert doc["candidate"]["sha"] == amended_head and doc["last_verified"] == doc["candidate"]
    assert [a["candidate_sha"] for a in doc["attempts"]["items"]] == [head, amended_head]
    assert doc["attempts"]["used"] == 1 and doc["allowance"]["feedback_revision"] == 1
    gates = doc["gates"]
    assert {g["candidate_sha"] for g in gates} == {amended_head}
    assert {g["stage"] for g in gates if g["gate"] == "test:unit"} == {"candidate", "integration"}
    assert next(g for g in gates if g["gate"] == "review")["verdict"] == "APPROVED"
    assert [g["passed"] for g in gates if g["gate"] == "test:unit"] == [2, 2]
    assert doc["history"][0]["candidate"]["sha"] == head and doc["history"][1]["gates"] == gates
    bare = tmp_path / "remote.git"
    assert _git(bare, "rev-parse", f"refs/heads/orchid/{TASK}") == amended_head
    project = store.get_project(store.get_task(TASK)["project_id"])
    assert _git(bare, "rev-parse", "main") == rig.fixture.base_sha
    assert _git(project["repo_path"], "rev-parse", "main") == rig.fixture.base_sha


def test_revision_allowance_and_a_writer_without_output(pr_rig: Rig) -> None:
    from orchidctl.evidence import projection

    rig = pr_rig
    assert _loop(rig).tick() == 1
    for n in (1, 2):
        service.revise(rig.ctx, TASK, feedback=f"Please update greeting {n}")
        assert _loop(rig).tick() == 1
    doc = service.task_document(rig.ctx, TASK, history=True)
    assert_valid(doc, "task")
    assert doc["allowance"]["feedback_revision"] == 2
    assert doc["allowance"]["lifetime_attempts"] == 3
    assert doc["allowance"]["revision_attempts"] == doc["attempts"]["used"] == 1
    assert len(doc["history"]) == 3
    snapshot = rig.ctx.store.get_task(TASK, with_evidence=True)
    writer = next(e for e in snapshot["evidence"]["executions"]
                  if e["task_attempt_id"] == snapshot["attempts"][-1]["id"] and e["role"] in ("implement", "revise"))
    writer["output_sha"] = None
    for state, label in (("RUNNING", "building"), ("BLOCKED", "unknown")):
        snapshot["state"] = state
        view = projection(snapshot, history=True)
        assert view["candidate_status"] == label and view["candidate"] is None and view["gates"] == []
        assert view["last_verified"] == doc["history"][1]["candidate"]
        assert view["history"][-1]["candidate"] is None and view["history"][-1]["gates"] == []
        assert view["history"][0] == doc["history"][0]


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


@pytest.mark.parametrize("status", ["closed", "merged"])
def test_revision_reports_a_closed_or_merged_pr(pr_rig: Rig, tmp_path: Path, status: str) -> None:
    assert _loop(pr_rig).tick() == 1
    (tmp_path / "closed").write_text(status)
    service.revise(pr_rig.ctx, TASK, feedback="Produce a new revision.")
    assert _loop(pr_rig).tick() == 1
    task = pr_rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED"
    assert task["state_reason"] == f"pull_request_failed: pull request #42 is {status}"
    opened, = _pr_events(pr_rig)
    assert _git(tmp_path / "remote.git", "rev-parse", f"refs/heads/orchid/{TASK}") == opened["payload"]["head_sha"]


def test_unreviewed_commit_is_never_pushed(
    pr_rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = TruthSliceSupervisor._latest_execution

    def changed_candidate(self, task_id, *, roles):
        candidate = original(self, task_id, roles=roles)
        if self.store.get_task(task_id)["state"] == "INTEGRATION":
            return {**candidate, "output_sha": pr_rig.fixture.base_sha}
        return candidate

    monkeypatch.setattr(TruthSliceSupervisor, "_latest_execution", changed_candidate)
    assert _loop(pr_rig).tick() == 1
    task = pr_rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED" and task["state_reason"] == "pull_request_candidate_not_reviewed"
    assert not _pr_events(pr_rig)
    assert not (tmp_path / "created").exists()
    assert _git(tmp_path / "remote.git", "branch", "--list", f"orchid/{TASK}") == ""


def test_pr_mode_never_implies_consent(pr_rig):
    document = pr_rig.submission("SAFE-2")
    document["repo"]["url"] = GITHUB_URL
    service.submit(pr_rig.ctx, document)
    loop = _loop(pr_rig)
    loop.tick()
    task = pr_rig.ctx.store.get_task("SAFE-2-r1")
    assert task["state"] == "BLOCKED" and "publication_not_authorized" in task["state_reason"]
    assert not task["attempts"]
    assert not pr_rig.ctx.store.get_pull_request("SAFE-2-r1")


def test_private_candidate_is_reviewed_but_not_published(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    document = rig.submission()
    document["publication"] = "none"
    task, _ = service.submit(rig.ctx, document)
    service.policy_set(rig.ctx, task["project_id"], {
        "max_runtime_seconds": 60, "test_commands": [f"{sys.executable} -m unittest -v"], "integration_mode": "pull_request",
    })
    _loop(rig).tick()
    durable = rig.ctx.store.get_task(TASK)
    assert durable["state"] == "BLOCKED" and durable["state_reason"] == "review_complete_without_publication"
    assert rig.ctx.store.list_reviews(TASK)[-1]["verdict"] == "APPROVED"
    assert not rig.ctx.store.get_pull_request(TASK)
    assert _git(tmp_path / "remote.git", "branch", "--list", "orchid/*") == ""


@pytest.mark.parametrize("command", [["gofmt", "-l", "."], ["node", "--check", "index.js"]])
def test_syntax_only_pr_stops_before_worker(pr_rig, command):
    document = pr_rig.submission("SAFE-3")
    document.update(publication="pull_request")
    document["repo"]["url"] = GITHUB_URL
    document["task"]["required_tests"] = [dict(test_id="syntax", command=command, required=True, timeout_seconds=30)]
    service.submit(pr_rig.ctx, document)
    _loop(pr_rig).tick()
    task = pr_rig.ctx.store.get_task("SAFE-3-r1")
    assert task["state"] == "BLOCKED" and "verification_unavailable" in task["state_reason"]
    assert not task["attempts"]

def test_repo_credential_for_private_publication(pr_rig, monkeypatch, tmp_path):
    from supervisor.pull_request import worker_environment

    monkeypatch.setenv("ORCHID_GITHUB_CREDENTIAL_REPO", "acme/demo")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    (tmp_path / "github-repo").write_text("sandbox-only\n")
    assert not {"CREDENTIALS_DIRECTORY", "GH_TOKEN", "ORCHID_GITHUB_CREDENTIAL_REPO"} & worker_environment().keys()
    assert _loop(pr_rig).tick() == 1
    assert pr_rig.ctx.store.get_task(TASK)["state"] == "DONE"


@pytest.mark.parametrize("cause", ["deadline", "cancel"])
def test_stop_during_required_tests_prevents_publication(pr_rig, monkeypatch, tmp_path, cause):
    import sqlite3
    from contextlib import closing
    from supervisor.verification import DeterministicVerifier

    store = pr_rig.ctx.store
    run = DeterministicVerifier.run_required_tests
    passed = []

    def after_tests(self, task, **kwargs):
        result = run(self, task, **kwargs)
        if kwargs["stage"] == "integration":
            passed.append(result)
            if cause == "deadline":
                with closing(sqlite3.connect(store.database_path)) as conn, conn:
                    conn.execute("UPDATE task_attempts SET started_at='2000-01-01T00:00:00Z' WHERE task_id=?", (TASK,))
            else:
                receipt = service.cancel(pr_rig.ctx, TASK, idempotency_key="stop-during-tests")
                assert receipt["status"] == "pending"
        return result

    monkeypatch.setattr(DeterministicVerifier, "run_required_tests", after_tests)
    assert _loop(pr_rig).tick() == 1
    assert len(passed) == 1 and passed[0]
    assert not _git(tmp_path / "remote.git", "branch", "--list", f"orchid/{TASK}")
    assert not _pr_events(pr_rig)
    view = service.task_document(pr_rig.ctx, TASK)
    if cause == "deadline":
        assert view["state"] == "BLOCKED" and "wall clock" in view["budget_status"]["stop_reason"]
    else:
        assert view["state"] == "CANCELLED"
        assert service.cancel(pr_rig.ctx, TASK, idempotency_key="stop-during-tests")["status"] == "applied"


@pytest.mark.parametrize("pending", [False, True])
def test_real_publication_receipt_is_preserved_if_stop_arrives_after_post(pr_rig, monkeypatch, pending):
    from supervisor import supervisor as driver
    publish = driver.publish

    def stop_just_after_post(*args, **kwargs):
        pr = publish(*args, **kwargs)
        assert pr["url"] == PR_URL
        service.cancel(pr_rig.ctx, TASK, idempotency_key="after-post")
        if not pending:
            pr_rig.ctx.store.reconcile_cancellations(TASK)
        return pr

    monkeypatch.setattr(driver, "publish", stop_just_after_post)
    _loop(pr_rig).tick()
    store = pr_rig.ctx.store
    assert store.get_task(TASK)["state"] == "CANCELLED"
    assert store.get_pull_request(TASK)["url"] == PR_URL
    _loop(pr_rig).tick()
    events = service.global_event_page(pr_rig.ctx)["events"]
    assert len([e for e in events if e["type"] == "pr_opened"]) == 1
    assert not any(e["type"] == "done" for e in events)
