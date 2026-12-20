"""The planner end to end (docs/PLANNER.md): plans over HTTP and the CLI, the plan role on the mock engine, and the
supervisor loop executing an approved DAG (release on DONE, block on a failed dependency, roll-up, restart)."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Iterator

import pytest

from orchidctl import cli, server, service
from orchidctl.loop import SupervisorLoop
from orchidctl.plans import validate_draft
from planner.generate import PlannerRun, mock_planner
from planner.store import PlanStore
from supervisor.demo import create_demo_fixture
from tests.orchidctl.conftest import assert_valid
from tests.orchidctl.test_server import TOKEN, Client

REPO_ROOT = Path(__file__).resolve().parents[2]
REMOTE_URL = "https://example.test/acme/plandemo"
CORRELATION = "FRI-PLAN-1"
PLAN_ID = "plan-FRI-PLAN-1"
WIRE_EXCLUDED = {"task_id", "project_id", "repo_path", "default_branch", "base_sha", "max_retries"}


def assert_plan_valid(document: dict, definition: str | None = None) -> None:
    """Both validators agree the document satisfies contracts/plan.v1.json."""

    from jsonschema import Draft202012Validator

    from orchidctl import schema

    definition = definition or document["kind"]
    contract = json.loads((REPO_ROOT / "contracts" / "plan.v1.json").read_text())
    validator = Draft202012Validator({"$schema": contract["$schema"], "$defs": contract["$defs"],
                                      "$ref": f"#/$defs/{definition}"})
    assert [error.message for error in validator.iter_errors(document)] == []
    assert schema.validate(document, definition, contract="plan") == []


def assert_plan_page_valid(page: dict) -> None:
    """A ``plan_event_page``: plan.v1 for the page and its plan events, execution-api.v1 for each task event."""

    assert_plan_valid(page, "plan_event_page")
    for event in page["events"]:
        if "task_id" in event:
            assert_valid(event, "event")
        else:
            assert_plan_valid(event, "plan_event")


def node(node_id: str, *deps: str) -> dict[str, Any]:
    return {"id": node_id, "title": f"Step {node_id}", "description": f"Write the note for step {node_id}.",
            "acceptance": [f"notes/<task>.txt exists for {node_id}"], "scope": ["notes/*"], "depends_on": list(deps),
            "size": "xs"}


def draft(*nodes: dict[str, Any]) -> dict[str, Any]:
    return {"schema": "orchid.plan/v1", "summary": "one note per step", "nodes": list(nodes)}


DIAMOND = draft(node("a"), node("b", "a"), node("c", "a"), node("d", "b", "c"))


class Rig:
    """A demo repository behind a fake https remote, plus a mock engine whose worker writes ``notes/<task>.txt``
    and fails while ``<flags>/fail-<task>`` exists."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fixture = create_demo_fixture(tmp_path / "fx", task_id="unused")
        bare = tmp_path / "remote.git"
        subprocess.run(["git", "clone", "--bare", "-q", str(self.fixture.repo), str(bare)], check=True)
        config = tmp_path / "gitconfig"
        config.write_text(f'[url "{bare}"]\n\tinsteadOf = {REMOTE_URL}\n'
                          '[user]\n\tname = Orchid Test\n\temail = orchid-test@example.invalid\n', encoding="utf-8")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        self.root = tmp_path / "orchid-home"
        monkeypatch.setenv(service.ROOT_ENV, str(self.root))
        self.flags = tmp_path / "flags"
        self.flags.mkdir()
        self.ctx = service.open_context(self.root)
        test = {"command": self.fixture.ticket["required_tests"][0]["command"], "test_id": "unit"}
        write = ("import os, pathlib, sys; task, flags = sys.argv[1], sys.argv[2];"
                 " sys.exit(1) if os.path.exists(os.path.join(flags, 'fail-' + task)) else None;"
                 " p = pathlib.Path('notes'); p.mkdir(exist_ok=True); (p / (task + '.txt')).write_text(task)")
        self.worker_plan = {
            "summary": "Wrote the step's note.",
            "commands": [
                {"command": [sys.executable, "-c", write, "${task_id}", str(self.flags)]},
                test,
                {"command": ["git", "add", "notes"]},
                {"command": ["git", "commit", "-m", "Plan step", "-m",
                             "Orchid-Task: ${task_id}\nOrchid-Execution: ${execution_id}"]},
            ],
        }

    def submission(self, *, with_draft: dict[str, Any] | None = DIAMOND, **overrides: Any) -> dict[str, Any]:
        ticket = self.fixture.ticket
        document: dict[str, Any] = {
            "schema_version": "orchid.execution-api/v1", "kind": "plan_submission", "correlation_id": CORRELATION,
            "repo": {"url": REMOTE_URL + ".git", "base_ref": "main", "base_sha": self.fixture.base_sha,
                     "default_branch": "main"},
            "objective": "Write one note per step, in dependency order.",
            "task_defaults": {
                "prohibited_files": ticket["prohibited_files"], "frozen_interfaces": ticket["frozen_interfaces"],
                "non_goals": ticket["non_goals"], "required_tests": ticket["required_tests"],
                "required_commit": {"minimum_count": 1, "message_subject": "Plan step",
                                    "trailers": {"Orchid-Task": "${task_id}", "Orchid-Execution": "${execution_id}"}},
                "required_report": ticket["required_report"],
            },
            "provider": {"constraints": {"allow_switch": False}},
            "budget": {"attempts": 1},
        }
        if with_draft is not None:
            document["draft"] = copy.deepcopy(with_draft)
        document.update(overrides)
        return document

    def options(self, ctx: Any, project_id: str) -> dict[str, Any]:
        return {"implementation_plan": self.worker_plan, "review_plan": self.fixture.review_plan,
                "provider_timeout_seconds": 30}

    def loop(self, **kw: Any) -> SupervisorLoop:
        return SupervisorLoop(self.ctx, self.options, interval=0.05, log=lambda message: None, **kw)

    def state(self, node_id: str) -> str:
        return self.ctx.store.get_task(f"{PLAN_ID}-{node_id}")["state"]

    def plan(self) -> dict[str, Any]:
        return service_plan(self.ctx)

    def run_until(self, loop: SupervisorLoop, predicate, passes: int = 30) -> None:
        for _ in range(passes):
            if predicate():
                return
            self.tick(loop)
        assert predicate(), self.plan()

    @staticmethod
    def tick(loop: SupervisorLoop) -> None:
        """One pass, then wait for a plan-role run it started (its own thread) and collect it on another pass."""

        loop.tick()
        if loop._executor is not None and loop._executor._generation is not None:
            assert loop._executor.join_generation(30)
            loop.tick()

    def main_tip(self) -> str:
        project = self.ctx.store.get_project(self.plan()["project_id"])
        return subprocess.run(["git", "-C", project["repo_path"], "rev-parse", "main"], capture_output=True,
                              text=True, check=True).stdout.strip()


def service_plan(ctx: Any) -> dict[str, Any]:
    from orchidctl import plans

    return plans.plan_document(ctx, PLAN_ID)


@pytest.fixture()
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


@pytest.fixture()
def api(rig: Rig) -> Iterator[Client]:
    httpd = server.make_server(rig.ctx, port=0, token=TOKEN)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(httpd)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def action(kind: str, revision: int, key: str = "k1", **fields: Any) -> dict[str, Any]:
    return {"schema_version": "orchid.execution-api/v1", "kind": "plan_action_request", "idempotency_key": key,
            "action": kind, "revision": revision, **fields}


# --- the API: create, show, approve, reject, revise ---------------------------------------------------------------


def test_a_hand_written_plan_is_a_draft_and_nothing_runs_before_approval(rig: Rig, api: Client) -> None:
    status, plan = api.post("/v1/plans", rig.submission())
    assert status == 201, plan
    assert_plan_valid(plan)
    assert plan["plan_id"] == PLAN_ID and plan["status"] == "DRAFT" and plan["revision"] == 1
    assert [n["id"] for n in plan["nodes"]] == ["a", "b", "c", "d"]
    assert "counts" not in plan and all("task_id" not in n for n in plan["nodes"])
    # a replay is the same plan; another document under the same correlation id is a conflict
    assert api.post("/v1/plans", rig.submission())[0] == 200
    status, error = api.post("/v1/plans", rig.submission(objective="something else"))
    assert status == 409 and error["code"] == "idempotency_conflict"
    # the loop runs, but a draft creates no task
    loop = rig.loop()
    loop.tick()
    assert rig.ctx.store.list_tasks() == [] and rig.plan()["status"] == "DRAFT"
    # events: the plan's own event is on the plan's page and on ?include=plans, never on the plain v1 feed
    status, page = api.get(f"/v1/events?since=0&plan_id={PLAN_ID}")
    assert status == 200
    assert_plan_page_valid(page)
    assert [(e["type"], e["payload"]["to"]) for e in page["events"]] == [("plan_status_changed", "DRAFT")]
    assert "task_id" not in page["events"][0] and page["events"][0]["plan_id"] == PLAN_ID
    status, feed = api.get("/v1/events?since=0")
    assert status == 200 and feed["events"] == [] and feed["kind"] == "event_page"
    assert_valid(feed, "event_page")
    status, feed = api.get("/v1/events?since=0&include=plans")
    assert status == 200 and [e["type"] for e in feed["events"]] == ["plan_status_changed"]
    assert_plan_page_valid(feed)
    assert api.get("/v1/events?since=0&include=tasks")[0] == 400
    assert api.get(f"/v1/events?since=0&include=plans&plan_id={PLAN_ID}")[0] == 400
    status, listing = api.get("/v1/plans?status=DRAFT")
    assert status == 200 and [p["plan_id"] for p in listing["plans"]] == [PLAN_ID]
    assert_plan_valid(listing)


def test_invalid_plans_are_refused_with_every_reason(rig: Rig, api: Client) -> None:
    cyclic = draft(node("a", "b"), node("b", "a"))
    status, error = api.post("/v1/plans", rig.submission(with_draft=cyclic))
    assert status == 422 and error["code"] == "invalid_plan" and "dependency cycle: a -> b -> a" in error["details"]
    status, error = api.post("/v1/plans", {**rig.submission(), "kind": "task_submission"})
    assert status == 400 and error["code"] == "invalid_plan_submission"
    bad_defaults = rig.submission()
    bad_defaults["budget"] = {"attempts": 0}
    status, error = api.post("/v1/plans", bad_defaults)
    assert status == 400 and any("budget.attempts" in item for item in error["details"]), error
    assert api.get("/v1/plans/plan-nope")[0] == 404
    assert api.get("/v1/plans/not-a-plan-id")[0] == 400
    assert rig.ctx.store.list_tasks() == []


def test_approve_creates_the_dag_and_a_stale_or_repeated_decision_is_handled(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission())
    status, refused = api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 2, key="k0"))
    assert status == 409 and refused["accepted"] is False and "not the current revision" in refused["reason"]
    assert_plan_valid(refused)
    status, result = api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 1))
    assert status == 200 and result["accepted"] and result["status"] == "APPROVED", result
    assert_plan_valid(result)
    # replay: same receipt, nothing written; same key with another body: conflict
    assert api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 1))[1] == result
    status, error = api.post(f"/v1/plans/{PLAN_ID}/actions", action("reject", 1, notes="no"))
    assert status == 409 and error["code"] == "idempotency_conflict"
    # approval created every task, held in DRAFT, with the DAG's edges
    tasks = {t["id"]: t for t in rig.ctx.store.list_tasks()}
    assert sorted(tasks) == [f"{PLAN_ID}-{n}" for n in "abcd"] and {t["state"] for t in tasks.values()} == {"DRAFT"}
    assert rig.ctx.store.get_task(f"{PLAN_ID}-d")["dependencies"] == [f"{PLAN_ID}-b", f"{PLAN_ID}-c"]
    task = api.get(f"/v1/tasks/{PLAN_ID}-d")[1]
    assert_valid(task, "task")
    assert task["plan"] == {"plan_id": PLAN_ID, "node_id": "d", "revision": 1,
                            "depends_on": [f"{PLAN_ID}-b", f"{PLAN_ID}-c"], "held": True}
    # the task's own revision is 1 (a new task); the plan revision lives in task.plan.revision only
    assert rig.ctx.store.get_task(f"{PLAN_ID}-d")["contract"]["execution_api"]["revision"] == 1
    # a revise or reject after approval is refused; a second approval with a new key is an accepted no-op
    status, refused = api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 1, key="k2", notes="smaller"))
    assert status == 409 and "cannot revise" in refused["reason"]
    status, again = api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 1, key="k3"))
    assert status == 200 and again["reason"] == "already approved"
    assert len(rig.ctx.store.list_tasks()) == 4


def test_reject_then_revise_with_a_draft_and_with_notes(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission())
    status, result = api.post(f"/v1/plans/{PLAN_ID}/actions", action("reject", 1, notes="too many steps"))
    assert status == 200 and result["status"] == "REJECTED"
    assert api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 1, key="k2"))[0] == 409
    # a hand-written revision is a new DRAFT at once; an invalid one is refused and changes nothing
    status, error = api.post(f"/v1/plans/{PLAN_ID}/actions",
                             action("revise", 1, key="k3", draft=draft(node("a", "a"))))
    assert status == 422 and error["code"] == "invalid_plan"
    status, result = api.post(f"/v1/plans/{PLAN_ID}/actions",
                              action("revise", 1, key="k4", draft=draft(node("a"), node("b", "a"))))
    assert status == 200 and result["status"] == "DRAFT" and result["revision"] == 2
    plan = api.get(f"/v1/plans/{PLAN_ID}")[1]
    assert_plan_valid(plan)
    assert [n["id"] for n in plan["nodes"]] == ["a", "b"]
    assert [(r["revision"], r["status"], r["source"]) for r in plan["revisions"]] == [
        (1, "rejected", "manual"), (2, "draft", "manual")]
    # revise with notes only: GENERATING, for the plan role; the superseded draft can no longer be approved
    status, result = api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 2, key="k5", notes="merge a and b"))
    assert status == 200 and result["status"] == "GENERATING" and result["revision"] == 3
    status, refused = api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 2, key="k6"))
    assert status == 409 and refused["accepted"] is False
    plan = api.get(f"/v1/plans/{PLAN_ID}")[1]
    assert plan["nodes"] == [] and plan["revisions"][1]["status"] == "superseded"
    assert plan["revisions"][2]["has_owner_notes"] is True


# --- the plan role (mock engine through the provider gateway) ----------------------------------------------------


def test_the_plan_role_drafts_a_plan_and_a_bad_draft_is_retried_once_with_its_errors(rig: Rig, api: Client) -> None:
    status, plan = api.post("/v1/plans", rig.submission(with_draft=None))
    assert status == 201 and plan["status"] == "GENERATING" and plan["nodes"] == []
    loop = rig.loop()
    loop.tick()  # no planner configured: the plan waits, nothing fails
    assert rig.plan()["status"] == "GENERATING"
    assert "planner_unavailable" in rig.plan()["status_reason"]
    seen_at = rig.plan()["updated_at"]
    loop.tick()
    assert rig.plan()["updated_at"] == seen_at
    cyclic = draft(node("a", "b"), node("b", "a"))
    seen: list[dict[str, Any]] = []
    planner_for = mock_planner([cyclic, DIAMOND])

    def recording(ctx: Any, project_id: str) -> Any:
        planner = planner_for(ctx, project_id)
        original = planner.run

        def run(**kw: Any) -> PlannerRun:
            seen.append(kw["request"])
            return original(**kw)

        planner.run = run  # type: ignore[method-assign]
        return planner

    loop = rig.loop(planner_for=recording)
    rig.tick(loop)
    plan = rig.plan()
    assert plan["status"] == "DRAFT" and [n["id"] for n in plan["nodes"]] == ["a", "b", "c", "d"], plan
    assert plan["revisions"][0]["generation_attempts"] == 2
    assert "validation_errors" not in seen[0] and "dependency cycle: a -> b -> a" in seen[1]["validation_errors"]
    assert seen[0]["objective"] == plan["objective"] and seen[0]["plan_schema"]["$ref"] == "#/$defs/plan_draft"
    # the planner read a throwaway clone, now gone; the mirror has no worktree of it
    project = rig.ctx.store.get_project(plan["project_id"])
    listed = subprocess.run(["git", "-C", project["repo_path"], "worktree", "list"], capture_output=True, text=True)
    assert "plans" not in listed.stdout and list((rig.root / "worktrees" / "plans").iterdir()) == []
    # notes for a revision reach the plan role as data, with the previous draft
    api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 1, notes="drop step d"))
    rig.tick(loop)
    assert seen[-1]["owner_notes"] == "drop step d" and seen[-1]["previous_plan"]["nodes"][3]["id"] == "d"
    assert rig.plan()["status"] == "DRAFT" and rig.plan()["revision"] == 2


def test_two_bad_drafts_fail_clearly_and_revise_tries_again(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))
    loop = rig.loop(planner_for=mock_planner([draft(node("a", "zzz"))]))
    rig.tick(loop)
    plan = rig.plan()
    assert plan["status"] == "FAILED" and "invalid after 2 attempt(s)" in plan["status_reason"], plan
    assert "'zzz'" in plan["status_reason"] and plan["revisions"][0]["generation_attempts"] == 2
    rig.tick(loop)  # never a third run
    assert rig.plan()["revisions"][0]["generation_attempts"] == 2
    status, result = api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 1, notes="fix the dependency"))
    assert status == 200 and result["status"] == "GENERATING"


def test_a_planner_that_changes_the_checkout_or_fails_is_not_trusted(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))

    class Writer:
        def run(self, *, checkout: Path, **kw: Any) -> PlannerRun:
            (checkout / "greeting.py").write_text("hacked\n")
            return PlannerRun(DIAMOND)

    rig.tick(rig.loop(planner_for=lambda ctx, project: Writer()))
    plan = rig.plan()
    assert plan["status"] == "FAILED" and "changed the repository: greeting.py" in plan["status_reason"]
    api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 1, notes="again"))
    rig.tick(rig.loop(planner_for=mock_planner([{"schema": "orchid.plan/v1"}])))  # schema-invalid twice
    assert rig.plan()["status"] == "FAILED"
    api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 2, key="k2", notes="again"))

    def failing(ctx: Any, project_id: str) -> Any:
        planner = mock_planner([DIAMOND])(ctx, project_id)
        planner.gateway._registry.get("mock_planner")._configured_plan = {"outcome": "FAILED"}
        return planner

    rig.tick(rig.loop(planner_for=failing))
    plan = rig.plan()
    assert plan["status"] == "FAILED" and plan["status_reason"].startswith("plan role failed"), plan


def test_an_interrupted_generation_never_runs_a_third_time(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))
    plans = PlanStore(rig.ctx.store)
    assert plans.begin_generation(PLAN_ID, 1, max_attempts=2) == 1
    assert plans.begin_generation(PLAN_ID, 1, max_attempts=2) == 2  # a crash after the second run started
    rig.tick(rig.loop(planner_for=mock_planner([DIAMOND])))
    plan = rig.plan()
    assert plan["status"] == "FAILED" and "interrupted" in plan["status_reason"]


# --- execution: the DAG on the loop -------------------------------------------------------------------------------


def _approve(rig: Rig, api: Client, document: dict[str, Any] | None = None) -> None:
    assert api.post("/v1/plans", document or rig.submission())[0] == 201
    assert api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 1))[0] == 200


def test_a_diamond_runs_in_dependency_order_and_each_task_builds_on_its_dependencies(rig: Rig, api: Client) -> None:
    _approve(rig, api)
    loop = rig.loop()
    starts: dict[str, str] = {}
    original = PlanStore.release_task

    def release(self: PlanStore, task_id: str, base_sha: str, **kw: Any) -> bool:
        released = original(self, task_id, base_sha, **kw)
        if released:
            # what every other task looks like at the moment this one starts
            starts[task_id] = ",".join(f"{t['id'][-1]}={t['state']}" for t in rig.ctx.store.list_tasks()
                                       if t["id"] != task_id)
        return released

    PlanStore.release_task = release  # type: ignore[method-assign]
    try:
        rig.run_until(loop, lambda: rig.plan()["status"] == "DONE")
    finally:
        PlanStore.release_task = original  # type: ignore[method-assign]
    assert starts[f"{PLAN_ID}-a"] == "b=DRAFT,c=DRAFT,d=DRAFT"
    assert "a=DONE" in starts[f"{PLAN_ID}-b"] and "d=DRAFT" in starts[f"{PLAN_ID}-b"]
    assert "a=DONE" in starts[f"{PLAN_ID}-c"] and "d=DRAFT" in starts[f"{PLAN_ID}-c"]
    assert "b=DONE" in starts[f"{PLAN_ID}-d"] and "c=DONE" in starts[f"{PLAN_ID}-d"]
    # d started on a tip that contains a, b and c: its own diff is only its note
    project = rig.ctx.store.get_project(rig.plan()["project_id"])
    d = rig.ctx.store.get_task(f"{PLAN_ID}-d")
    files = subprocess.run(["git", "-C", project["repo_path"], "ls-tree", "-r", "--name-only", d["base_sha"], "notes"],
                           capture_output=True, text=True, check=True).stdout.split()
    assert files == [f"notes/{PLAN_ID}-{n}.txt" for n in "abc"]
    tip_files = subprocess.run(["git", "-C", project["repo_path"], "ls-tree", "-r", "--name-only", "main", "notes"],
                               capture_output=True, text=True, check=True).stdout.split()
    assert tip_files == [f"notes/{PLAN_ID}-{n}.txt" for n in "abcd"]
    plan = rig.plan()
    assert_plan_valid(plan)
    assert plan["counts"] == {"total": 4, "done": 4, "active": 0, "waiting": 0, "blocked": 0}
    page = service.global_event_page(rig.ctx, 0, plan_id=PLAN_ID, limit=1000)
    assert_plan_page_valid(page)
    # every task went through the supervisor's own accept step (DRAFT -> READY), never straight from the planner
    accepts = [e for e in rig.ctx.store.list_events() if e["event_type"] == "task_transitioned"
               and e["from_state"] == "DRAFT" and e["to_state"] == "READY"]
    assert sorted(e["task_id"][-1] for e in accepts) == list("abcd") and all(e["actor"] != "planner" for e in accepts)
    statuses = [e["payload"]["to"] for e in page["events"] if e["type"] == "plan_status_changed"]
    assert statuses == ["DRAFT", "APPROVED", "RUNNING", "DONE"]
    assert {e["task_id"] for e in page["events"] if e["type"] == "done"} == {f"{PLAN_ID}-{n}" for n in "abcd"}


def test_a_failed_dependency_holds_its_dependents_and_the_plan_reports_it(rig: Rig, api: Client) -> None:
    (rig.flags / f"fail-{PLAN_ID}-b").write_text("")
    _approve(rig, api)
    loop = rig.loop()
    held = lambda: (PlanStore(rig.ctx.store).task_link(f"{PLAN_ID}-d") or {}).get("hold_reason")  # noqa: E731
    rig.run_until(loop, lambda: rig.plan()["status"] == "BLOCKED" and held())
    assert rig.state("a") == "DONE" and rig.state("c") == "DONE" and rig.state("b") in {"BLOCKED", "ESCALATED"}
    # d never leaves DRAFT: it is held, with the reason naming the failed dependency, and never ran
    d = rig.ctx.store.get_task(f"{PLAN_ID}-d")
    assert d["state"] == "DRAFT" and d["attempts"] == []
    assert held().startswith(f"dependency_blocked: depends on {PLAN_ID}-b (node b), which is ")
    plan = rig.plan()
    assert plan["status_reason"].startswith(f"node b ({PLAN_ID}-b) is ")
    assert plan["counts"] == {"total": 4, "done": 2, "active": 0, "waiting": 1, "blocked": 1}
    view = next(n for n in plan["nodes"] if n["id"] == "d")
    assert view["waiting_on"] == ["b"] and view["held"] is True and view["hold_reason"] == held()
    task = service.task_document(rig.ctx, f"{PLAN_ID}-d")
    assert_valid(task, "task")
    assert task["plan"]["held"] is True and task["plan"]["hold_reason"] == held()
    # the owner fixes and retries b: b, then d, run, and the plan rolls up to DONE
    (rig.flags / f"fail-{PLAN_ID}-b").unlink()
    if rig.state("b") == "BLOCKED":
        assert service.retry(rig.ctx, f"{PLAN_ID}-b")["accepted"]
    else:
        assert service.revise(rig.ctx, f"{PLAN_ID}-b", feedback="try again")["accepted"]
    rig.run_until(loop, lambda: rig.plan()["status"] == "DONE")
    statuses = [e["payload"]["to"] for e in service.global_event_page(rig.ctx, 0, plan_id=PLAN_ID, limit=1000)["events"]
                if e["type"] == "plan_status_changed"]
    assert statuses == ["DRAFT", "APPROVED", "RUNNING", "BLOCKED", "RUNNING", "DONE"]
    assert PlanStore(rig.ctx.store).task_link(f"{PLAN_ID}-d")["hold_reason"] is None


def test_a_cancelled_task_holds_its_dependents_transitively(rig: Rig, api: Client) -> None:
    chain = draft(node("a"), node("b", "a"), node("c", "b"))
    _approve(rig, api, rig.submission(with_draft=chain))
    assert service.cancel(rig.ctx, f"{PLAN_ID}-a")["accepted"]  # cancelled while still held
    loop = rig.loop()
    links = PlanStore(rig.ctx.store)
    rig.run_until(loop, lambda: (links.task_link(f"{PLAN_ID}-c") or {}).get("hold_reason"))
    assert rig.state("a") == "CANCELLED" and rig.state("b") == "DRAFT" and rig.state("c") == "DRAFT"
    assert links.task_link(f"{PLAN_ID}-b")["hold_reason"].startswith(
        f"dependency_blocked: depends on {PLAN_ID}-a (node a), which is CANCELLED")
    assert f"depends on {PLAN_ID}-b (node b), which is held: dependency_blocked" in \
        links.task_link(f"{PLAN_ID}-c")["hold_reason"]
    plan = rig.plan()
    assert plan["status"] == "BLOCKED" and plan["status_reason"].startswith(f"node a ({PLAN_ID}-a) is CANCELLED")
    assert rig.ctx.store.list_executions(f"{PLAN_ID}-b") == []
    assert {t["id"] for t in loop.pending()} == set()  # nothing to drive: the held tasks wait


def test_a_high_risk_plan_task_stops_at_the_human_gate(rig: Rig, api: Client) -> None:
    document = rig.submission(with_draft=draft(node("a"), node("b", "a")))
    document["task_defaults"]["risk"] = "high_risk"
    _approve(rig, api, document)
    loop = rig.loop()
    rig.run_until(loop, lambda: rig.state("a") == "BLOCKED")
    a = rig.ctx.store.get_task(f"{PLAN_ID}-a")
    assert a["state_reason"] == "high_risk_requires_human" and a["attempts"] == []
    for _ in range(3):
        rig.tick(loop)
    assert rig.state("a") == "BLOCKED" and rig.state("b") == "DRAFT"  # nothing ran without a human
    plan = rig.plan()
    assert plan["status"] == "BLOCKED" and "high_risk_requires_human" in plan["status_reason"]


def test_a_plan_task_whose_repository_check_fails_is_blocked_and_retry_runs_it(
        rig: Rig, api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    from contracts import ContractValidationError
    from supervisor import supervisor as supervisor_module

    real = supervisor_module.validate_task_repository
    failing = {f"{PLAN_ID}-a"}

    def check(task: Any) -> None:
        if task["task_id"] in failing:
            raise ContractValidationError("frozen interface location is not readable at base_sha: api.py")
        real(task)

    monkeypatch.setattr(supervisor_module, "validate_task_repository", check)
    _approve(rig, api, rig.submission(with_draft=draft(node("a"), node("b", "a"))))
    loop = rig.loop()
    rig.run_until(loop, lambda: rig.state("a") == "BLOCKED")
    a = rig.ctx.store.get_task(f"{PLAN_ID}-a")
    assert a["state_reason"] == "repository_check_failed: frozen interface location is not readable at base_sha: api.py"
    assert a["attempts"] == [] and rig.state("b") == "DRAFT"
    failing.clear()
    assert service.retry(rig.ctx, f"{PLAN_ID}-a")["accepted"]
    rig.run_until(loop, lambda: rig.plan()["status"] == "DONE")
    assert rig.state("a") == rig.state("b") == "DONE"


def test_dependents_never_start_without_their_dependencies_work(rig: Rig, api: Client) -> None:
    _approve(rig, api)
    loop = rig.loop()
    while rig.state("a") != "DONE":
        loop.tick()
    # as in pull-request integration: a's commit is not on the integration branch
    project = rig.ctx.store.get_project(rig.plan()["project_id"])
    subprocess.run(["git", "-C", project["repo_path"], "update-ref", "refs/heads/main", rig.fixture.base_sha],
                   check=True)
    rig.tick(loop)
    links = PlanStore(rig.ctx.store)
    assert rig.state("b") == "DRAFT" and rig.state("c") == "DRAFT"
    assert links.task_link(f"{PLAN_ID}-b")["hold_reason"].startswith(
        f"dependency_not_integrated: the integrated work of {PLAN_ID}-a is not on main")
    plan = rig.plan()
    assert plan["status"] == "BLOCKED" and f"node b ({PLAN_ID}-b) is held: dependency_not_integrated" in \
        plan["status_reason"]


def test_a_pull_request_project_refuses_a_plan_with_dependency_edges(rig: Rig, api: Client) -> None:
    from policy import PolicyStore

    import shlex
    assert api.post("/v1/plans", rig.submission(publication="pull_request"))[0] == 201
    assert rig.plan()["approval_blockers"]
    project_id = rig.plan()["project_id"]
    commands = [shlex.join(t["command"]) for t in rig.fixture.ticket["required_tests"]]
    PolicyStore(rig.ctx.store).set(project_id, {"integration_mode": "pull_request", "max_runtime_seconds": 3600,
                                               "test_commands": commands},
                                      actor="owner", reason="test")
    assert "a → b" in rig.plan()["approval_blockers"][0]
    status, refused = api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 1))
    assert status == 409 and "integrates through pull requests" in refused["reason"]
    assert rig.ctx.store.list_tasks() == []
    # the refusal is recorded: the same key and body replays it, even once the plan could be approved
    api.post(f"/v1/plans/{PLAN_ID}/actions",
             action("revise", 1, key="k2", draft=draft(node("a"), node("b"))))  # no edges
    assert api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 1)) == (409, refused)
    status, approved = api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 2, key="k3"))
    assert status == 200 and approved["status"] == "APPROVED"


def test_a_refused_action_is_recorded_and_replayed(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission())
    status, refused = api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 2, key="stale"))
    assert status == 409
    assert api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 2, key="stale")) == (409, refused)
    status, error = api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 1, key="stale"))
    assert status == 409 and error["code"] == "idempotency_conflict"


def test_a_restart_mid_dag_resumes_from_durable_state(rig: Rig, api: Client) -> None:
    _approve(rig, api)
    first = rig.loop()
    rig.run_until(first, lambda: rig.state("a") == "DONE")
    before = {n: rig.state(n) for n in "bcd"}
    assert before["d"] == "DRAFT"
    # a new process: no memory; the executor makes the same decisions from the store, never twice
    second = rig.loop()
    executor = second.plan_executor()
    executor.tick()
    events = len(rig.ctx.store.list_events())
    executor.tick()
    assert len(rig.ctx.store.list_events()) == events  # idempotent: nothing released or held twice
    second.start()
    try:
        import time

        deadline = time.monotonic() + 60
        while rig.plan()["status"] != "DONE" and time.monotonic() < deadline:
            time.sleep(0.1)
    finally:
        assert second.stop(30)
    assert rig.plan()["status"] == "DONE"
    releases = [e for e in rig.ctx.store.list_events() if e["event_type"] == "plan_task_released"]
    assert sorted(e["task_id"][-1] for e in releases) == ["a", "b", "c", "d"]


def test_a_held_task_is_not_driven_by_the_supervisor(rig: Rig, api: Client) -> None:
    _approve(rig, api)
    loop = rig.loop()
    held = {t["id"] for t in loop.pending()}
    assert held == set()  # nothing released yet: the executor runs in tick(), not in pending()
    loop.reconcile_plans()
    assert {t["id"] for t in loop.pending()} == {f"{PLAN_ID}-a"}  # released, still DRAFT: the supervisor accepts it
    assert rig.state("a") == "DRAFT"


def test_holding_is_decided_from_the_task_row(rig: Rig, api: Client) -> None:
    """A task whose contract names a plan is held even before any plan_tasks row is visible (the approval race)."""

    _approve(rig, api)
    loop = rig.loop()
    task = rig.ctx.store.list_tasks()[0]
    assert loop._held(task) is True
    assert loop._held({**task, "id": "plan-unknown-x"}) is True  # no plan_tasks row at all: still held
    assert loop._held({**task, "contract": {"execution_api": {}}}) is False


# --- generation runs on its own thread ------------------------------------------------------------------------


class SlowPlanner:
    """A plan role that waits until released (or cancelled), then reports a draft."""

    def __init__(self, plan: dict[str, Any]) -> None:
        self.plan, self.started, self.release = plan, threading.Event(), threading.Event()
        self.cancelled = False

    def run(self, *, cancellation: Any = None, **kw: Any) -> PlannerRun:
        self.started.set()
        while not self.release.wait(0.02):
            if cancellation is not None and cancellation.cancelled:
                self.cancelled = True
                return PlannerRun(None, failure="plan role cancelled")
        return PlannerRun(self.plan)


def test_generation_never_blocks_the_loop_and_a_stuck_plan_can_be_rejected(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))
    slow = SlowPlanner(DIAMOND)
    loop = rig.loop(planner_for=lambda ctx, project: slow)
    import time

    started = time.monotonic()
    loop.tick()
    assert slow.started.wait(10) and time.monotonic() - started < 5  # the pass returned while the planner runs
    loop.tick()  # and the next one too
    assert rig.plan()["status"] == "GENERATING"
    # the owner gives up on it: reject from GENERATING; the run is cancelled and its late result dropped
    status, result = api.post(f"/v1/plans/{PLAN_ID}/actions", action("reject", 1, notes="taking too long"))
    assert status == 200 and result["status"] == "REJECTED"
    loop.tick()
    assert loop.plan_executor().join_generation(10) and slow.cancelled
    loop.tick()
    plan = rig.plan()
    assert plan["status"] == "REJECTED" and plan["revisions"][0]["status"] == "rejected"


def test_a_generating_plan_can_be_revised_with_a_hand_written_draft_only(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))
    slow = SlowPlanner(DIAMOND)
    loop = rig.loop(planner_for=lambda ctx, project: slow)
    loop.tick()
    assert slow.started.wait(10)
    status, refused = api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 1, notes="smaller"))
    assert status == 409 and "hand-written draft" in refused["reason"]
    status, result = api.post(f"/v1/plans/{PLAN_ID}/actions",
                              action("revise", 1, key="k2", draft=draft(node("a"), node("b", "a"))))
    assert status == 200 and result["status"] == "DRAFT" and result["revision"] == 2
    slow.release.set()  # the late result of revision 1 must not replace the owner's draft
    assert loop.plan_executor().join_generation(10)
    loop.tick()
    plan = rig.plan()
    assert plan["status"] == "DRAFT" and plan["revision"] == 2 and [n["id"] for n in plan["nodes"]] == ["a", "b"]
    assert [r["status"] for r in plan["revisions"]] == ["superseded", "draft"]


def test_stopping_the_loop_cancels_a_running_generation(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))
    slow = SlowPlanner(DIAMOND)
    loop = rig.loop(planner_for=lambda ctx, project: slow)
    loop.start()
    try:
        assert slow.started.wait(10)
    finally:
        assert loop.stop(10)  # waits for the cancelled run as well, within the same grace
    assert loop.plan_executor().join_generation(0) and slow.cancelled
    assert rig.plan()["status"] == "GENERATING"  # durable: a restart picks it up with the attempt it has left
    rig.tick(rig.loop(planner_for=mock_planner([DIAMOND])))
    assert rig.plan()["status"] == "DRAFT"


def test_a_planner_that_moves_a_mirror_ref_is_not_trusted(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))
    project = rig.ctx.store.get_project(rig.plan()["project_id"])
    mirror = project["repo_path"]
    subprocess.run(["git", "-C", mirror, "update-ref", "refs/heads/main", rig.fixture.base_sha], check=True)

    class RefMover:
        def run(self, *, checkout: Path, repository: Path, **kw: Any) -> PlannerRun:
            assert Path(repository) == checkout  # the worker is never told where the mirror is
            empty = subprocess.run(["git", "-C", mirror, "commit-tree", "-m", "x", f"{rig.fixture.base_sha}^{{tree}}"],
                                   capture_output=True, text=True, check=True).stdout.strip()
            subprocess.run(["git", "-C", mirror, "update-ref", "refs/heads/main", empty], check=True)
            return PlannerRun(DIAMOND)

    rig.tick(rig.loop(planner_for=lambda ctx, project: RefMover()))
    plan = rig.plan()
    assert plan["status"] == "FAILED" and "mirror ref refs/heads/main changed" in plan["status_reason"], plan


# --- the CLI ----------------------------------------------------------------------------------------------------


def run_cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any]]:
    capsys.readouterr()
    code = cli.main([*argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_the_cli_mirrors_the_api(rig: Rig, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(rig.submission()))
    code, plan = run_cli(capsys, "plan", "create", str(path))
    assert code == 0 and plan["status"] == "DRAFT"
    assert_plan_valid(plan)
    code, shown = run_cli(capsys, "plan", "show", PLAN_ID)
    assert code == 0 and shown == plan
    code, refused = run_cli(capsys, "plan", "approve", PLAN_ID, "--revision", "7")
    assert code == 4 and refused["accepted"] is False
    draft_path = tmp_path / "draft.json"
    draft_path.write_text(json.dumps(draft(node("a"), node("b", "a"))))
    code, revised = run_cli(capsys, "plan", "revise", PLAN_ID, "--draft", str(draft_path))
    assert code == 0 and revised["revision"] == 2 and revised["status"] == "DRAFT"
    code, rejected = run_cli(capsys, "plan", "reject", PLAN_ID, "--reason", "not now")
    assert code == 0 and rejected["status"] == "REJECTED"
    code, revised = run_cli(capsys, "plan", "revise", PLAN_ID, "--draft", str(draft_path))
    assert code == 0 and revised["revision"] == 3
    code, approved = run_cli(capsys, "plan", "approve", PLAN_ID)
    assert code == 0 and approved["status"] == "APPROVED"
    assert_plan_valid(approved)
    code, listing = run_cli(capsys, "plan", "list")
    assert code == 0 and listing["plans"][0]["nodes"][1]["task_id"] == f"{PLAN_ID}-b"
    code, page = run_cli(capsys, "plan", "events", PLAN_ID)
    assert code == 0 and [e["payload"]["to"] for e in page["events"] if e["type"] == "plan_status_changed"] == [
        "DRAFT", "DRAFT", "REJECTED", "DRAFT", "APPROVED"]
    assert {e["task_id"] for e in page["events"] if e["type"] == "accepted"} == {f"{PLAN_ID}-a", f"{PLAN_ID}-b"}
    code, error = run_cli(capsys, "plan", "show", "plan-missing")
    assert code == 3 and error["code"] == "not_found"
    # text output
    capsys.readouterr()
    assert cli.main(["plan", "show", PLAN_ID]) == 0
    text = capsys.readouterr().out
    assert f"plan: {PLAN_ID}" in text and "node: b [xs] Step b (after: a) -> plan-FRI-PLAN-1-b DRAFT held" in text


def test_validate_draft_matches_what_the_api_accepts(rig: Rig) -> None:
    document = rig.submission()
    result = validate_draft(PLAN_ID, {k: v for k, v in document.items() if k != "draft"}, DIAMOND, 1)
    assert result.ok and result.warnings  # independent b and c share notes/*: a warning, not an error


def test_the_mirror_check_accepts_only_orchids_own_moves(rig: Rig, api: Client) -> None:
    """A planner may not roll the integration branch back, jump it to a commit nobody integrated, or add a branch;
    Orchid's own fast-forward to a commit it integrated during the run, and its per-task branches, are not counted."""

    api.post("/v1/plans", rig.submission(with_draft=None))
    project = rig.ctx.store.get_project(rig.plan()["project_id"])
    mirror, base = project["repo_path"], rig.fixture.base_sha

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", mirror, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(parent: str, message: str) -> str:
        return git("commit-tree", "-p", parent, "-m", message, f"{base}^{{tree}}")

    integrated = commit(base, "integrated earlier")
    git("update-ref", "refs/heads/main", integrated)
    rig.ctx.store.create_task("other-task", project["id"], "other", base, contract={}, max_retries=0)

    def record(sha: str, previous: str) -> None:
        rig.ctx.store.record_integration_result({
            "id": f"int-{sha[:8]}", "task_id": "other-task", "candidate_sha": sha, "previous_default_sha": previous,
            "integrated_sha": sha, "rebase_status": "not_needed", "tests_passed": True, "fast_forwarded": True,
            "default_head_verified": True,
        })

    record(integrated, base)  # integrated before the run: not a licence to move main back to it later

    class Planner:
        def __init__(self, act) -> None:
            self.act = act

        def run(self, **kw: Any) -> PlannerRun:
            self.act()
            return PlannerRun(DIAMOND)

    def attempt(act, revision: int) -> dict[str, Any]:
        if revision > 1:
            api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", revision - 1, key=f"r{revision}", notes="again"))
        rig.tick(rig.loop(planner_for=lambda ctx, project_id: Planner(act)))
        return rig.plan()

    plan = attempt(lambda: git("update-ref", "refs/heads/main", base), 1)  # a roll-back to the original base
    assert plan["status"] == "FAILED" and "mirror ref refs/heads/main changed" in plan["status_reason"], plan
    git("update-ref", "refs/heads/main", integrated)
    plan = attempt(lambda: git("update-ref", "refs/heads/injected", base), 2)  # a new branch
    assert plan["status"] == "FAILED" and "mirror ref refs/heads/injected changed" in plan["status_reason"], plan
    git("update-ref", "-d", "refs/heads/injected")
    unrecorded = commit(integrated, "nobody integrated this")
    plan = attempt(lambda: git("update-ref", "refs/heads/main", unrecorded), 3)  # a fast-forward nobody recorded
    assert plan["status"] == "FAILED" and "refs/heads/main" in plan["status_reason"], plan
    git("update-ref", "refs/heads/main", integrated)
    plan = attempt(lambda: git("update-ref", "refs/heads/task/ghost-task/exec-1", base), 4)  # no such task
    assert plan["status"] == "FAILED" and "refs/heads/task/ghost-task/exec-1" in plan["status_reason"], plan
    git("update-ref", "-d", "refs/heads/task/ghost-task/exec-1")

    def orchid_meanwhile() -> None:  # what the loop does while a plan is generated: integrate, work on task branches
        later = commit(integrated, "integrated during the run")
        git("update-ref", "refs/heads/main", later)
        record(later, integrated)
        git("update-ref", "refs/heads/task/other-task/exec-1", later)
        git("update-ref", "refs/heads/agent/impl/other-task", base)

    plan = attempt(orchid_meanwhile, 5)
    assert plan["status"] == "DRAFT", plan


def test_the_planner_tables_must_be_the_final_migration(rig: Rig) -> None:
    from planner.store import PlanSchemaError, PlanStore

    conn = rig.ctx.store._connect()
    try:
        conn.execute("ALTER TABLE plan_tasks DROP COLUMN hold_reason")
        conn.commit()
    finally:
        conn.close()
    rig.ctx.store._plan_schema_checked = False
    with pytest.raises(PlanSchemaError, match="Rebuild the database"):
        PlanStore(rig.ctx.store)


def test_the_accept_step_validates_a_bare_mirror(rig: Rig, api: Client) -> None:
    """The supervisor's accept step (``validate_task_repository``) works on a remote's bare mirror, where plan tasks
    live, and still refuses a path that is not the repository itself."""

    from contracts import ContractValidationError, validate_task_repository
    from orchidctl.loop import prepare_integration_branch, ticket_for

    _approve(rig, api)
    ticket = ticket_for(rig.ctx, rig.ctx.store.get_task(f"{PLAN_ID}-a"))
    prepare_integration_branch(ticket["repo_path"], ticket)  # as the loop does before every drive
    validate_task_repository(ticket)
    with pytest.raises(ContractValidationError, match="the repository itself"):
        validate_task_repository({**ticket, "repo_path": str(Path(ticket["repo_path"]) / "refs")})


def test_children_cannot_each_reserve_the_entire_shared_budget(rig: Rig, api: Client):
    from concurrent.futures import ThreadPoolExecutor
    from policy import BudgetGuard
    import threading
    _approve(rig, api, rig.submission(with_draft=draft(node("a"), node("b")),
                                     max_total_usd=1.0, budget={"attempts": 2, "usd": 1.0}))
    barrier = threading.Barrier(2)
    def claim(name):
        task = rig.ctx.store.get_task(f"{PLAN_ID}-{name}")
        barrier.wait(timeout=10)
        return BudgetGuard(rig.ctx.store).reserve(task, "implement", name, billing_mode="api", bound_usd=0.75)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ("a", "b")))
    assert sum(item is None for item in results) == 1
    assert [item.scope for item in results if item] == ["plan"]
