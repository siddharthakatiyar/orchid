"""One remote, several base branches: each task integrates into (and opens its pull request against) the branch its own
submission names, while the project (mirror, policy, budgets) stays one per remote."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from contracts import stored_task_branch, submission_branch
from orchidctl import plans, service
from orchidctl.loop import SupervisorLoop, ticket_for
from orchidctl.service import EXIT_REFUSED, CliError
from tests.orchidctl.test_planner import PLAN_ID, REMOTE_URL, Rig, action, draft, node

GITHUB_URL = "https://github.com/acme/demo"
MAIN_TASK, ORG_TASK = "MAIN-1-r1", "ORG-1-r1"


class BranchRig(Rig):
    """The planner rig's remote with a second branch, ``org``, one commit ahead of ``main`` (a file only ``org`` has),
    and a worker that writes one new note per execution (``notes/<task>.<execution>.txt``), so a revision adds a file
    instead of conflicting with its own earlier work."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.bare = tmp_path / "remote.git"
        repo = self.fixture.repo
        self.git(repo, "switch", "-q", "-c", "org", "main")
        (repo / "ORG.md").write_text("only on org\n", encoding="utf-8")
        self.git(repo, "add", "ORG.md")
        self.git(repo, "commit", "-q", "-m", "org only")
        self.org_sha = self.git(repo, "rev-parse", "HEAD")
        self.git(repo, "push", "-q", str(self.bare), "org")
        self.git(repo, "switch", "-q", "fixture-control")
        self.url = REMOTE_URL + ".git"
        write = ("import pathlib, sys; task, execution = sys.argv[1], sys.argv[2]; p = pathlib.Path('notes');"
                 " p.mkdir(exist_ok=True); (p / (task + '.' + execution + '.txt')).write_text(execution)")
        self.task_worker = {
            "summary": "Wrote the note.",
            "commands": [
                {"command": [sys.executable, "-c", write, "${task_id}", "${execution_id}"]},
                {"command": self.fixture.ticket["required_tests"][0]["command"], "test_id": "unit"},
                {"command": ["git", "add", "notes"]},
                {"command": ["git", "commit", "-m", "Plan step", "-m",
                             "Orchid-Task: ${task_id}\nOrchid-Execution: ${execution_id}"]},
            ],
        }

    @staticmethod
    def git(path: Path | str, *args: str) -> str:
        return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True,
                              check=True).stdout.strip()

    def options(self, ctx: Any, project_id: str) -> dict[str, Any]:
        return {**super().options(ctx, project_id), "implementation_plan": self.task_worker}

    def task_submission(self, correlation: str, branch: str, *, default_branch: str | None = "same",
                        base_sha: str | None = None) -> dict[str, Any]:
        ticket = self.fixture.ticket
        repo: dict[str, Any] = {"url": self.url, "base_ref": branch,
                                "base_sha": base_sha or (self.org_sha if branch == "org" else self.fixture.base_sha)}
        if default_branch is not None:
            repo["default_branch"] = branch if default_branch == "same" else default_branch
        return {
            "schema_version": "orchid.execution-api/v1", "kind": "task_submission", "correlation_id": correlation,
            "revision": 1, "repo": repo,
            "task": {
                "contract_version": "1", "risk": "ordinary", "objective": f"Write the note of {correlation}.",
                "requirements": ["A note exists."], "owned_files": ["notes/*"],
                "prohibited_files": ticket["prohibited_files"], "frozen_interfaces": ticket["frozen_interfaces"],
                "non_goals": ticket["non_goals"], "acceptance_criteria": ["The note exists."],
                "required_tests": ticket["required_tests"],
                "required_commit": {"minimum_count": 1, "message_subject": "Plan step",
                                    "trailers": {"Orchid-Task": f"{correlation}-r1",
                                                 "Orchid-Execution": "${execution_id}"}},
                "required_report": ticket["required_report"],
            },
            "provider": {"constraints": {"allow_switch": False}}, "budget": {"attempts": 1},
        }

    def submit(self, correlation: str, branch: str, **kw: Any) -> dict[str, Any]:
        task, created = service.submit(self.ctx, self.task_submission(correlation, branch, **kw))
        assert created
        return task

    def mirror(self) -> str:
        project_id = self.ctx.store.list_tasks()[0]["project_id"]
        return self.ctx.store.get_project(project_id)["repo_path"]

    def tip(self, branch: str) -> str:
        return self.git(self.mirror(), "rev-parse", f"refs/heads/{branch}")

    def notes(self, rev: str) -> list[str]:
        return self.git(self.mirror(), "ls-tree", "-r", "--name-only", rev, "notes").split()

    def contains(self, ancestor: str, rev: str) -> bool:
        done = subprocess.run(["git", "-C", self.mirror(), "merge-base", "--is-ancestor", ancestor, rev], check=False)
        return done.returncode == 0

    def integrated(self, task_id: str) -> str:
        return self.ctx.store.get_integration_result(task_id)["integrated_sha"]

    def task_loop(self) -> SupervisorLoop:
        return SupervisorLoop(self.ctx, self.options, interval=0.05, log=lambda message: None)


@pytest.fixture()
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BranchRig:
    return BranchRig(tmp_path, monkeypatch)


def _note(task_id: str, rig: BranchRig, rev: str) -> list[str]:
    return [name for name in rig.notes(rev) if name.startswith(f"notes/{task_id}.")]


# --- the branch rule ------------------------------------------------------------------------------------------------


def test_the_branch_is_the_submissions_default_branch_else_its_base_ref() -> None:
    assert submission_branch({"url": "u", "base_ref": "org"}) == "org"
    assert submission_branch({"url": "u", "base_ref": "feature", "default_branch": "org"}) == "org"
    assert stored_task_branch({"execution_api": {"repo": {"url": "u", "base_ref": "org"}}}) == "org"
    assert stored_task_branch({"default_branch": "release"}) == "release"  # a full ticket stored as it is
    assert stored_task_branch({}) is None
    assert stored_task_branch({"execution_api": {"repo": {"url": "u"}}}) is None  # malformed: no branch, no exception


# --- local fast-forward ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("first", ["main", "org"])
def test_two_branches_of_one_remote_share_a_project_and_each_task_integrates_into_its_own(
        rig: BranchRig, first: str) -> None:
    order = [("MAIN-1", "main"), ("ORG-1", "org")]
    for correlation, branch in order if first == "main" else order[::-1]:
        rig.submit(correlation, branch)
    main, org = rig.ctx.store.get_task(MAIN_TASK), rig.ctx.store.get_task(ORG_TASK)
    assert main["project_id"] == org["project_id"]  # one project per remote: mirror, policy and budgets are shared
    assert rig.ctx.store.get_project(main["project_id"])["default_branch"] == first  # registered by the first submit
    assert ticket_for(rig.ctx, main)["default_branch"] == "main"
    assert ticket_for(rig.ctx, org)["default_branch"] == "org"

    assert rig.task_loop().tick() == 2
    assert [rig.ctx.store.get_task(t)["state"] for t in (MAIN_TASK, ORG_TASK)] == ["DONE", "DONE"]
    assert rig.tip("main") == rig.integrated(MAIN_TASK)
    assert rig.tip("org") == rig.integrated(ORG_TASK)
    # org's work went onto org (on top of org's own commit), main's onto main, and neither leaked into the other
    assert rig.contains(rig.org_sha, rig.tip("org")) and not rig.contains(rig.org_sha, rig.tip("main"))
    assert _note(ORG_TASK, rig, "org") and not _note(ORG_TASK, rig, "main")
    assert _note(MAIN_TASK, rig, "main") and not _note(MAIN_TASK, rig, "org")
    assert rig.ctx.store.get_artifact(f"ticket-{ORG_TASK}") is not None


def test_a_single_branch_project_behaves_as_before(rig: BranchRig) -> None:
    rig.submit("MAIN-1", "main", default_branch=None)  # no default_branch: base_ref is the branch, as before
    rig.submit("MAIN-2", "main")
    project = rig.ctx.store.get_project(rig.ctx.store.get_task(MAIN_TASK)["project_id"])
    assert project["default_branch"] == "main"
    assert {ticket_for(rig.ctx, t)["default_branch"] for t in rig.ctx.store.list_tasks()} == {"main"}
    assert rig.task_loop().tick() == 2
    assert rig.tip("main") == rig.integrated("MAIN-2-r1")
    assert rig.contains(rig.integrated(MAIN_TASK), rig.tip("main"))
    assert subprocess.run(["git", "-C", rig.mirror(), "rev-parse", "--verify", "--quiet", "refs/heads/org"],
                          check=False).returncode != 0  # no other branch appears


def test_a_bare_mirror_whose_head_names_the_tasks_branch_integrates_by_update_ref(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The suite sets GIT_CONFIG_NOSYSTEM; a host whose git creates repositories on ``main`` gives the mirror HEAD=main,
    # and local fast-forward used to take the checked-out-branch path there (``git status`` exits 128 in a bare repo).
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "init.defaultBranch")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "main")
    rig = BranchRig(tmp_path, monkeypatch)
    rig.submit("MAIN-1", "main", default_branch=None)
    assert rig.git(rig.mirror(), "rev-parse", "--is-bare-repository") == "true"
    assert rig.git(rig.mirror(), "symbolic-ref", "HEAD") == "refs/heads/main"
    assert rig.task_loop().tick() == 1
    assert rig.ctx.store.get_task(MAIN_TASK)["state"] == "DONE"
    assert rig.tip("main") == rig.integrated(MAIN_TASK)


def test_a_revision_of_a_task_keeps_its_branch(rig: BranchRig) -> None:
    rig.submit("MAIN-1", "main")
    rig.submit("ORG-1", "org")
    loop = rig.task_loop()
    assert loop.tick() == 2
    main_tip, first = rig.tip("main"), rig.integrated(ORG_TASK)

    assert service.revise(rig.ctx, ORG_TASK, feedback="Add another note.")["accepted"]
    assert ticket_for(rig.ctx, rig.ctx.store.get_task(ORG_TASK))["default_branch"] == "org"
    assert loop.tick() == 1
    task = rig.ctx.store.get_task(ORG_TASK)
    assert task["state"] == "DONE" and len(task["attempts"]) == 2
    second = rig.integrated(ORG_TASK)
    assert second != first and rig.tip("org") == second and rig.contains(first, second)
    assert len(_note(ORG_TASK, rig, "org")) == 2
    assert rig.tip("main") == main_tip and not _note(ORG_TASK, rig, "main")


def test_the_supervisor_accepts_a_branch_other_than_the_projects_but_not_one_other_than_the_tasks(
        rig: BranchRig) -> None:
    rig.submit("MAIN-1", "main")
    rig.submit("ORG-1", "org")
    ticket = ticket_for(rig.ctx, rig.ctx.store.get_task(ORG_TASK))
    project = rig.ctx.store.get_project(ticket["project_id"])
    supervisor = service.build_supervisor(rig.ctx, ticket["project_id"], project["repo_path"],
                                          **rig.options(rig.ctx, ""))
    with pytest.raises(ValueError, match="differs"):  # the ticket must carry the task's own branch
        supervisor.run({**ticket, "default_branch": "main"})
    elsewhere = service.build_supervisor(rig.ctx, ticket["project_id"], rig.fixture.repo, **rig.options(rig.ctx, ""))
    with pytest.raises(ValueError, match="repository authority"):  # the project's repository is still its authority
        elsewhere.run({**ticket, "repo_path": str(rig.fixture.repo)})


# --- idempotency ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("change", [
    {"branch": "main"},                                   # another base_ref (and default_branch)
    {"branch": "org", "default_branch": None},            # the same branch, another document: still not a replay
])
def test_resubmitting_a_key_with_another_branch_is_a_conflict_not_a_replay(rig: BranchRig, change: dict) -> None:
    rig.submit("ORG-1", "org")
    replay, created = service.submit(rig.ctx, rig.task_submission("ORG-1", "org"))
    assert not created and replay["task_id"] == ORG_TASK
    kw = {key: value for key, value in change.items() if key != "branch"}
    other = rig.task_submission("ORG-1", change["branch"], **kw)
    with pytest.raises(CliError) as refused:
        service.submit(rig.ctx, other)
    assert refused.value.code == "idempotency_conflict" and refused.value.exit_code == EXIT_REFUSED
    assert ticket_for(rig.ctx, rig.ctx.store.get_task(ORG_TASK))["default_branch"] == "org"
    assert len(rig.ctx.store.list_tasks()) == 1


def test_resubmitting_a_plan_with_another_branch_is_a_conflict(rig: BranchRig) -> None:
    document = rig.submission()
    document["repo"] = {"url": rig.url, "base_ref": "org", "base_sha": rig.org_sha, "default_branch": "org"}
    assert plans.create(rig.ctx, document)[1] is True
    assert plans.create(rig.ctx, document)[1] is False
    document["repo"] = {"url": rig.url, "base_ref": "main", "base_sha": rig.fixture.base_sha, "default_branch": "main"}
    with pytest.raises(CliError) as refused:
        plans.create(rig.ctx, document)
    assert refused.value.code == "idempotency_conflict"


def test_a_default_branch_other_than_the_base_ref_is_refused(rig: BranchRig) -> None:
    with pytest.raises(CliError) as refused:
        service.submit(rig.ctx, rig.task_submission("ORG-1", "org", default_branch="main"))
    assert refused.value.code == "invalid_submission"
    assert any("default_branch" in error for error in refused.value.details)
    document = rig.submission()
    document["repo"] = {"url": rig.url, "base_ref": "org", "base_sha": rig.org_sha, "default_branch": "main"}
    with pytest.raises(CliError) as refused:
        plans.create(rig.ctx, document)
    assert refused.value.code == "invalid_plan_submission"
    assert rig.ctx.store.list_tasks() == []


# --- plans ----------------------------------------------------------------------------------------------------------


def test_a_plans_tasks_inherit_the_plans_branch(rig: BranchRig) -> None:
    rig.submit("MAIN-1", "main")  # the project is registered on main
    assert rig.task_loop().tick() == 1
    main_tip = rig.tip("main")
    document = rig.submission(with_draft=draft(node("a"), node("b", "a")))
    document["repo"] = {"url": rig.url, "base_ref": "org", "base_sha": rig.org_sha, "default_branch": "org"}
    plan, created = plans.create(rig.ctx, document)
    assert created and plan["project_id"] == rig.ctx.store.get_task(MAIN_TASK)["project_id"]
    assert plans.apply_action(rig.ctx, PLAN_ID, action("approve", 1))["accepted"]
    a, b = (rig.ctx.store.get_task(f"{PLAN_ID}-{n}") for n in "ab")
    assert {ticket_for(rig.ctx, a)["default_branch"], ticket_for(rig.ctx, b)["default_branch"]} == {"org"}

    loop = rig.loop()
    rig.run_until(loop, lambda: rig.plan()["status"] == "DONE")
    b = rig.ctx.store.get_task(f"{PLAN_ID}-b")
    # b was released on org's tip, which held a's integrated work (not on main's)
    assert b["base_sha"] == rig.integrated(f"{PLAN_ID}-a") and rig.contains(rig.org_sha, b["base_sha"])
    assert rig.tip("org") == rig.integrated(f"{PLAN_ID}-b")
    assert _note(f"{PLAN_ID}-a", rig, "org") and _note(f"{PLAN_ID}-b", rig, "org")
    assert rig.tip("main") == main_tip and not _note(f"{PLAN_ID}-a", rig, "main")


def test_the_plan_mirror_check_counts_each_tasks_own_branch(rig: BranchRig) -> None:
    rig.submit("MAIN-1", "main")
    rig.submit("ORG-1", "org")
    project = rig.ctx.store.get_project(rig.ctx.store.get_task(MAIN_TASK)["project_id"])
    moved = rig.loop().plan_executor()._orchid_moved
    since = "2000-01-01T00:00:00.000000Z"
    # prepare_integration_branch creating a task's branch at its base: org's for the org task, main's for the main one
    assert moved(project, "refs/heads/org", None, rig.org_sha, since)
    assert moved(project, "refs/heads/main", None, rig.fixture.base_sha, since)
    assert not moved(project, "refs/heads/main", None, rig.org_sha, since)  # org's base is not main's
    assert not moved(project, "refs/heads/other", None, rig.org_sha, since)  # no task targets it
    assert not moved(project, "refs/heads/org", rig.org_sha, None, since)  # deleted
    # an integration into org during the run is Orchid's own on org only
    assert rig.task_loop().tick() == 2
    org_tip = rig.integrated(ORG_TASK)
    assert moved(project, "refs/heads/org", rig.org_sha, org_tip, since)
    assert not moved(project, "refs/heads/main", rig.fixture.base_sha, org_tip, since)
    assert not moved(project, "refs/heads/org", rig.org_sha, org_tip, "2999-01-01T00:00:00.000000Z")  # before the run
    assert not moved(project, "refs/heads/org", org_tip, rig.org_sha, since)  # a roll-back
    # both tasks are DONE now: a finished task's base licenses no move any more
    assert not moved(project, "refs/heads/org", None, rig.org_sha, since)
    assert not moved(project, "refs/heads/main", None, rig.fixture.base_sha, since)


# --- pull requests --------------------------------------------------------------------------------------------------

FAKE_GH = """
import json
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
assert args[:4] == ["api", "--hostname", "github.com", "--method"]
method, resource = args[4], args[5]
fields = dict(value.split("=", 1) for value in args[7::2])
root = Path(__file__).resolve().parent.parent
store = root / "prs.json"
prs = json.loads(store.read_text()) if store.exists() else []
with (root / "gh-calls.jsonl").open("a") as log:
    log.write(json.dumps({"method": method, "resource": resource, "fields": fields}) + "\\n")


def row(pr):
    sha = subprocess.check_output(["git", "-C", str(root / "remote.git"), "rev-parse", "refs/heads/" + pr["head"]],
                                  text=True).strip()
    return {"number": pr["number"], "html_url": "https://github.com/acme/demo/pull/%d" % pr["number"],
            "draft": False, "state": "open", "head": {"sha": sha, "ref": pr["head"], "repo": {"full_name": "acme/demo"}},
            "base": {"ref": pr["base"]}}


if method == "POST":
    pr = {"number": len(prs) + 1, "head": fields["head"], "base": fields["base"]}
    prs.append(pr)
    store.write_text(json.dumps(prs))
    print(json.dumps(row(pr)))
elif resource.endswith("/pulls"):
    head = fields["head"].split(":", 1)[1]
    print(json.dumps([row(pr) for pr in prs if pr["head"] == head and pr["base"] == fields["base"]]))
else:
    print(json.dumps({**row(prs[int(resource.rsplit("/", 1)[1]) - 1]), "merged": False}))
"""


def test_pull_requests_target_each_tasks_own_branch_and_a_revision_keeps_it(
        rig: BranchRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "gitconfig"
    config.write_text(config.read_text().replace(REMOTE_URL, GITHUB_URL))
    rig.url = GITHUB_URL
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}")
    gh.chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GH_TOKEN", "test-token")
    task, _ = service.submit(rig.ctx, dict(rig.task_submission("ORG-1", "org"), publication="pull_request"))
    service.submit(rig.ctx, dict(rig.task_submission("MAIN-1", "main"), publication="pull_request"))
    service.policy_set(rig.ctx, task["project_id"], {
        "max_runtime_seconds": 60, "test_commands": [f"{sys.executable} -m unittest -v"],
        "integration_mode": "pull_request",
    })
    loop = rig.task_loop()
    assert loop.tick() == 2
    assert [rig.ctx.store.get_task(t)["state"] for t in (ORG_TASK, MAIN_TASK)] == ["DONE", "DONE"]
    opened = {pr["head"]: pr["base"] for pr in json.loads((tmp_path / "prs.json").read_text())}
    assert opened == {f"orchid/{ORG_TASK}": "org", f"orchid/{MAIN_TASK}": "main"}
    # nothing integrates locally in pull-request mode: each branch is still at its task's base
    assert rig.tip("org") == rig.org_sha and rig.tip("main") == rig.fixture.base_sha

    assert service.revise(rig.ctx, ORG_TASK, feedback="Add another note.")["accepted"]
    assert loop.tick() == 1
    assert rig.ctx.store.get_task(ORG_TASK)["state"] == "DONE"
    assert len(json.loads((tmp_path / "prs.json").read_text())) == 2  # the same PR was updated, none opened
    calls = [json.loads(line) for line in (tmp_path / "gh-calls.jsonl").read_text().splitlines()]
    org_calls = [c for c in calls if c["fields"].get("head", "").endswith(f"orchid/{ORG_TASK}")]
    assert org_calls and {c["fields"]["base"] for c in org_calls} == {"org"}
    events = [e for e in service.global_event_page(rig.ctx)["events"] if e["task_id"] == ORG_TASK]
    assert [e["type"] for e in events if e["type"].startswith("pr_")] == ["pr_opened", "pr_updated"]
    # the published branch is built on org (it carries org's own commit)
    rig.git(rig.bare, "merge-base", "--is-ancestor", rig.org_sha, f"refs/heads/orchid/{ORG_TASK}")
