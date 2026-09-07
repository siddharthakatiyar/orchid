"""Codex structured-output transport schema and its deliberately small validator.

The provider transport is stricter than Orchid's frozen worker contract.  Dynamic Orchid
mappings cross that boundary as closed lists of key/JSON-value entries and are reconstructed
before the existing worker validator sees them.
"""

from __future__ import annotations

import json
from types import MappingProxyType
from typing import Any, Mapping, Sequence


CODEX_SCHEMA_DIALECT_VERSION = "orchid-codex-transport-v1"
CODEX_SCHEMA_MAX_BYTES = 64 * 1024
CODEX_SCHEMA_MAX_DEPTH = 24
_SUPPORTED_KEYWORDS = frozenset(
    {
        "$defs",
        "$ref",
        "$schema",
        "additionalProperties",
        "anyOf",
        "enum",
        "items",
        "minLength",
        "maxLength",
        "maxItems",
        "properties",
        "required",
        "type",
    }
)
_PRIMITIVE_TYPES = frozenset({"array", "boolean", "integer", "null", "number", "object", "string"})


class CodexSchemaCompatibilityError(ValueError):
    def __init__(self, code: str, path: str, detail: str) -> None:
        self.code = code
        self.path = path
        self.detail = detail
        super().__init__(f"{code} at {path}: {detail}")

    def __str__(self) -> str:
        return f"{self.code} at {self.path}: {self.detail}"


def _fail(code: str, path: str, detail: str) -> None:
    raise CodexSchemaCompatibilityError(code, path, detail)


def codex_transport_output_schema() -> Mapping[str, Any]:
    """Return the exact closed schema accepted from Codex before translation."""

    string_array = {"type": "array", "items": {"type": "string"}}
    dynamic_record_array = {
        "type": "array",
        "items": {"$ref": "#/$defs/dynamic_record"},
    }
    properties: dict[str, Any] = {
        "status": {"type": "string", "enum": ["completed", "blocked", "failed"]},
        "summary": {"type": "string", "minLength": 1},
        "files_changed": string_array,
        "commands_run": dynamic_record_array,
        "tests_run": dynamic_record_array,
        "test_results": dynamic_record_array,
        "assumptions": string_array,
        "risks": string_array,
        "acceptance_criteria": string_array,
        "escalation": {
            "anyOf": [
                {"$ref": "#/$defs/dynamic_record"},
                {"type": "null"},
            ]
        },
        "input_sha": {"type": "string"},
        "head_sha": {"type": ["string", "null"]},
        "commit_shas": string_array,
        "requirements_addressed": string_array,
        "findings": dynamic_record_array,
        "blockers": string_array,
        "open_questions": string_array,
    }
    return MappingProxyType(
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$defs": {
                "dynamic_entry": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["key", "value_json"],
                    "properties": {
                        "key": {"type": "string", "minLength": 1},
                        "value_json": {"type": "string"},
                    },
                },
                "dynamic_record": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["entries"],
                    "properties": {
                        "entries": {
                            "type": "array",
                            "items": {"$ref": "#/$defs/dynamic_entry"},
                        }
                    },
                },
            },
            "type": "object",
            "additionalProperties": False,
            "required": list(properties),
            "properties": properties,
        }
    )


def _resolve_ref(root: Mapping[str, Any], reference: str, path: str) -> Mapping[str, Any]:
    if not reference.startswith("#/$defs/") or "/" in reference[len("#/$defs/") :]:
        _fail("codex_schema_ref_unsupported", path, "only direct local $defs references are supported")
    name = reference[len("#/$defs/") :]
    definitions = root.get("$defs")
    target = definitions.get(name) if isinstance(definitions, Mapping) else None
    if not isinstance(target, Mapping):
        _fail("codex_schema_ref_unresolved", path, f"unresolved definition {name!r}")
    return target


def _schema_type(node: Mapping[str, Any], path: str) -> tuple[str, ...]:
    raw = node.get("type")
    if isinstance(raw, str):
        values = (raw,)
    elif isinstance(raw, list) and raw and all(isinstance(item, str) for item in raw):
        values = tuple(raw)
        if len(set(values)) != len(values):
            _fail("codex_schema_type_invalid", path, "type alternatives must be unique")
    else:
        _fail("codex_schema_type_invalid", path, "schema type must be text or a non-empty text list")
    if any(value not in _PRIMITIVE_TYPES for value in values):
        _fail("codex_schema_type_unsupported", path, "schema uses an unsupported type")
    return values


def _validate_schema_node(
    node: Any,
    *,
    root: Mapping[str, Any],
    path: str,
    depth: int,
    ref_stack: tuple[str, ...],
) -> None:
    if depth > CODEX_SCHEMA_MAX_DEPTH:
        _fail("codex_schema_depth_exceeded", path, "schema exceeds the configured depth limit")
    if not isinstance(node, Mapping):
        _fail("codex_schema_node_invalid", path, "schema node must be an object")
    unknown = set(node) - _SUPPORTED_KEYWORDS
    if unknown:
        _fail("codex_schema_keyword_unsupported", path, f"unsupported keyword {sorted(unknown)[0]!r}")
    if "$ref" in node:
        if set(node) != {"$ref"} or not isinstance(node["$ref"], str):
            _fail("codex_schema_ref_invalid", path, "$ref nodes cannot have sibling keywords")
        reference = node["$ref"]
        if reference in ref_stack:
            _fail("codex_schema_ref_recursive", path, "recursive references are not supported")
        _validate_schema_node(
            _resolve_ref(root, reference, f"{path}.$ref"),
            root=root,
            path=f"{path}->$ref({reference})",
            depth=depth + 1,
            ref_stack=(*ref_stack, reference),
        )
        return
    if "anyOf" in node:
        if set(node) != {"anyOf"}:
            _fail("codex_schema_union_invalid", path, "anyOf cannot have sibling keywords")
        branches = node["anyOf"]
        if not isinstance(branches, list) or len(branches) < 2:
            _fail("codex_schema_union_invalid", path, "anyOf requires at least two branches")
        for index, branch in enumerate(branches):
            _validate_schema_node(
                branch,
                root=root,
                path=f"{path}.anyOf[{index}]",
                depth=depth + 1,
                ref_stack=ref_stack,
            )
        return
    types = _schema_type(node, path)
    if "object" in types:
        properties = node.get("properties")
        required = node.get("required")
        if node.get("additionalProperties") is not False:
            _fail("codex_schema_object_open", path, "object schemas require additionalProperties=false")
        if not isinstance(properties, Mapping) or any(not isinstance(key, str) for key in properties):
            _fail("codex_schema_properties_invalid", path, "object properties must be a string-keyed object")
        if not isinstance(required, list) or any(not isinstance(item, str) for item in required):
            _fail("codex_schema_required_invalid", path, "object required must be a text list")
        if len(set(required)) != len(required) or set(required) != set(properties):
            _fail("codex_schema_required_mismatch", path, "every declared property must be required exactly once")
        for name, child in properties.items():
            _validate_schema_node(
                child,
                root=root,
                path=f"{path}.properties.{name}",
                depth=depth + 1,
                ref_stack=ref_stack,
            )
    elif any(key in node for key in ("properties", "required", "additionalProperties")):
        _fail("codex_schema_object_keywords_invalid", path, "object keywords require object type")
    if "array" in types:
        if "items" not in node:
            _fail("codex_schema_array_items_missing", path, "array schemas require items")
        _validate_schema_node(
            node["items"],
            root=root,
            path=f"{path}.items",
            depth=depth + 1,
            ref_stack=ref_stack,
        )
    elif "items" in node:
        _fail("codex_schema_array_items_invalid", path, "items requires array type")
    if "enum" in node and (not isinstance(node["enum"], list) or not node["enum"]):
        _fail("codex_schema_enum_invalid", path, "enum must be a non-empty list")
    if "minLength" in node and (
        "string" not in types or type(node["minLength"]) is not int or node["minLength"] < 0
    ):
        _fail("codex_schema_min_length_invalid", path, "minLength requires a non-negative integer string constraint")

    for keyword, expected_type in (("maxLength", "string"), ("maxItems", "array")):
        if keyword in node and (expected_type not in types or type(node[keyword]) is not int or node[keyword] < 0):
            _fail("codex_schema_bound_invalid", path, "bounds require non-negative integer constraints")


def validate_codex_transport_schema(schema: Mapping[str, Any]) -> None:
    """Fail locally when Orchid's emitted schema leaves the supported Codex dialect."""

    try:
        def plain(value: Any) -> Any:
            if isinstance(value, Mapping):
                return {key: plain(child) for key, child in value.items()}
            if isinstance(value, tuple):
                return [plain(child) for child in value]
            if isinstance(value, list):
                return [plain(child) for child in value]
            return value

        encoded = json.dumps(
            plain(schema), sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise CodexSchemaCompatibilityError(
            "codex_schema_not_json", "$", "schema is not deterministic JSON"
        ) from error
    if len(encoded) > CODEX_SCHEMA_MAX_BYTES:
        _fail("codex_schema_size_exceeded", "$", "schema exceeds the configured byte limit")
    if not isinstance(schema, Mapping) or schema.get("type") != "object":
        _fail("codex_schema_root_invalid", "$", "transport schema root must be an object")
    definitions = schema.get("$defs", {})
    if not isinstance(definitions, Mapping) or any(not isinstance(name, str) for name in definitions):
        _fail("codex_schema_definitions_invalid", "$.$defs", "$defs must be a string-keyed object")
    for name, definition in definitions.items():
        _validate_schema_node(
            definition,
            root=schema,
            path=f"$.$defs.{name}",
            depth=1,
            ref_stack=(),
        )
    _validate_schema_node(schema, root=schema, path="$", depth=0, ref_stack=())


def _matches_type(value: Any, schema_type: str) -> bool:
    return {
        "array": isinstance(value, list),
        "boolean": type(value) is bool,
        "integer": type(value) is int,
        "null": value is None,
        "number": type(value) in {int, float},
        "object": isinstance(value, Mapping),
        "string": isinstance(value, str),
    }[schema_type]


def _validate_instance(
    value: Any,
    node: Mapping[str, Any],
    *,
    root: Mapping[str, Any],
    path: str,
    depth: int,
) -> None:
    if "$ref" in node:
        _validate_instance(value, _resolve_ref(root, node["$ref"], path), root=root, path=path, depth=depth + 1)
        return
    if "anyOf" in node:
        matches = 0
        for branch in node["anyOf"]:
            try:
                _validate_instance(value, branch, root=root, path=path, depth=depth + 1)
            except CodexSchemaCompatibilityError:
                continue
            matches += 1
        if matches != 1:
            _fail("codex_response_union_invalid", path, "value must match exactly one union branch")
        return
    types = _schema_type(node, path)
    if not any(_matches_type(value, item) for item in types):
        _fail("codex_response_type_invalid", path, f"expected {' or '.join(types)}")
    if value is None:
        return
    if isinstance(value, Mapping) and "object" in types:
        properties = node["properties"]
        if set(value) != set(properties):
            missing = sorted(set(properties) - set(value))
            extra = sorted(set(value) - set(properties))
            detail = f"missing={missing}, extra={extra}"
            _fail("codex_response_object_fields_invalid", path, detail)
        for name, child in properties.items():
            _validate_instance(value[name], child, root=root, path=f"{path}.{name}", depth=depth + 1)
    if isinstance(value, list) and "array" in types:
        if len(value) > node.get("maxItems", len(value)):
            _fail("codex_response_array_long", path, "array exceeds maxItems")
        for index, item in enumerate(value):
            _validate_instance(item, node["items"], root=root, path=f"{path}[{index}]", depth=depth + 1)
    if isinstance(value, str):
        if len(value) > node.get("maxLength", len(value)):
            _fail("codex_response_string_long", path, "string exceeds maxLength")
        if value not in node.get("enum", [value]):
            _fail("codex_response_enum_invalid", path, "value is outside the closed enum")
        if len(value) < node.get("minLength", 0):
            _fail("codex_response_string_short", path, "string is shorter than minLength")


def validate_codex_transport_response(payload: Any, schema: Mapping[str, Any]) -> None:
    """Validate a response against the already compatibility-checked transport schema."""

    validate_codex_transport_schema(schema)
    _validate_instance(payload, schema, root=schema, path="$", depth=0)


def encode_dynamic_record(value: Mapping[str, Any]) -> dict[str, Any]:
    """Encode a dynamic internal mapping into a closed provider transport record."""

    if not isinstance(value, Mapping) or any(not isinstance(key, str) or not key for key in value):
        raise ValueError("dynamic record must have non-empty text keys")
    return {
        "entries": [
            {
                "key": key,
                "value_json": json.dumps(value[key], sort_keys=True, separators=(",", ":")),
            }
            for key in sorted(value)
        ]
    }


def decode_dynamic_record(value: Mapping[str, Any], *, path: str) -> Mapping[str, Any]:
    """Reconstruct a dynamic mapping, rejecting duplicate keys and malformed JSON values."""

    if not isinstance(value, Mapping) or set(value) != {"entries"} or not isinstance(value["entries"], list):
        raise ValueError(f"{path} is not a closed dynamic record")
    decoded: dict[str, Any] = {}
    for index, entry in enumerate(value["entries"]):
        entry_path = f"{path}.entries[{index}]"
        if not isinstance(entry, Mapping) or set(entry) != {"key", "value_json"}:
            raise ValueError(f"{entry_path} is malformed")
        key = entry["key"]
        encoded = entry["value_json"]
        if not isinstance(key, str) or not key or not isinstance(encoded, str):
            raise ValueError(f"{entry_path} has invalid fields")
        if key in decoded:
            raise ValueError(f"{path} contains duplicate key {key!r}")
        try:
            decoded[key] = json.loads(encoded)
        except json.JSONDecodeError as error:
            raise ValueError(f"{entry_path}.value_json is invalid JSON") from error
    return MappingProxyType(decoded)


def decode_dynamic_record_array(value: Sequence[Mapping[str, Any]], *, path: str) -> tuple[Mapping[str, Any], ...]:
    return tuple(
        decode_dynamic_record(item, path=f"{path}[{index}]")
        for index, item in enumerate(value)
    )


__all__ = [
    "CODEX_SCHEMA_DIALECT_VERSION",
    "CODEX_SCHEMA_MAX_BYTES",
    "CODEX_SCHEMA_MAX_DEPTH",
    "CodexSchemaCompatibilityError",
    "codex_transport_output_schema",
    "decode_dynamic_record",
    "decode_dynamic_record_array",
    "encode_dynamic_record",
    "validate_codex_transport_response",
    "validate_codex_transport_schema",
]
