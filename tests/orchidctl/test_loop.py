"""``orchidctl serve --loop``: the API writes intake, the loop reconciles it (docs/SUPERVISOR_LOOP.md).

End to end with the deterministic mock engine: submit over HTTP, the loop drives the task to DONE, events stream."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import pytest

from orchidctl import cli, loop as loop_module, server, service
from state import TaskState
from orchidctl.loop import SupervisorLoop, ticket_for
from supervisor.demo import create_demo_fixture
from tests.orchidctl.conftest import assert_valid
from tests.orchidctl.test_server import TOKEN, Client

CORRELATION, TASK = "DEMO-1", "DEMO-1-r1"
REMOTE_URL = "https://example.test/acme/demo"
WIRE_EXCLUDED = {"task_id", "project_id", "repo_path", "default_branch", "base_sha", "max_retries"}


class Rig:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fixture = create_demo_fixture(tmp_path / "fx", task_id=TASK)
        bare = tmp_path / "remote.git"
        subprocess.run(["git", "clone", "--bare", "-q", str(self.fixture.repo), str(bare)], check=True)
        config = tmp_path / "gitconfig"
        config.write_text(f'[url "{bare}"]\n\tinsteadOf = {REMOTE_URL}\n'
                          '[user]\n\tname = Orchid Test\n\temail = orchid-test@example.invalid\n', encoding="utf-8")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        self.root = tmp_path / "orchid-home"
        monkeypatch.setenv(service.ROOT_ENV, str(self.root))
        self.ctx = service.open_context(self.root)

    def submission(self, correlation_id: str = CORRELATION) -> dict[str, Any]:
        task = {k: v for k, v in self.fixture.ticket.items() if k not in WIRE_EXCLUDED}
        return {
            "schema_version": "orchid.execution-api/v1", "kind": "task_submission", "correlation_id": correlation_id,
            "revision": 1,
            "repo": {"url": REMOTE_URL + ".git", "base_ref": "main", "base_sha": self.fixture.base_sha,
                     "default_branch": "main"},
            "task": task, "provider": {"constraints": {"allow_switch": False}}, "budget": {"attempts": 2},
        }

    def options(self, ctx: Any, project_id: str) -> dict[str, Any]:
        return {"implementation_plan": self.fixture.worker_plan, "review_plan": self.fixture.review_plan,
                "provider_timeout_seconds": 20}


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


def _wait(predicate, timeout: float = 40.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError("timed out")


def _loop(rig: Rig, **kw: Any) -> SupervisorLoop:
    return SupervisorLoop(rig.ctx, rig.options, interval=0.05, log=lambda message: None, **kw)


def test_the_loop_drives_an_http_submitted_task_to_done_and_events_stream(rig: Rig, api: Client) -> None:
    status, created = api.post("/v1/tasks", rig.submission())
    assert status == 201 and created["state"] == "DRAFT"
    time.sleep(0.3)
    assert api.get(f"/v1/tasks/{TASK}")[1]["state"] == "DRAFT"  # the API alone drives nothing

    loop = _loop(rig)
    loop.start()
    try:
        task = _wait(lambda: (t := api.get(f"/v1/tasks/{TASK}")[1])["state"] == "DONE" and t)
    finally:
        assert loop.stop(30)
    assert_valid(task, "task")
    status, page = api.get("/v1/events?since=0")
    assert status == 200
    assert_valid(page, "event_page")
    types = [e["type"] for e in page["events"]]
    assert "done" in types and "state_changed" in types
    assert all(e["task_id"] == TASK for e in page["events"])
    # the product repository the supervisor worked in is the mirror; the integration target moved
    project = rig.ctx.store.get_project(task["project_id"])
    head = subprocess.run(["git", "-C", project["repo_path"], "rev-parse", "main"], capture_output=True, text=True).stdout.strip()
    assert head != rig.fixture.base_sha


def _transitions(rig: Rig) -> list[tuple[str, str, str]]:
    return [(e["from_state"], e["to_state"], e["actor"]) for e in rig.ctx.store.list_events(task_id=TASK)
            if e["event_type"] == "task_transitioned"]


def test_an_ordinary_api_task_is_accepted_by_the_supervisor_and_runs_to_done(rig: Rig, api: Client) -> None:
    api.post("/v1/tasks", rig.submission())
    assert _transitions(rig) == []
    assert _loop(rig).tick() == 1 and rig.ctx.store.get_task(TASK)["state"] == "DONE"
    assert _transitions(rig)[0] == ("DRAFT", "READY", "supervisor")
    assert rig.ctx.store.get_artifact(f"ticket-{TASK}")["kind"] == "task_contract"


def test_disabled_review_keeps_one_verified_candidate_and_resumes_it(rig: Rig, api: Client) -> None:
    api.post("/v1/tasks", rig.submission())
    loop = _loop(rig, review_enabled=lambda: False)
    assert loop.tick() == 1
    store = rig.ctx.store
    task = store.get_task(TASK)
    assert task["state"] == "REVIEW"
    before = service.task_document(rig.ctx, TASK)
    assert before["candidate"] and before["last_verified"] == before["candidate"]
    assert not store.list_reviews(TASK) and store.get_integration_result(TASK) is None
    assert not any(e["role"] == "review" for e in store.list_executions(TASK))
    assert not any(a["kind"] == "DISPATCH_REVIEWER" for a in store.list_actions(TASK))
    assert any(e["details"].get("reason") == "automatic_review_disabled" for e in store.list_events(task_id=TASK))
    assert not loop.pending() and loop.tick() == 0
    assert service.capacity_document(rig.ctx, loop=loop)["dispatch"]["queued"] == 0
    # Re-open the loop to exercise durable resumption, with no second implementation.
    assert _loop(rig, review_enabled=lambda: False).tick() == 0
    assert _loop(rig, review_enabled=lambda: True).tick() == 1
    assert store.get_task(TASK)["state"] == "DONE"
    assert len(store.get_task(TASK)["attempts"]) == 1
    assert [r["candidate_sha"] for r in store.list_reviews(TASK)] == [before["candidate"]["sha"]]


def test_a_held_review_can_still_be_cancelled(rig: Rig, api: Client) -> None:
    api.post("/v1/tasks", rig.submission())
    loop = _loop(rig, review_enabled=lambda: False)
    assert loop.tick() == 1 and rig.ctx.store.get_task(TASK)["state"] == "REVIEW"
    assert service.cancel(rig.ctx, TASK)["accepted"]
    assert loop.tick() == 1 and rig.ctx.store.get_task(TASK)["state"] == "CANCELLED"
    assert not rig.ctx.store.list_reviews(TASK)


def test_a_high_risk_api_task_stops_at_the_human_gate(rig: Rig, api: Client) -> None:
    document = rig.submission()
    document["task"]["risk"] = "high_risk"
    status, created = api.post("/v1/tasks", document)
    assert status == 201 and created["state"] == "DRAFT"
    loop = _loop(rig)
    assert loop.tick() == 1
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED" and task["state_reason"] == "high_risk_requires_human" and task["attempts"] == []
    assert _transitions(rig) == [("DRAFT", "BLOCKED", "supervisor")]
    assert rig.ctx.store.get_artifact(f"ticket-{TASK}")["payload"] == {"risk": "high_risk"}
    assert loop.pending() == [] and loop.tick() == 0  # a human decides; the loop never runs it on its own
    status, page = api.get("/v1/events?since=0")
    assert status == 200
    assert_valid(page, "event_page")
    blocked = [e["payload"] for e in page["events"] if e["type"] == "blocked"]
    assert blocked == [{"reason": "high_risk_requires_human", "reason_code": "high_risk_requires_human"}]

    revise = {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "v-1",
              "action": "revise", "feedback": "status?"}
    status, refused = api.post(f"/v1/tasks/{TASK}/actions", revise)
    assert status == 409 and refused["accepted"] is False and refused["state"] == "BLOCKED"
    assert refused["reason"] == ("the task is blocked with high_risk_requires_human: "
                                 "approve it with retry before revising")
    assert_valid(refused, "action_result")
    assert rig.ctx.store.list_revisions(TASK) == []

    count = len(rig.ctx.store.list_events(task_id=TASK))
    status, replay = api.post("/v1/tasks", document)  # an identical resubmit is a replay: it changes nothing
    assert status == 200 and replay["state"] == "BLOCKED"
    assert len(rig.ctx.store.list_events(task_id=TASK)) == count

    status, result = api.post(f"/v1/tasks/{TASK}/actions", {
        "schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "r-1",
        "action": "retry"})
    assert status == 200 and result["status"] == "pending"
    loop.tick()
    assert rig.ctx.store.get_task(TASK)["state"] == "DONE"  # the owner's retry is the human decision


def _action(action: str, key: str, **extra: Any) -> dict[str, Any]:
    return {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": key,
            "action": action, **extra}


def test_a_revision_queued_before_the_high_risk_gate_is_not_applied(rig: Rig, api: Client) -> None:
    document = rig.submission()
    document["task"]["risk"] = "high_risk"
    api.post("/v1/tasks", document)
    loop = _loop(rig)
    loop.tick()
    rig.ctx.store._write(lambda conn: conn.execute(  # a pending row written before revise was refused here
        "INSERT INTO task_revisions(task_id, idempotency_key, feedback, feedback_sha256, requested_from_state,"
        " requested_by, requested_at) VALUES (?, 'old', 'status?', 'x', 'BLOCKED', 'operator', '2026-01-01T00:00:00Z')",
        (TASK,)))
    assert loop.pending() == []
    assert rig.ctx.store.begin_revision(TASK) is None
    assert [r["status"] for r in rig.ctx.store.list_revisions(TASK)] == ["refused"]
    loop.tick()
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED" and task["state_reason"] == "high_risk_requires_human" and task["attempts"] == []


def test_a_revision_queued_before_a_task_reaches_the_high_risk_gate_is_refused_not_run_later(
        rig: Rig, api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    from contracts import ContractValidationError
    from supervisor import supervisor as supervisor_module

    real = supervisor_module.validate_task_repository
    failures = [1]

    def flaky(task: Any) -> None:
        if failures[0]:
            failures[0] -= 1
            raise ContractValidationError("task base_sha is not reachable from the default branch")
        real(task)

    monkeypatch.setattr(supervisor_module, "validate_task_repository", flaky)
    document = rig.submission()
    document["task"]["risk"] = "high_risk"
    api.post("/v1/tasks", document)
    loop = _loop(rig)
    loop.tick()
    assert rig.ctx.store.get_task(TASK)["state_reason"].startswith("repository_check_failed: ")

    status, retried = api.post(f"/v1/tasks/{TASK}/actions", _action("retry", "r-1"))
    assert status == 200 and retried["status"] == "pending"
    status, queued = api.post(f"/v1/tasks/{TASK}/actions", _action("revise", "v-1", feedback="fixed the branch"))
    assert status == 200 and queued["accepted"] is True

    loop.tick()
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED" and task["state_reason"] == "high_risk_requires_human" and task["attempts"] == []
    refusal = "the task is blocked with high_risk_requires_human: approve it with retry before revising"
    [revision] = rig.ctx.store.list_revisions(TASK)
    assert revision["status"] == "refused" and revision["refused_reason"] == refusal
    assert revision["attempt_number"] is None and revision["refused_at"]
    [event] = [e for e in rig.ctx.store.list_events(task_id=TASK) if e["event_type"] == "revision_refused"]
    assert (event["from_state"], event["to_state"]) == ("BLOCKED", "BLOCKED")
    assert event["details"] == {"revision_id": revision["id"], "reason": refusal}
    assert loop.pending() == [] and loop.tick() == 0

    status, page = api.get(f"/v1/events?task_id={TASK}")
    assert_valid(page, "event_page")
    assert {"from": "BLOCKED", "to": "BLOCKED", "reason": f"revision refused: {refusal}"} in [
        e["payload"] for e in page["events"] if e["type"] == "state_changed"]

    status, replay = api.post(f"/v1/tasks/{TASK}/actions", _action("revise", "v-1", feedback="fixed the branch"))
    assert replay["accepted"] is False and replay["reason"] == refusal
    assert_valid(replay, "action_result")

    status, approved = api.post(f"/v1/tasks/{TASK}/actions", _action("retry", "r-2"))
    assert status == 200 and approved["status"] == "pending"
    loop.tick()
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "DONE" and len(task["attempts"]) == 1
    assert loop.pending() == [] and loop.tick() == 0
    assert len(rig.ctx.store.get_task(TASK)["attempts"]) == 1


def test_an_owner_retry_of_the_high_risk_gate_refuses_a_revision_left_pending_by_an_older_version(
        rig: Rig, api: Client) -> None:
    document = rig.submission()
    document["task"]["risk"] = "high_risk"
    api.post("/v1/tasks", document)
    loop = _loop(rig)
    loop.tick()
    rig.ctx.store._write(lambda conn: conn.execute(
        "INSERT INTO task_revisions(task_id, idempotency_key, feedback, feedback_sha256, requested_from_state,"
        " requested_by, requested_at) VALUES (?, 'old', 'status?', 'x', 'BLOCKED', 'operator', '2026-01-01T00:00:00Z')",
        (TASK,)))
    api.post(f"/v1/tasks/{TASK}/actions", _action("retry", "r-1"))
    loop.tick()
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "DONE" and len(task["attempts"]) == 1
    assert [r["status"] for r in rig.ctx.store.list_revisions(TASK)] == ["refused"]
    assert loop.pending() == [] and loop.tick() == 0


def test_a_failing_repository_check_blocks_an_api_task_and_retry_or_revise_reruns_it(
        rig: Rig, api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    from contracts import ContractValidationError
    from supervisor import supervisor as supervisor_module

    real = supervisor_module.validate_task_repository
    failures = [2]

    def flaky(task: Any) -> None:
        if failures[0]:
            failures[0] -= 1
            raise ContractValidationError("task base_sha is not reachable from the default branch")
        real(task)

    monkeypatch.setattr(supervisor_module, "validate_task_repository", flaky)
    api.post("/v1/tasks", rig.submission())
    loop = _loop(rig)
    assert loop.tick() == 1
    task = rig.ctx.store.get_task(TASK)
    reason = "repository_check_failed: task base_sha is not reachable from the default branch"
    assert task["state"] == "BLOCKED" and task["state_reason"] == reason and task["attempts"] == []
    assert rig.ctx.store.get_artifact(f"ticket-{TASK}") is None
    assert loop.pending() == []
    status, page = api.get(f"/v1/events?task_id={TASK}")
    assert_valid(page, "event_page")
    assert [e["payload"] for e in page["events"] if e["type"] == "blocked"] == [
        {"reason": reason, "reason_code": "repository_check_failed"}]

    status, queued = api.post(f"/v1/tasks/{TASK}/actions", _action("revise", "v-1", feedback="fixed the branch"))
    assert status == 200 and queued["accepted"] is True
    loop.tick()  # the revision makes it READY; the checks run again (still failing) before any dispatch
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == "BLOCKED" and task["state_reason"] == reason and task["attempts"] == []

    status, retried = api.post(f"/v1/tasks/{TASK}/actions", _action("retry", "r-1"))
    assert status == 200 and retried["status"] == "pending"
    loop.tick()
    assert rig.ctx.store.get_task(TASK)["state"] == "DONE"
    assert rig.ctx.store.get_artifact(f"ticket-{TASK}") is not None


@pytest.mark.parametrize("risk, final", [("high_risk", "BLOCKED"), ("ordinary", "DONE")])
def test_a_task_left_ready_by_the_old_intake_goes_through_the_accept_checks(
        rig: Rig, api: Client, risk: str, final: str) -> None:
    document = rig.submission()
    document["task"]["risk"] = risk
    api.post("/v1/tasks", document)
    rig.ctx.store.transition_task(  # what intake did before: DRAFT -> READY with no ticket and no checks
        TASK, TaskState.READY, actor="orchidctl",
        evidence=[{"kind": "commit", "id": "base", "sha256": None, "git_sha": rig.fixture.base_sha, "path": None}])
    _loop(rig).tick()
    task = rig.ctx.store.get_task(TASK)
    assert task["state"] == final
    assert rig.ctx.store.get_artifact(f"ticket-{TASK}")["payload"] == {"risk": risk}
    if final == "BLOCKED":
        assert task["state_reason"] == "high_risk_requires_human" and task["attempts"] == []


def test_a_replay_of_an_api_task_before_the_supervisor_runs_leaves_it_draft(rig: Rig, api: Client) -> None:
    status, created = api.post("/v1/tasks", rig.submission())
    assert status == 201
    count = len(rig.ctx.store.list_events(task_id=TASK))
    status, replay = api.post("/v1/tasks", rig.submission())
    assert status == 200 and replay == created and replay["state"] == "DRAFT"
    assert len(rig.ctx.store.list_events(task_id=TASK)) == count


def test_a_restart_resumes_from_durable_state_and_a_driven_task_is_left_alone(rig: Rig, api: Client) -> None:
    api.post("/v1/tasks", rig.submission())
    first = _loop(rig)
    assert first.tick() == 1 and rig.ctx.store.get_task(TASK)["state"] == "DONE"
    count = len(rig.ctx.store.list_events(task_id=TASK))
    second = _loop(rig)  # a new process: no memory, same picture from the store
    second.start()
    time.sleep(0.5)
    assert second.stop(10)
    assert len(rig.ctx.store.list_events(task_id=TASK)) == count and second.pending() == []


def test_a_pending_cancel_is_reconciled_by_the_loop(rig: Rig, api: Client) -> None:
    api.post("/v1/tasks", rig.submission())
    status, result = api.post(f"/v1/tasks/{TASK}/actions", {
        "schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "c-1", "action": "cancel"})
    assert status == 200 and result["status"] == "pending"
    _loop(rig).tick()
    assert rig.ctx.store.get_task(TASK)["state"] == "CANCELLED"


def test_a_paused_task_is_not_driven_until_resumed(rig: Rig, api: Client) -> None:
    api.post("/v1/tasks", rig.submission())
    service.hold(rig.ctx, TASK, paused=True)
    loop = _loop(rig)
    assert loop.pending() == [] and loop.tick() == 0
    service.hold(rig.ctx, TASK, paused=False)
    assert loop.tick() == 1 and rig.ctx.store.get_task(TASK)["state"] == "DONE"


def test_policy_reaches_the_supervisor_the_loop_builds(rig: Rig, api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    api.post("/v1/tasks", rig.submission())
    built: list[Any] = []
    real = service.build_supervisor

    def spy(ctx, project_id, repo_path, **options):
        supervisor = real(ctx, project_id, repo_path, **options)
        built.append((project_id, supervisor))
        return supervisor

    monkeypatch.setattr(service, "build_supervisor", spy)
    _loop(rig).tick()
    assert len(built) == 1 and built[0][1].project_id == built[0][0]  # one build per drive, through build_supervisor


def test_a_failing_task_backs_off_and_does_not_stop_the_loop(rig: Rig, api: Client) -> None:
    api.post("/v1/tasks", rig.submission())
    api.post("/v1/tasks", {**rig.submission("OTHER-1"), "correlation_id": "OTHER-1"})
    calls: list[str] = []

    def options(ctx, project_id):
        calls.append(project_id)
        raise RuntimeError("engine misconfigured")

    now = [0.0]
    loop = SupervisorLoop(rig.ctx, options, log=lambda message: None, clock=lambda: now[0])
    assert loop.tick() == 2 and len(calls) == 2  # both tried, neither raised out of the loop
    assert loop.tick() == 0  # backed off, not hot-looping
    now[0] += 3
    assert loop.tick() == 2
    assert rig.ctx.store.get_task(TASK)["state"] == "DRAFT"  # nothing was lost or half-applied


def test_ticket_for_is_the_wire_task_plus_server_fields(rig: Rig, api: Client) -> None:
    api.post("/v1/tasks", rig.submission())
    ticket = ticket_for(rig.ctx, rig.ctx.store.get_task(TASK))
    assert {k: ticket[k] for k in ticket if k not in WIRE_EXCLUDED} == {
        k: v for k, v in rig.fixture.ticket.items() if k not in WIRE_EXCLUDED}
    assert ticket["task_id"] == TASK and ticket["base_sha"] == rig.fixture.base_sha and ticket["max_retries"] == 1


def test_a_changed_ticket_is_still_refused_for_an_api_task(rig: Rig, api: Client) -> None:
    api.post("/v1/tasks", rig.submission())
    ticket = ticket_for(rig.ctx, rig.ctx.store.get_task(TASK))
    ticket["objective"] = "something else entirely"
    project = rig.ctx.store.get_project(ticket["project_id"])
    supervisor = service.build_supervisor(rig.ctx, ticket["project_id"], project["repo_path"], **rig.options(rig.ctx, ""))
    with pytest.raises(ValueError, match="differs"):
        supervisor.run(ticket)


@pytest.mark.parametrize("change", [
    {"extra": 1},                       # an injected key the submission never had
    {"max_retries": 99},                # retries differ from the durable task
    {"base_sha": "0" * 40},             # server-side identity is part of the comparison too
])
def test_an_api_ticket_must_equal_the_stored_submission_exactly(rig: Rig, api: Client, change: dict) -> None:
    api.post("/v1/tasks", rig.submission())
    ticket = {**ticket_for(rig.ctx, rig.ctx.store.get_task(TASK)), **change}
    project = rig.ctx.store.get_project(ticket["project_id"])
    supervisor = service.build_supervisor(rig.ctx, ticket["project_id"], project["repo_path"], **rig.options(rig.ctx, ""))
    with pytest.raises(ValueError):
        supervisor.run(ticket)


def test_serve_cli_flags_are_opt_in_and_validated(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    token = tmp_path / "token"
    token.write_text("t" * 32)
    token.chmod(0o600)
    root = str(tmp_path / "home")
    args = ["serve", "--root", root, "--token-file", str(token), "--port", "0", "--json"]
    assert cli.build_parser().parse_args(args).loop is False
    capsys.readouterr()
    assert cli.main([*args, "--loop"]) == service.EXIT_INVALID  # needs --loop-plan
    assert "--loop-plan" in capsys.readouterr().out
    bad = tmp_path / "plan.json"
    bad.write_text("{}")
    assert cli.main([*args, "--loop", "--loop-plan", str(bad)]) == service.EXIT_INVALID
    assert cli.main([*args, "--loop-interval", "0"]) == service.EXIT_INVALID


def test_sigterm_stops_the_server_and_the_loop(rig: Rig, tmp_path: Path) -> None:
    import os, signal, sys
    token = tmp_path / "token"
    token.write_text("t" * 32)
    token.chmod(0o600)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"implementation_plan": rig.fixture.worker_plan, "review_plan": rig.fixture.review_plan}))
    env = {**os.environ, "PYTHONPATH": str(Path(loop_module.__file__).resolve().parents[1])}
    process = subprocess.Popen(
        [sys.executable, "-m", "orchidctl", "serve", "--root", str(rig.root), "--token-file", str(token), "--port", "0",
         "--json", "--loop", "--loop-plan", str(plan), "--loop-interval", "0.1"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        assert json.loads(process.stdout.readline())["kind"] == "server"
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30) == 0
    finally:
        if process.poll() is None:
            process.kill()



def test_a_one_off_git_failure_in_the_accept_checks_is_retried_before_blocking(
        rig: Rig, api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    from contracts import ContractValidationError
    from supervisor import supervisor as supervisor_module

    real = supervisor_module.validate_task_repository
    calls = []

    def flaky(task: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise ContractValidationError("git rev-parse --verify refs/heads/main failed: index.lock exists")
        real(task)

    monkeypatch.setattr(supervisor_module, "validate_task_repository", flaky)
    monkeypatch.setattr(supervisor_module, "REPOSITORY_CHECK_GIT_RETRY_SECONDS", 0)
    api.post("/v1/tasks", rig.submission())
    _loop(rig).tick()
    assert rig.ctx.store.get_task(TASK)["state"] == "DONE" and len(calls) == 2

    def broken(task: Any) -> None:
        calls.append(1)
        raise ContractValidationError("git rev-parse --show-toplevel failed: not a git repository")

    calls.clear()
    monkeypatch.setattr(supervisor_module, "validate_task_repository", broken)
    api.post("/v1/tasks", rig.submission("DEMO-2"))
    _loop(rig).tick()
    task = rig.ctx.store.get_task("DEMO-2-r1")
    assert task["state"] == "BLOCKED" and task["state_reason"].startswith("repository_check_failed: git rev-parse")
    assert len(calls) == 3
