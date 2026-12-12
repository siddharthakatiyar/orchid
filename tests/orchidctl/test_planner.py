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
            loop.tick()
        assert predicate(), self.plan()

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
    # events: the plan's own event, on the global page and on the plan's page
    status, page = api.get(f"/v1/events?since=0&plan_id={PLAN_ID}")
    assert status == 200
    assert_valid(page, "event_page")
    assert [(e["type"], e["payload"]["to"]) for e in page["events"]] == [("plan_status_changed", "DRAFT")]
    assert "task_id" not in page["events"][0] and page["events"][0]["plan_id"] == PLAN_ID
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
    status, refused = api.post(f"/v1/plans/{PLAN_ID}/actions", action("approve", 2))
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
                            "depends_on": [f"{PLAN_ID}-b", f"{PLAN_ID}-c"]}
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
    loop.tick()
    plan = rig.plan()
    assert plan["status"] == "DRAFT" and [n["id"] for n in plan["nodes"]] == ["a", "b", "c", "d"], plan
    assert plan["revisions"][0]["generation_attempts"] == 2
    assert "validation_errors" not in seen[0] and "dependency cycle: a -> b -> a" in seen[1]["validation_errors"]
    assert seen[0]["objective"] == plan["objective"] and seen[0]["plan_schema"]["$ref"] == "#/$defs/plan_draft"
    # the checkout the planner read is gone, and the mirror has no leftover worktree
    project = rig.ctx.store.get_project(plan["project_id"])
    listed = subprocess.run(["git", "-C", project["repo_path"], "worktree", "list"], capture_output=True, text=True)
    assert "plans" not in listed.stdout
    # notes for a revision reach the plan role as data, with the previous draft
    api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 1, notes="drop step d"))
    loop.tick()
    assert seen[-1]["owner_notes"] == "drop step d" and seen[-1]["previous_plan"]["nodes"][3]["id"] == "d"
    assert rig.plan()["status"] == "DRAFT" and rig.plan()["revision"] == 2


def test_two_bad_drafts_fail_clearly_and_revise_tries_again(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))
    loop = rig.loop(planner_for=mock_planner([draft(node("a", "zzz"))]))
    loop.tick()
    plan = rig.plan()
    assert plan["status"] == "FAILED" and "invalid after 2 attempt(s)" in plan["status_reason"], plan
    assert "'zzz'" in plan["status_reason"] and plan["revisions"][0]["generation_attempts"] == 2
    loop.tick()  # never a third run
    assert rig.plan()["revisions"][0]["generation_attempts"] == 2
    status, result = api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 1, notes="fix the dependency"))
    assert status == 200 and result["status"] == "GENERATING"


def test_a_planner_that_changes_the_checkout_or_fails_is_not_trusted(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))

    class Writer:
        def run(self, *, checkout: Path, **kw: Any) -> PlannerRun:
            (checkout / "greeting.py").write_text("hacked\n")
            return PlannerRun(DIAMOND)

    rig.loop(planner_for=lambda ctx, project: Writer()).tick()
    plan = rig.plan()
    assert plan["status"] == "FAILED" and "changed the repository checkout: greeting.py" in plan["status_reason"]
    api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 1, notes="again"))
    rig.loop(planner_for=mock_planner([{"schema": "orchid.plan/v1"}])).tick()  # schema-invalid twice
    assert rig.plan()["status"] == "FAILED"
    api.post(f"/v1/plans/{PLAN_ID}/actions", action("revise", 2, key="k2", notes="again"))

    def failing(ctx: Any, project_id: str) -> Any:
        planner = mock_planner([DIAMOND])(ctx, project_id)
        planner.gateway._registry.get("mock_planner")._configured_plan = {"outcome": "FAILED"}
        return planner

    rig.loop(planner_for=failing).tick()
    plan = rig.plan()
    assert plan["status"] == "FAILED" and plan["status_reason"].startswith("plan role failed"), plan


def test_an_interrupted_generation_never_runs_a_third_time(rig: Rig, api: Client) -> None:
    api.post("/v1/plans", rig.submission(with_draft=None))
    plans = PlanStore(rig.ctx.store)
    assert plans.begin_generation(PLAN_ID, 1, max_attempts=2) == 1
    assert plans.begin_generation(PLAN_ID, 1, max_attempts=2) == 2  # a crash after the second run started
    rig.loop(planner_for=mock_planner([DIAMOND])).tick()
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
    assert_valid(page, "event_page")
    statuses = [e["payload"]["to"] for e in page["events"] if e["type"] == "plan_status_changed"]
    assert statuses == ["DRAFT", "APPROVED", "RUNNING", "DONE"]
    assert {e["task_id"] for e in page["events"] if e["type"] == "done"} == {f"{PLAN_ID}-{n}" for n in "abcd"}


def test_a_failed_dependency_holds_its_dependents_and_the_plan_reports_it(rig: Rig, api: Client) -> None:
    (rig.flags / f"fail-{PLAN_ID}-b").write_text("")
    _approve(rig, api)
    loop = rig.loop()
    rig.run_until(loop, lambda: rig.plan()["status"] == "BLOCKED" and rig.state("d") == "BLOCKED")
    assert rig.state("a") == "DONE" and rig.state("c") == "DONE" and rig.state("b") in {"BLOCKED", "ESCALATED"}
    d = rig.ctx.store.get_task(f"{PLAN_ID}-d")
    assert d["state_reason"].startswith(f"dependency_blocked: depends on {PLAN_ID}-b (node b), which is ")
    assert d["attempts"] == []  # never ran
    plan = rig.plan()
    assert plan["status_reason"].startswith(f"node b ({PLAN_ID}-b) is ")
    assert plan["counts"] == {"total": 4, "done": 2, "active": 0, "waiting": 1, "blocked": 1}
    assert [n["waiting_on"] for n in plan["nodes"] if n["id"] == "d"] == [["b"]]
    # the dependent's block is a contract event with its reason code
    page = service.global_event_page(rig.ctx, 0, task_id=f"{PLAN_ID}-d")
    blocked = [e for e in page["events"] if e["type"] == "blocked"]
    assert blocked and blocked[0]["payload"]["reason_code"] == "dependency_blocked"
    # retrying the held dependent is refused: it never ran; retry the dependency instead
    refused = service.retry(rig.ctx, f"{PLAN_ID}-d")
    assert refused["accepted"] is False and "retry that task instead" in refused["reason"]
    assert_valid(refused, "action_result")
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


def test_a_cancelled_task_blocks_its_dependents_transitively(rig: Rig, api: Client) -> None:
    chain = draft(node("a"), node("b", "a"), node("c", "b"))
    _approve(rig, api, rig.submission(with_draft=chain))
    assert service.cancel(rig.ctx, f"{PLAN_ID}-a")["accepted"]  # cancelled while still held
    loop = rig.loop()
    rig.run_until(loop, lambda: rig.state("c") == "BLOCKED")
    assert rig.state("a") == "CANCELLED" and rig.state("b") == "BLOCKED"
    assert "depends on plan-FRI-PLAN-1-b (node b), which is BLOCKED: dependency_blocked" in \
        rig.ctx.store.get_task(f"{PLAN_ID}-c")["state_reason"]
    plan = rig.plan()
    assert plan["status"] == "BLOCKED" and plan["status_reason"].startswith(f"node a ({PLAN_ID}-a) is CANCELLED")
    assert rig.ctx.store.list_executions(f"{PLAN_ID}-b") == []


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
    assert len(rig.ctx.store.list_events()) == events  # idempotent: nothing released or blocked twice
    second.start()
    try:
        import time

        deadline = time.monotonic() + 60
        while rig.plan()["status"] != "DONE" and time.monotonic() < deadline:
            time.sleep(0.1)
    finally:
        assert second.stop(30)
    assert rig.plan()["status"] == "DONE"
    releases = [e for e in rig.ctx.store.list_events() if e["event_type"] == "task_transitioned"
                and e["to_state"] == "READY" and e["actor"] == "planner"]
    assert sorted(e["task_id"][-1] for e in releases) == ["a", "b", "c", "d"]


def test_a_held_task_is_not_driven_by_the_supervisor(rig: Rig, api: Client) -> None:
    _approve(rig, api)
    loop = rig.loop()
    held = {t["id"] for t in loop.pending()}
    assert held == set()  # nothing released yet: the executor runs in tick(), not in pending()
    loop.reconcile_plans()
    assert {t["id"] for t in loop.pending()} == {f"{PLAN_ID}-a"}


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
    assert f"plan: {PLAN_ID}" in text and "node: b [xs] Step b (after: a) -> plan-FRI-PLAN-1-b DRAFT" in text


def test_validate_draft_matches_what_the_api_accepts(rig: Rig) -> None:
    document = rig.submission()
    result = validate_draft(PLAN_ID, {k: v for k, v in document.items() if k != "draft"}, DIAMOND, 1)
    assert result.ok and result.warnings  # independent b and c share notes/*: a warning, not an error
