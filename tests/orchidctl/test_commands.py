from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time

import pytest

from orchidctl import cli, service
from state import TaskState
from tests.orchidctl.conftest import REPO_ROOT, assert_valid

TASK = "FRIDAY-1421-r1"


def _commit_evidence(sha: str) -> list[dict]:
    return [{"kind": "commit", "id": "base", "sha256": None, "git_sha": sha, "path": None}]


# --- status ---------------------------------------------------------------------------------


def test_status_json_validates_against_the_task_schema(env, capsys) -> None:
    env.submit(capsys)
    code, document = env.json(capsys, "status", TASK)
    assert code == 0
    assert_valid(document, "task")
    assert document["state"] == "DRAFT" and document["candidate"] is None


def test_status_human_text_is_stable(env, capsys) -> None:
    env.submit(capsys)
    code, out, _ = env.run(capsys, "status", TASK)
    assert code == 0
    fields = [line.split(": ", 1)[0] for line in out.splitlines()]
    assert fields == ["task", "state", "correlation", "project", "title", "revision", "attempts", "created", "updated"]
    assert out.splitlines()[1] == "state: DRAFT"
    assert out.splitlines()[6] == "attempts: 0/3"


def test_status_reflects_attempts_and_block_reason(env, capsys) -> None:
    env.submit(capsys)
    env.accept(TASK)
    store = env.store
    store.claim_task(TASK, "worker-1")
    store.transition_task(TASK, TaskState.BLOCKED, evidence=_commit_evidence(env.remote.first), reason="needs a human")
    _, document = env.json(capsys, "status", TASK)
    assert_valid(document, "task")
    assert document["state"] == "BLOCKED" and document["state_reason"] == "needs a human"
    assert document["attempts"]["used"] == 1
    assert document["attempts"]["items"][0]["status"] == "BLOCKED"
    _, out, _ = env.run(capsys, "status", TASK)
    assert "state: BLOCKED (needs a human)" in out


def test_unknown_and_malformed_task_ids(env, capsys) -> None:
    code, error = env.json(capsys, "status", "nope")
    assert code == service.EXIT_NOT_FOUND == 3 and error["code"] == "not_found"
    code, error = env.json(capsys, "status", "../etc")
    assert code == 2 and error["code"] == "invalid_task_id"
    code, out, err = env.run(capsys, "status", "nope")
    assert code == 3 and out == "" and err == "error: task nope not found\n"


# --- list -----------------------------------------------------------------------------------


def test_list_filters_and_validates(env, capsys) -> None:
    env.submit(capsys)
    env.submit(capsys, revision=2)
    env.store.transition_task("FRIDAY-1421-r2", TaskState.CANCELLED, evidence=_commit_evidence(env.remote.first))
    code, listing = env.json(capsys, "list")
    assert code == 0 and listing["kind"] == "task_list"
    assert [t["task_id"] for t in listing["tasks"]] == ["FRIDAY-1421-r1", "FRIDAY-1421-r2"]
    for task in listing["tasks"]:
        assert_valid(task, "task")
    _, only = env.json(capsys, "list", "--state", "cancelled")
    assert [t["task_id"] for t in only["tasks"]] == ["FRIDAY-1421-r2"]
    _, none = env.json(capsys, "list", "--project", "other")
    assert none["tasks"] == []
    code, error = env.json(capsys, "list", "--state", "bogus")
    assert code == 2 and error["code"] == "invalid_state"


def test_list_human_output_is_tab_separated(env, capsys) -> None:
    env.submit(capsys)
    code, out, _ = env.run(capsys, "list")
    assert code == 0
    task_id, state, project, title = out.rstrip("\n").split("\t")
    assert (task_id, state, project) == (TASK, "DRAFT", "example.test-acme-api")
    assert title.startswith("Rotate refresh tokens")


def test_list_of_an_empty_root_is_empty_not_an_error(env, capsys) -> None:
    assert env.run(capsys, "list")[:2] == (0, "")
    assert env.json(capsys, "list")[1]["tasks"] == []


# --- events ---------------------------------------------------------------------------------


def test_events_page_validates_and_since_resumes(env, capsys) -> None:
    env.submit(capsys)
    env.accept(TASK)
    code, page = env.json(capsys, "events", TASK)
    assert code == 0
    assert_valid(page, "event_page")
    assert [e["type"] for e in page["events"]] == ["accepted", "state_changed"]
    assert page["events"][0]["payload"]["revision"] == 1
    assert page["next_cursor"] == str(page["events"][-1]["sequence"])
    code, resumed = env.json(capsys, "events", TASK, "--since", page["next_cursor"])
    assert code == 0 and resumed["events"] == [] and resumed["next_cursor"] == page["next_cursor"]
    assert_valid(resumed, "event_page")
    _, partial = env.json(capsys, "events", TASK, "--since", str(page["events"][0]["sequence"]))
    assert [e["type"] for e in partial["events"]] == ["state_changed"]


def test_events_human_lines_are_tab_separated(env, capsys) -> None:
    env.submit(capsys)
    env.accept(TASK)
    _, out, _ = env.run(capsys, "events", TASK)
    rows = [line.split("\t") for line in out.splitlines()]
    assert [row[2] for row in rows] == ["accepted", "state_changed"]
    assert rows[0][3] == "revision 1" and rows[1][3] == "DRAFT -> READY"
    assert [int(row[0]) for row in rows] == sorted(int(row[0]) for row in rows)


def test_events_map_orchid_transitions_to_contract_event_types(env, capsys) -> None:
    env.submit(capsys)
    env.accept(TASK)
    store = env.store
    sha = _commit_evidence(env.remote.first)
    store.claim_task(TASK, "w1")
    store.transition_task(TASK, TaskState.RETRYABLE, evidence=sha, reason="tests failed")
    store.transition_task(TASK, TaskState.READY, evidence=sha)
    store.claim_task(TASK, "w2")
    store.transition_task(TASK, TaskState.BLOCKED, evidence=sha, reason="budget_cap reached")
    _, page = env.json(capsys, "events", TASK)
    assert_valid(page, "event_page")
    types = [e["type"] for e in page["events"]]
    assert types == ["accepted", "state_changed", "state_changed", "failed", "state_changed", "state_changed", "blocked"]
    failed = page["events"][3]["payload"]
    assert failed == {"reason": "tests failed", "retryable": True}
    assert page["events"][-1]["payload"] == {"reason": "budget_cap reached"}
    sequences = [e["sequence"] for e in page["events"]]
    assert sequences == sorted(set(sequences))


def test_done_review_and_unmapped_events(env, capsys) -> None:
    env.submit(capsys)
    ctx = service.open_context(env.root)
    base = {"task_id": TASK, "from_state": "INTEGRATION", "evidence": [], "details": {}, "created_at": "2026-12-04T10:00:00.000000Z"}
    done = service._contract_event(ctx, {**base, "sequence": 9, "id": "e9", "event_type": "task_transitioned",
                                         "to_state": "DONE", "actor": "supervisor"}, 1)
    review = service._contract_event(ctx, {**base, "sequence": 10, "id": "e10", "event_type": "review_recorded",
                                           "from_state": None, "to_state": None, "actor": "worker",
                                           "details": {"verdict": "CHANGES_REQUESTED"}}, 1)
    assert done["type"] == "done" and done["payload"] == {"summary": "task completed"}
    assert review["type"] == "gate_result" and review["payload"] == {"gate": "review", "status": "failed"}
    assert review["actor"] == "worker"
    assert service._contract_event(ctx, {**base, "sequence": 11, "id": "e11", "event_type": "supervisor_action_applied",
                                         "to_state": None, "from_state": None, "actor": "supervisor"}, 1) is None
    page = {"schema_version": service.schema.SCHEMA_VERSION, "kind": "event_page", "next_cursor": "10", "events": [done, review]}
    assert_valid(page, "event_page")


def test_events_for_unknown_task_and_bad_cursor(env, capsys) -> None:
    assert env.json(capsys, "events", "nope")[0] == 3
    env.submit(capsys)
    code, error = env.json(capsys, "events", TASK, "--since", "abc")
    assert code == 2 and error["code"] == "invalid_cursor"


def test_follow_drains_and_stops_when_the_task_is_terminal(env, capsys) -> None:
    env.submit(capsys)
    env.accept(TASK)
    env.store.transition_task(TASK, TaskState.CANCELLED, evidence=_commit_evidence(env.remote.first), reason="stop")
    code, out, _ = env.run(capsys, "events", TASK, "--follow", "--json", "--interval", "0.01")
    assert code == 0
    pages = [json.loads(line) for line in out.splitlines()]
    assert len(pages) == 1  # one event_page per line, only non-empty pages
    assert_valid(pages[0], "event_page")
    assert [e["type"] for e in pages[0]["events"]] == ["accepted", "state_changed", "state_changed"]


def test_follow_streams_new_events_as_they_arrive(env, capsys) -> None:
    env.submit(capsys)
    env.accept(TASK)
    store = env.store

    def later() -> None:
        time.sleep(0.3)
        store.transition_task(TASK, TaskState.CANCELLED, evidence=_commit_evidence(env.remote.first), reason="stop")

    thread = threading.Thread(target=later)
    thread.start()
    code, out, _ = env.run(capsys, "events", TASK, "--follow", "--interval", "0.05", "--idle-timeout", "30")
    thread.join()
    assert code == 0
    assert [line.split("\t")[2] for line in out.splitlines()] == ["accepted", "state_changed", "state_changed"]


def test_follow_idle_timeout_ends_a_quiet_stream(env, capsys) -> None:
    env.submit(capsys)
    started = time.monotonic()
    code, out, _ = env.run(capsys, "events", TASK, "--follow", "--since", "2", "--interval", "0.05", "--idle-timeout", "0.2")
    assert code == 0 and out == "" and time.monotonic() - started < 10


def test_follow_rejects_a_non_positive_interval(env, capsys) -> None:
    env.submit(capsys)
    assert env.json(capsys, "events", TASK, "--follow", "--interval", "0")[0] == 2


# --- cancel ---------------------------------------------------------------------------------


def test_cancel_writes_intake_and_reports_a_pending_receipt(env, capsys) -> None:
    env.submit(capsys)
    code, result = env.json(capsys, "cancel", TASK, "--reason", "no longer needed")
    assert code == 0
    assert_valid(result, "action_result")
    assert result["accepted"] is True and result["status"] == "pending" and result["action"] == "cancel"
    assert result["state"] == "DRAFT"  # the CLI wrote intake only; the supervisor owns the transition
    _, page = env.json(capsys, "events", TASK)
    assert result["event_sequence"] == page["events"][-1]["sequence"]
    assert page["events"][-1]["actor"] == "operator"
    assert page["events"][-1]["payload"]["reason"] == "cancel requested: no longer needed"
    _, task = env.json(capsys, "status", TASK)
    assert task["state"] == "DRAFT"
    env.store.reconcile_cancellations(TASK)  # what the supervisor does at its next pass
    _, task = env.json(capsys, "status", TASK)
    assert task["state"] == "CANCELLED"


def test_cancel_is_idempotent(env, capsys) -> None:
    env.submit(capsys)
    first = env.json(capsys, "cancel", TASK, "--idempotency-key", "k1")[1]
    code, again = env.json(capsys, "cancel", TASK, "--idempotency-key", "k1")
    assert code == 0 and again["accepted"] is True
    assert again["event_sequence"] == first["event_sequence"]
    assert_valid(again, "action_result")
    assert len(env.store.list_events(task_id=TASK)) == 2  # no second cancel event


def test_cancel_of_a_finished_task_is_refused_with_exit_4(env, capsys) -> None:
    env.submit(capsys)
    env.sql("UPDATE tasks SET state = 'DONE' WHERE id = ?", TASK)
    code, result = env.json(capsys, "cancel", TASK)
    assert code == service.EXIT_REFUSED == 4
    assert_valid(result, "action_result")
    assert result["accepted"] is False and result["state"] == "DONE" and result["reason"]
    code, out, _ = env.run(capsys, "cancel", TASK)
    assert code == 4 and out.startswith("refused: ")


def test_cancel_human_output_and_unknown_task(env, capsys) -> None:
    env.submit(capsys)
    assert env.run(capsys, "cancel", TASK)[:2] == (0, f"cancel requested for {TASK} (state DRAFT; the supervisor applies it)\n")
    env.store.reconcile_cancellations(TASK)
    assert env.run(capsys, "cancel", TASK)[:2] == (0, f"cancelled {TASK} (state CANCELLED)\n")
    assert env.json(capsys, "cancel", "nope")[0] == 3


# --- pause / resume / provider-wait-tick -------------------------------------------------------


def test_pause_and_resume_set_the_global_control_mode(env, capsys) -> None:
    code, paused = env.json(capsys, "pause", "--reason", "maintenance")
    assert code == 0 and paused["kind"] == "control_mode"
    assert (paused["mode"], paused["reason"]) == ("PAUSED", "maintenance")
    assert env.store.get_control_mode()["mode"] == "PAUSED"
    assert env.run(capsys, "pause")[1] == "control mode: PAUSED\n"
    code, resumed = env.json(capsys, "resume")
    assert code == 0 and resumed["mode"] == "RUNNING"
    assert env.run(capsys, "resume")[1] == "control mode: RUNNING\n"
    assert [e["mode"] for e in env.store.list_control_events()] == ["PAUSED", "PAUSED", "RUNNING", "RUNNING"]
    assert env.json(capsys, "pause", "--reason", " ")[0] == 2


def test_provider_wait_tick_delegates_to_the_existing_command(env, capsys, monkeypatch) -> None:
    calls = []

    def fake(store, clock):
        calls.append((store, clock))
        return {"skipped": None, "probes": [{"k": 1}], "released": ["T-1"], "still_waiting": [], "errors": [], "recovered": []}

    monkeypatch.setattr("state.cli._provider_wait_tick", fake)
    code, out, _ = env.run(capsys, "provider-wait-tick")
    assert code == 0 and len(calls) == 1
    assert out == "probes: 1 released: 1 still waiting: 0 recovered: 0 errors: 0\n"
    code, document = env.json(capsys, "provider-wait-tick")
    assert document["kind"] == "provider_wait_tick" and document["released"] == ["T-1"]


def test_provider_wait_tick_real_run_and_paused_skip(env, capsys) -> None:
    code, document = env.json(capsys, "provider-wait-tick")
    assert code == 0 and document["skipped"] is None and document["errors"] == []
    env.run(capsys, "pause")
    code, document = env.json(capsys, "provider-wait-tick")
    assert code == 0 and document["skipped"] == "control_mode:PAUSED"
    assert env.run(capsys, "provider-wait-tick")[1] == "skipped: control_mode:PAUSED\n"


# --- process-level behaviour ---------------------------------------------------------------------


def test_durable_root_is_created_private_and_unsafe_roots_are_refused(env, capsys) -> None:
    env.run(capsys, "list")
    assert (env.root.stat().st_mode & 0o777) == 0o700
    env.root.chmod(0o777)
    code, error = env.json(capsys, "list")
    assert code == service.EXIT_ROOT == 6 and error["code"] == "root_unsafe"
    code, out, err = env.run(capsys, "list")
    assert code == 6 and "chmod 700" in err
    env.root.chmod(0o700)


def test_explicit_root_and_db_flags(env, capsys, tmp_path) -> None:
    other = tmp_path / "other-root"
    assert env.run(capsys, "list", "--root", str(other))[0] == 0
    assert (other / "state" / "orchid.db").is_file()
    db = tmp_path / "custom.db"
    assert env.run(capsys, "list", "--db", str(db))[0] == 0 and db.is_file()


def test_usage_errors_exit_2(env, capsys) -> None:
    for argv in ([], ["bogus"], ["status"], ["submit"]):
        with pytest.raises(SystemExit) as raised:
            cli.main(argv)
        assert raised.value.code == 2
    capsys.readouterr()


def test_every_command_accepts_json(env, capsys) -> None:
    def leaves(parser):
        nested = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]  # noqa: SLF001
        if not nested:
            yield parser
        for action in nested:
            for child in action.choices.values():
                yield from leaves(child)

    for command in leaves(cli.build_parser()):
        assert any("--json" in action.option_strings for action in command._actions)  # noqa: SLF001


def test_module_entry_point_runs_as_a_subprocess(tmp_path) -> None:
    environment = {"PATH": "/usr/bin:/bin", "ORCHID_HOME": str(tmp_path / "home"), "PYTHONPATH": str(REPO_ROOT / "src")}
    result = subprocess.run(
        [sys.executable, "-m", "orchidctl", "list", "--json"], capture_output=True, text=True, env=environment, check=False
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["tasks"] == []
    missing = subprocess.run(
        [sys.executable, "-m", "orchidctl", "status", "nope", "--json"], capture_output=True, text=True, env=environment, check=False
    )
    assert missing.returncode == 3 and json.loads(missing.stdout)["code"] == "not_found"


def test_console_script_is_declared() -> None:
    import tomllib

    scripts = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts == {"orchidctl": "orchidctl.cli:main", "orchid": "bench.cli:main"}
