from __future__ import annotations

import json
import sqlite3

import pytest

from orchidctl import cli, service
from policy import PolicyError, PolicyStore
from state import StateStore
from state.store import ValidationError

POLICY = {"allowed_engines": ["mock_local"], "allowed_providers": ["mock_b_provider"], "test_commands": ["pytest -q"],
          "max_runtime_seconds": 600}


@pytest.fixture()
def store(tmp_path):
    return StateStore(tmp_path / "orchid.db")


def test_no_policy_by_default(store) -> None:
    policies = PolicyStore(store)
    assert policies.get("p") is None and policies.list() == [] and policies.history() == []


def test_set_versions_and_journals_every_change(store) -> None:
    policies = PolicyStore(store)
    first = policies.set("p", POLICY, actor="owner", reason="initial")
    assert first.version == 1 and first.updated_by == "owner" and first.document["max_runtime_seconds"] == 600
    second = policies.set("p", {**POLICY, "max_runtime_seconds": 900}, actor="owner", reason="longer builds")
    assert second.version == 2 and policies.get("p").document["max_runtime_seconds"] == 900
    history = policies.history("p")
    assert [(h["sequence"], h["action"], h["reason"]) for h in history] == [(1, "set", "initial"), (2, "set", "longer builds")]
    assert history[0]["before"] is None and history[1]["before"]["max_runtime_seconds"] == 600
    assert history[1]["after"]["max_runtime_seconds"] == 900 and history[1]["before_sha256"] == first.sha256


def test_setting_an_identical_policy_is_a_no_op(store) -> None:
    policies = PolicyStore(store)
    policies.set("p", POLICY, actor="owner")
    again = policies.set("p", dict(POLICY), actor="someone-else")
    assert again.version == 1 and again.updated_by == "owner" and len(policies.history()) == 1


def test_clear_journals_and_returns_to_no_policy(store) -> None:
    policies = PolicyStore(store)
    policies.set("p", POLICY, actor="owner")
    assert policies.clear("p", actor="owner", reason="back to grants") is True
    assert policies.get("p") is None and policies.clear("p", actor="owner") is False
    last = policies.history("p")[-1]
    assert last["action"] == "clear" and last["before"] is not None and last["after"] is None


def test_policies_are_per_project(store) -> None:
    policies = PolicyStore(store)
    policies.set("a", POLICY, actor="o")
    assert policies.get("b") is None and [r.project_id for r in policies.list()] == ["a"]


def test_invalid_policy_changes_nothing_and_journals_nothing(store) -> None:
    policies = PolicyStore(store)
    with pytest.raises(PolicyError):
        policies.set("p", {"max_runtime_seconds": -1}, actor="o")
    assert policies.get("p") is None and policies.history() == []
    for bad in (("", "o", None), ("p", " ", None), ("p", "o", " ")):
        with pytest.raises(ValidationError):
            policies.set(bad[0], POLICY, actor=bad[1], reason=bad[2])


def test_journal_cannot_be_rewritten_or_deleted(store) -> None:
    PolicyStore(store).set("p", POLICY, actor="o")
    connection = sqlite3.connect(store.database_path)
    try:
        for statement in ("UPDATE policy_journal SET actor = 'x'", "DELETE FROM policy_journal"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                connection.execute(statement)
    finally:
        connection.close()


def test_policy_survives_reopening_the_database(store, tmp_path) -> None:
    PolicyStore(store).set("p", POLICY, actor="o")
    reopened = PolicyStore(StateStore(tmp_path / "orchid.db"))
    assert reopened.get("p").document == PolicyStore(store).get("p").document


# --- orchidctl policy -------------------------------------------------------------------------


def run(capsys, *argv):
    code = cli.main([*argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_cli_show_without_a_policy_is_null_not_an_error(tmp_path, capsys) -> None:
    root = str(tmp_path / "home")
    code, document = run(capsys, "policy", "show", "--project", "p", "--root", root)
    assert code == 0 and document["kind"] == "policy" and document["policy"] is None
    code, listing = run(capsys, "policy", "show", "--root", root)
    assert code == 0 and listing == {"kind": "policy_list", "schema_version": listing["schema_version"], "policies": []}


def test_cli_set_show_history_clear(tmp_path, capsys) -> None:
    root = str(tmp_path / "home")
    code, document = run(capsys, "policy", "set", "--project", "p", json.dumps(POLICY), "--reason", "first", "--root", root)
    assert code == 0 and document["version"] == 1 and document["updated_by"] == "operator"
    assert document["policy"]["human_grant_required"] == ["deploy", "escalation", "merge", "paid_api_spend"]

    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps({**POLICY, "max_runtime_seconds": 60}))
    code, changed = run(capsys, "policy", "set", "--project", "p", str(policy_file), "--root", root)
    assert code == 0 and changed["version"] == 2

    code, shown = run(capsys, "policy", "show", "--project", "p", "--history", "--root", root)
    assert shown["policy"]["max_runtime_seconds"] == 60 and [h["action"] for h in shown["history"]] == ["set", "set"]
    assert shown["history"][0]["reason"] == "first"

    code, listing = run(capsys, "policy", "show", "--root", root)
    assert [p["project_id"] for p in listing["policies"]] == ["p"]

    code, cleared = run(capsys, "policy", "clear", "--project", "p", "--reason", "done", "--root", root)
    assert code == 0 and cleared["cleared"] is True and cleared["policy"] is None
    code, after = run(capsys, "policy", "show", "--project", "p", "--history", "--root", root)
    assert after["policy"] is None and [h["action"] for h in after["history"]] == ["set", "set", "clear"]


def test_cli_invalid_policy_exits_2_and_lists_problems(tmp_path, capsys) -> None:
    code, error = run(capsys, "policy", "set", "--project", "p", '{"allowed_engines": 1}', "--root", str(tmp_path / "h"))
    assert code == service.EXIT_INVALID and error["code"] == "invalid_policy"
    assert any("max_runtime_seconds" in item for item in error["details"])


def test_cli_text_output(tmp_path, capsys) -> None:
    root = str(tmp_path / "home")
    assert cli.main(["policy", "show", "--project", "p", "--root", root]) == 0
    assert "policy: none" in capsys.readouterr().out
    cli.main(["policy", "set", "--project", "p", json.dumps(POLICY), "--root", root])
    capsys.readouterr()
    assert cli.main(["policy", "show", "--project", "p", "--history", "--root", root]) == 0
    out = capsys.readouterr().out
    assert "allowed_engines: mock_local" in out and "max_runtime_seconds: 600" in out and "#1" in out
