from __future__ import annotations

import copy
import json
import os
import sqlite3
from pathlib import Path

import pytest

from orchidctl import cli, service
from state import StateStore, TaskState
from tests.git.remote_fixture import Remote

REPO_ROOT = Path(__file__).resolve().parents[2]
SUBMISSION_EXAMPLE = REPO_ROOT / "contracts" / "examples" / "valid" / "task-submission.json"
REMOTE_URL = "https://example.test/acme/api"


class Env:
    """An isolated durable root plus a local bare remote reachable as https://example.test/acme/api."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path / "orchid-home"
        self.remote = Remote(tmp_path / "remote")
        config = tmp_path / "gitconfig"
        config.write_text(f'[url "{self.remote.url}"]\n\tinsteadOf = {REMOTE_URL}\n', encoding="utf-8")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv(service.ROOT_ENV, str(self.root))

    def run(self, capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
        capsys.readouterr()
        code = cli.main(list(argv))
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    def json(self, capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict]:
        code, out, _ = self.run(capsys, *argv, "--json")
        return code, json.loads(out)

    def submission(self, **overrides: object) -> dict:
        document = json.loads(SUBMISSION_EXAMPLE.read_text(encoding="utf-8"))
        document["repo"] = {"url": "https://github.com/acme/api.git", "base_ref": "main", "default_branch": "main"}
        document["repo"]["url"] = REMOTE_URL + ".git"
        document["repo"]["base_sha"] = self.remote.first
        for key, value in overrides.items():
            document[key] = value
        return copy.deepcopy(document)

    def write(self, name: str, document: object) -> str:
        path = self.root.parent / name
        path.write_text(json.dumps(document), encoding="utf-8")
        return str(path)

    def submit(self, capsys: pytest.CaptureFixture[str], **overrides: object) -> dict:
        code, document = self.json(capsys, "submit", self.write("sub.json", self.submission(**overrides)))
        assert code == 0, document
        return document

    def accept(self, task_id: str) -> None:
        """What the supervisor's accept step records for an ``ordinary`` task: DRAFT -> READY."""

        store = self.store
        base = store.get_task(task_id)["base_sha"]
        store.transition_task(task_id, TaskState.READY, actor="supervisor",
                              evidence=[{"kind": "commit", "id": "base", "sha256": None, "git_sha": base, "path": None}])

    @property
    def store(self) -> StateStore:
        return service.open_context(self.root).store

    def sql(self, statement: str, *params: object) -> None:
        connection = sqlite3.connect(self.root / "state" / "orchid.db")
        connection.execute(statement, params)
        connection.commit()
        connection.close()


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, monkeypatch)


def schema_errors_jsonschema(document: object, definition: str) -> list[str]:
    """Validate with the reference ``jsonschema`` library (dev dependency)."""

    from jsonschema import Draft202012Validator

    schema = json.loads((REPO_ROOT / "contracts" / "execution-api.v1.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(
        {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{definition}"}
    )
    return [error.message for error in validator.iter_errors(document)]


def assert_valid(document: dict, definition: str | None = None) -> None:
    """The document satisfies the contract, per both orchidctl's validator and jsonschema."""

    from orchidctl import schema

    definition = definition or document["kind"]
    assert schema_errors_jsonschema(document, definition) == []
    assert schema.validate(document, definition) == []
