"""The stdlib validator must agree with jsonschema on every contract example."""

from __future__ import annotations

import json

import pytest

from orchidctl import schema
from tests.orchidctl.conftest import REPO_ROOT, schema_errors_jsonschema

EXAMPLES = REPO_ROOT / "contracts" / "examples"


def _cases() -> list:
    cases = []
    for expected in ("valid", "invalid"):
        for path in sorted((EXAMPLES / expected).glob("*.json")):
            cases.append(pytest.param(path, expected == "valid", id=f"{expected}/{path.name}"))
    return cases


@pytest.mark.parametrize(("path", "is_valid"), _cases())
def test_validator_agrees_with_jsonschema(path, is_valid) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    definition = document["kind"]
    mine = schema.validate(document, definition)
    reference = schema_errors_jsonschema(document, definition)
    assert (not mine) == is_valid
    assert (not reference) == is_valid


def test_validator_reports_json_paths() -> None:
    document = json.loads((EXAMPLES / "valid" / "task-submission.json").read_text(encoding="utf-8"))
    del document["task"]["objective"]
    document["revision"] = 0
    errors = schema.validate(document, "task_submission")
    assert any("$.task" in error and "objective" in error for error in errors)
    assert any("$.revision" in error for error in errors)
