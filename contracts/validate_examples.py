#!/usr/bin/env python3
"""Validate the Execution API contract examples.

Every file in examples/valid/ must satisfy contracts/execution-api.v1.json, and
every file in examples/invalid/ must fail it. Exits non-zero on any mismatch, so
the script can run in CI as a contract test.

Run with the one dependency it needs:

    uv run --with jsonschema python3 contracts/validate_examples.py

Orchid has no runtime dependency on jsonschema; this script is documentation
tooling only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError

CONTRACTS = Path(__file__).resolve().parent
SCHEMA_PATH = CONTRACTS / "execution-api.v1.json"
VALID_DIR = CONTRACTS / "examples" / "valid"
INVALID_DIR = CONTRACTS / "examples" / "invalid"

# `kind` -> definition name. Validating the matching branch directly keeps error
# messages about the document the example claims to be, instead of the first
# branch the root oneOf happens to try.
KINDS = {
    "task_submission": "task_submission",
    "task": "task",
    "action_request": "action_request",
    "action_result": "action_result",
    "event_page": "event_page",
    "capacity": "capacity",
    "error": "error",
}


def load(path: Path) -> object:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


class Validators:
    def __init__(self, schema: dict) -> None:
        self.root = Draft202012Validator(schema)
        self.branches = {
            kind: Draft202012Validator(
                {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{name}"}
            )
            for kind, name in KINDS.items()
        }

    def for_document(self, document: object) -> Draft202012Validator:
        if isinstance(document, dict) and document.get("kind") in self.branches:
            return self.branches[document["kind"]]
        return self.root


def _first_error(validator: Draft202012Validator, document: object) -> ValidationError | None:
    errors = sorted(
        validator.iter_errors(document),
        key=lambda error: ([str(part) for part in error.absolute_path], error.message),
    )
    return errors[0] if errors else None


# The scope-amendment surface (docs/SCOPE_AMENDMENTS.md) must stay exercised by a published valid example: each of its
# three event types, an `approval_required` carrying `reason_code`, and an `approve` request for a scope_amendment gate.
REQUIRED_EVENT_TYPES = ("scope_amendment_requested", "scope_amendment_approved", "scope_amendment_denied")


def _coverage_failures() -> list[str]:
    seen_types: set[str] = set()
    coded_approval = scope_gate_request = False
    for path in VALID_DIR.glob("*.json"):
        document = load(path)
        if not isinstance(document, dict):
            continue
        for event in document.get("events", []) if document.get("kind") == "event_page" else []:
            seen_types.add(event["type"])
            if event["type"] == "approval_required" and event["payload"].get("reason_code") == "scope_amendment_required":
                coded_approval = True
        if (document.get("kind") == "action_request" and document.get("action") == "approve"
                and str(document.get("gate", "")).startswith("scope_amendment:")):
            scope_gate_request = True
    failures = [f"no valid example has a {name} event" for name in REQUIRED_EVENT_TYPES if name not in seen_types]
    if not coded_approval:
        failures.append("no valid example has an approval_required event with reason_code scope_amendment_required")
    if not scope_gate_request:
        failures.append("no valid example approves a scope_amendment gate")
    return failures


def main() -> int:
    schema = load(SCHEMA_PATH)
    # check_schema also proves the document is a valid 2020-12 schema.
    Draft202012Validator.check_schema(schema)
    validators = Validators(schema)

    failures: list[str] = []
    checked = 0

    for path in sorted(VALID_DIR.glob("*.json")):
        checked += 1
        document = load(path)
        error = _first_error(validators.for_document(document), document)
        if error is None:
            print(f"PASS  valid   {path.name}")
            continue
        location = "/".join(str(part) for part in error.absolute_path) or "<root>"
        failures.append(f"valid example rejected: {path.name} at {location}: {error.message}")

    for path in sorted(INVALID_DIR.glob("*.json")):
        checked += 1
        document = load(path)
        error = _first_error(validators.for_document(document), document)
        if error is None:
            failures.append(f"invalid example accepted: {path.name}")
            continue
        location = "/".join(str(part) for part in error.absolute_path) or "<root>"
        first_line = error.message.splitlines()[0]
        print(f"PASS  invalid {path.name}  ({location}: {first_line[:90]})")

    failures.extend(_coverage_failures())
    print()
    if failures:
        for failure in failures:
            print(f"FAIL  {failure}", file=sys.stderr)
        print(f"{len(failures)} failure(s) across {checked} examples", file=sys.stderr)
        return 1

    print(f"{checked} examples validated: all valid examples pass, all invalid examples fail.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
