from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchidctl import service
from tests.orchidctl.conftest import assert_valid


def test_submit_from_file_creates_a_draft_task_and_a_mirror(env, capsys) -> None:
    code, document = env.json(capsys, "submit", env.write("sub.json", env.submission()))
    assert code == 0
    assert_valid(document, "task")
    assert document["task_id"] == "FRIDAY-1421-r1"
    assert document["state"] == "DRAFT"
    assert document["correlation_id"] == "FRIDAY-1421"
    assert document["attempts"] == {"limit": 3, "used": 0, "items": []}
    assert (env.root / "mirrors" / "example.test" / "acme" / "api.git" / "HEAD").is_file()
    task = env.store.get_task("FRIDAY-1421-r1")
    assert task["base_sha"] == env.remote.first
    project = env.store.get_project(task["project_id"])
    assert project["repo_path"].endswith("mirrors/example.test/acme/api.git")
    assert project["metadata"]["repo_url"] == REMOTE_URL_CANONICAL


REMOTE_URL_CANONICAL = "https://example.test/acme/api"


def test_submit_accepts_inline_json_and_stdin(env, capsys, monkeypatch) -> None:
    code, out, _ = env.run(capsys, "submit", json.dumps(env.submission()), "--json")
    assert code == 0 and json.loads(out)["task_id"] == "FRIDAY-1421-r1"
    import io

    revised = env.submission(revision=2)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(revised)))
    code, out, _ = env.run(capsys, "submit", "-", "--json")
    assert code == 0 and json.loads(out)["task_id"] == "FRIDAY-1421-r2"


def test_submit_human_output_is_stable(env, capsys) -> None:
    code, out, _ = env.run(capsys, "submit", env.write("sub.json", env.submission()))
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == "submitted FRIDAY-1421-r1"
    assert lines[1:5] == [
        "task: FRIDAY-1421-r1",
        "state: DRAFT",
        "correlation: FRIDAY-1421",
        "project: example.test-acme-api",
    ]
    code, out, _ = env.run(capsys, "submit", env.write("sub.json", env.submission()))
    assert code == 0 and out.splitlines()[0] == "already submitted FRIDAY-1421-r1"


def test_submit_without_base_sha_resolves_the_branch_tip(env, capsys) -> None:
    tip = env.remote.commit("b.txt", "two")
    document = env.submission()
    del document["repo"]["base_sha"]
    code, task = env.json(capsys, "submit", env.write("sub.json", document))
    assert code == 0
    assert env.store.get_task(task["task_id"])["base_sha"] == tip
    _, page = env.json(capsys, "events", task["task_id"])
    assert page["events"][0]["payload"]["resolved_base_sha"] == tip


def test_resubmitting_the_same_document_is_idempotent(env, capsys) -> None:
    first = env.submit(capsys)
    second = env.submit(capsys)
    assert first["task_id"] == second["task_id"]
    assert len(env.store.list_tasks()) == 1
    assert len(env.store.list_events(task_id=first["task_id"])) == 1  # created, not repeated


def test_same_idempotency_key_with_a_different_document_is_refused(env, capsys) -> None:
    env.submit(capsys)
    changed = env.submission()
    changed["task"]["objective"] = "Something else entirely."
    code, error = env.json(capsys, "submit", env.write("sub2.json", changed))
    assert code == service.EXIT_REFUSED
    assert error["kind"] == "error" and error["code"] == "idempotency_conflict"


def test_a_new_revision_is_a_new_task(env, capsys) -> None:
    env.submit(capsys)
    second = env.submit(capsys, revision=2)
    assert second["task_id"] == "FRIDAY-1421-r2" and second["revision"] == 2
    assert {t["id"] for t in env.store.list_tasks()} == {"FRIDAY-1421-r1", "FRIDAY-1421-r2"}


def test_odd_correlation_ids_get_a_safe_unique_task_id() -> None:
    first = service.derive_task_id("PROJ 12/ab", 1)
    assert first != service.derive_task_id("PROJ-12/ab", 1)
    assert first.startswith("PROJ-12-ab-") and first.endswith("-r1")
    assert service.derive_task_id("PROJ-1", 3) == "PROJ-1-r3"
    long_id = service.derive_task_id("x" * 300, 1)
    assert len(long_id) <= 128


def test_invalid_submission_exits_2_and_lists_every_violation(env, capsys) -> None:
    document = env.submission()
    del document["task"]["objective"]
    document["revision"] = 0
    code, error = env.json(capsys, "submit", env.write("bad.json", document))
    assert code == service.EXIT_INVALID == 2
    assert error["code"] == "invalid_submission"
    assert any("objective" in item for item in error["details"])
    assert any("revision" in item for item in error["details"])
    assert not (env.root / "mirrors").exists() or not list((env.root / "mirrors").rglob("HEAD"))  # nothing fetched


def test_local_repo_path_in_a_submission_is_rejected_by_the_contract(env, capsys) -> None:
    document = env.submission()
    document["repo"] = {"url": "/srv/local/repo", "base_ref": "main"}
    code, error = env.json(capsys, "submit", env.write("local.json", document))
    assert code == 2 and error["code"] == "invalid_submission"


def test_semantic_checks_the_schema_cannot_express(env, capsys) -> None:
    document = env.submission()
    document["task"]["required_tests"].append(dict(document["task"]["required_tests"][0]))
    document["task"]["owned_files"] = ["src/auth/secrets.py"]
    code, error = env.json(capsys, "submit", env.write("sem.json", document))
    assert code == 2
    assert any("duplicate test_id" in item for item in error["details"])
    assert any("prohibited_files" in item for item in error["details"])


def test_unreadable_and_non_json_input_exit_2(env, capsys, tmp_path: Path) -> None:
    code, error = env.json(capsys, "submit", str(tmp_path / "missing.json"))
    assert code == 2 and error["code"] == "unreadable_input"
    broken = tmp_path / "broken.json"
    broken.write_text("{nope", encoding="utf-8")
    code, error = env.json(capsys, "submit", str(broken))
    assert code == 2 and error["code"] == "invalid_json"


def test_missing_base_sha_fails_clearly_and_persists_nothing(env, capsys) -> None:
    document = env.submission()
    document["repo"]["base_sha"] = "e" * 40
    code, error = env.json(capsys, "submit", env.write("nosha.json", document))
    assert code == service.EXIT_REPOSITORY == 5
    assert error["code"] == "base_sha_missing"
    assert "e" * 40 in error["message"]
    assert env.store.list_tasks() == []


def test_unreachable_base_sha_and_missing_base_ref_exit_5(env, capsys) -> None:
    side = env.remote.branch_off("topic", "t.txt")
    document = env.submission()
    document["repo"]["base_sha"] = side
    code, error = env.json(capsys, "submit", env.write("side.json", document))
    assert (code, error["code"]) == (5, "base_sha_not_reachable")
    document["repo"].update(base_ref="nope", default_branch="nope")
    del document["repo"]["base_sha"]
    code, error = env.json(capsys, "submit", env.write("ref.json", document))
    assert (code, error["code"]) == (5, "base_ref_missing")


def test_fetch_failure_exits_5_and_a_later_submit_succeeds(env, capsys, tmp_path: Path) -> None:
    moved = env.remote.bare.rename(tmp_path / "moved.git")
    code, error = env.json(capsys, "submit", env.write("sub.json", env.submission()))
    assert (code, error["code"]) == (5, "fetch_failed")
    assert env.store.list_tasks() == []
    moved.rename(env.remote.bare)
    assert env.submit(capsys)["state"] == "DRAFT"


def test_new_commits_are_fetched_at_submit_time(env, capsys) -> None:
    env.submit(capsys)
    later = env.remote.commit("b.txt", "two")
    document = env.submission(revision=2)
    document["repo"]["base_sha"] = later
    code, task = env.json(capsys, "submit", env.write("later.json", document))
    assert code == 0 and env.store.get_task(task["task_id"])["base_sha"] == later


def test_credentials_in_the_url_are_never_stored_printed_or_logged(env, capsys) -> None:
    document = env.submission()
    document["repo"]["url"] = "https://deploy:hunter2-s3cret@example.test/acme/api.git"
    code, out, err = env.run(capsys, "submit", env.write("creds.json", document), "--json")
    assert code == 0, out + err
    assert "hunter2" not in out + err
    stored = env.store.get_task("FRIDAY-1421-r1")["contract"]["execution_api"]
    assert stored["repo"]["url"] == REMOTE_URL_CANONICAL
    for path in env.root.rglob("*"):
        if path.is_file() and "hooks" not in path.parts:
            assert b"hunter2" not in path.read_bytes(), path
    # And a failing fetch of a credentialed URL does not echo the secret either.
    broken = env.submission(revision=2)
    broken["repo"]["url"] = "https://deploy:hunter2-s3cret@nowhere.invalid/acme/api.git"
    code, out, err = env.run(capsys, "submit", env.write("broken.json", broken))
    assert code == 5 and "hunter2" not in out + err


def test_budget_attempts_maps_to_the_task_attempt_limit(env, capsys) -> None:
    document = env.submit(capsys, budget={"attempts": 5})
    assert document["attempts"]["limit"] == 5
    assert env.store.get_task(document["task_id"])["max_retries"] == 4
