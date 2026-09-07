from __future__ import annotations

import pytest

from providers import (
    CodexSchemaCompatibilityError,
    codex_transport_output_schema,
    decode_dynamic_record,
    encode_dynamic_record,
    validate_codex_transport_response,
    validate_codex_transport_schema,
)


def _plain(value):
    if isinstance(value, dict):
        return {key: _plain(child) for key, child in value.items()}
    try:
        return {key: _plain(child) for key, child in value.items()}
    except AttributeError:
        pass
    if isinstance(value, list):
        return [_plain(child) for child in value]
    return value


def _payload():
    return {
        "status": "completed",
        "summary": "compatible",
        "files_changed": [],
        "commands_run": [encode_dynamic_record({"argv": ["git", "status"], "exit_code": 0})],
        "tests_run": [],
        "test_results": [encode_dynamic_record({"name": "unit", "passed": True})],
        "assumptions": [],
        "risks": [],
        "acceptance_criteria": [],
        "escalation": None,
        "input_sha": "a" * 40,
        "head_sha": None,
        "commit_shas": [],
        "requirements_addressed": [],
        "findings": [],
        "blockers": [],
        "open_questions": [],
    }


def test_emitted_schema_is_closed_and_locally_compatible():
    schema = codex_transport_output_schema()
    validate_codex_transport_schema(schema)

    def walk(node):
        if not isinstance(node, dict) and not hasattr(node, "items"):
            return
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
        for key in ("properties", "$defs"):
            for child in node.get(key, {}).values():
                walk(child)
        if "items" in node:
            walk(node["items"])
        for child in node.get("anyOf", []):
            walk(child)

    walk(schema)


@pytest.mark.parametrize(
    "field",
    ["commands_run", "tests_run", "test_results", "findings"],
)
def test_original_rejected_open_array_object_sites_are_detected(field):
    schema = _plain(codex_transport_output_schema())
    schema["properties"][field]["items"] = {"type": "object"}
    with pytest.raises(CodexSchemaCompatibilityError) as error:
        validate_codex_transport_schema(schema)
    assert error.value.code == "codex_schema_object_open"
    assert error.value.path == f"$.properties.{field}.items"


def test_original_rejected_nullable_open_escalation_site_is_detected():
    schema = _plain(codex_transport_output_schema())
    schema["properties"]["escalation"] = {"type": ["object", "null"]}
    with pytest.raises(CodexSchemaCompatibilityError) as error:
        validate_codex_transport_schema(schema)
    assert error.value.code == "codex_schema_object_open"
    assert error.value.path == "$.properties.escalation"


def test_required_mismatch_array_items_and_nullable_response_are_checked():
    schema = _plain(codex_transport_output_schema())
    schema["$defs"]["dynamic_entry"]["required"] = ["key"]
    with pytest.raises(CodexSchemaCompatibilityError) as error:
        validate_codex_transport_schema(schema)
    assert error.value.code == "codex_schema_required_mismatch"

    schema = codex_transport_output_schema()
    payload = _payload()
    validate_codex_transport_response(payload, schema)
    payload["escalation"] = encode_dynamic_record({"reason": "human decision"})
    validate_codex_transport_response(payload, schema)


@pytest.mark.parametrize(
    ("mutation", "code"),
    [
        (lambda schema: schema["$defs"].__setitem__("broken", {"$ref": "#/$defs/missing"}), "codex_schema_ref_unresolved"),
        (lambda schema: schema["properties"]["files_changed"].pop("items"), "codex_schema_array_items_missing"),
        (lambda schema: schema["properties"]["summary"].__setitem__("pattern", ".*"), "codex_schema_keyword_unsupported"),
    ],
)
def test_malformed_references_arrays_and_unsupported_constructs_fail_closed(mutation, code):
    schema = _plain(codex_transport_output_schema())
    mutation(schema)
    with pytest.raises(CodexSchemaCompatibilityError) as error:
        validate_codex_transport_schema(schema)
    assert error.value.code == code


def test_dynamic_transport_round_trip_preserves_arbitrary_mapping_semantics():
    original = {
        "argv": ["python3", "-m", "unittest"],
        "details": {"counts": {"passed": 2}, "labels": ["unit", None]},
        "observed": False,
    }
    assert dict(decode_dynamic_record(encode_dynamic_record(original), path="$.record")) == original


def test_duplicate_dynamic_keys_are_rejected_explicitly():
    record = encode_dynamic_record({"key": "first"})
    record["entries"].append({"key": "key", "value_json": '"second"'})
    with pytest.raises(ValueError, match="duplicate key"):
        decode_dynamic_record(record, path="$.record")


def test_response_missing_and_extra_fields_are_rejected():
    schema = codex_transport_output_schema()
    missing = _payload()
    missing.pop("summary")
    with pytest.raises(CodexSchemaCompatibilityError) as error:
        validate_codex_transport_response(missing, schema)
    assert error.value.code == "codex_response_object_fields_invalid"

    extra = _payload()
    extra["unexpected"] = True
    with pytest.raises(CodexSchemaCompatibilityError) as error:
        validate_codex_transport_response(extra, schema)
    assert error.value.code == "codex_response_object_fields_invalid"


def test_schema_depth_limit_is_enforced():
    schema = _plain(codex_transport_output_schema())
    nested = {"type": "string"}
    for _ in range(30):
        nested = {"type": "array", "items": nested}
    schema["properties"]["summary"] = nested
    with pytest.raises(CodexSchemaCompatibilityError) as error:
        validate_codex_transport_schema(schema)
    assert error.value.code == "codex_schema_depth_exceeded"
