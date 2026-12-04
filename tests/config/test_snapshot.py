from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from config import (
    AdapterCapabilityView,
    ExecutionRoutingRequest,
    ExecutionSnapshotReadState,
    LifecycleRole,
    RetryContext,
    SnapshotError,
    build_execution_snapshot,
    build_ready_availability_view,
    build_resolved_control_plane_config,
    canonical_json_bytes,
    contributor_identity_from_snapshot,
    load_configuration,
    read_execution_snapshot_metadata,
    resolve_execution_target,
    resolved_config_to_primitive,
    sha256_hex,
    snapshot_from_primitive,
    snapshot_to_primitive,
    verify_execution_snapshot,
)
from config.schema import LogicalRole, TaskRisk, to_primitive


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "config" / "control-plane.yaml"
ADAPTERS = AdapterCapabilityView(frozenset({"deterministic_mock_v1"}))
CREATED_AT = "2026-08-31T12:34:56Z"
SECRETS = (
    "FAKE_OPENAI_SECRET",
    "FAKE_ANTHROPIC_SECRET",
    "FAKE_DEEPSEEK_SECRET",
    "UNRELATED_SECRET",
)


def _loaded(profile: str = "mock_a", **kwargs):
    return load_configuration(
        BASE,
        profile_name=profile,
        environment=kwargs.pop("environment", {}),
        runtime_override_path=kwargs.pop("runtime_override_path", None),
        **kwargs,
    )


def _request(
    role: LogicalRole = LogicalRole.IMPLEMENTATION_WORKER,
    *,
    execution_id: str = "exec-snapshot-test",
    contributors=(),
    retry_context: RetryContext | None = None,
):
    return ExecutionRoutingRequest(
        routing_request_version=1,
        execution_id=execution_id,
        project_id="truth-slice-demo",
        logical_role=role,
        lifecycle_role=(
            LifecycleRole.REVIEW
            if role in {LogicalRole.STANDARD_REVIEWER, LogicalRole.CRITICAL_REVIEWER}
            else LifecycleRole.IMPLEMENT
        ),
        risk=TaskRisk.ORDINARY,
        required_capabilities=frozenset(),
        contributors=tuple(contributors),
        prior_failures=(),
        escalation_authorized=False,
        retry_context=retry_context or RetryContext({}, 0, 0),
    )


def _snapshot(
    profile: str = "mock_a",
    *,
    role: LogicalRole = LogicalRole.IMPLEMENTATION_WORKER,
    contributors=(),
    created_at: str = CREATED_AT,
    retry_context: RetryContext | None = None,
):
    loaded = _loaded(profile)
    resolved = build_resolved_control_plane_config(
        loaded, reload_generation=7, repository_root=ROOT
    )
    availability = build_ready_availability_view(loaded.config, ADAPTERS)
    request = _request(role, contributors=contributors, retry_context=retry_context)
    selected = resolve_execution_target(loaded.config, request, availability, ADAPTERS)
    snapshot = build_execution_snapshot(
        resolved,
        request,
        selected,
        availability,
        invocation_id="invoke-snapshot-test",
        created_at=created_at,
        retry_context=request.retry_context,
        contributors=request.contributors,
    )
    return loaded, resolved, request, selected, availability, snapshot


def _all_string_paths(value, path="$", result=None):
    result = [] if result is None else result
    if isinstance(value, dict):
        for key, item in value.items():
            _all_string_paths(item, f"{path}.{key}", result)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _all_string_paths(item, f"{path}[{index}]", result)
    elif isinstance(value, str):
        result.append((path, value))
    return result


def test_canonical_mapping_order_is_irrelevant_and_sequence_order_is_authoritative():
    left = {"z": 1, "a": ["first", "second"]}
    right = {"a": ["first", "second"], "z": 1.0}
    reordered_sequence = {"z": 1, "a": ["second", "first"]}
    assert canonical_json_bytes(left) == canonical_json_bytes(right)
    assert canonical_json_bytes(left) != canonical_json_bytes(reordered_sequence)


def test_canonical_utf8_escaping_and_no_insignificant_whitespace():
    assert canonical_json_bytes({"é": "line\n\"quoted\""}) == (
        '{"é":"line\\n\\"quoted\\""}'.encode("utf-8")
    )


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ((1, 1.0, Decimal("1.000")), b"1"),
        ((0, 0.0, -0.0, Decimal("-0.000")), b"0"),
        ((Decimal("1.2300"), 1.23), b"1.23"),
        ((1e-7, Decimal("0.0000001")), b"0.0000001"),
    ],
)
def test_canonical_finite_numeric_normalization(values, expected):
    assert {canonical_json_bytes(value) for value in values} == {expected}


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), Decimal("NaN")])
def test_canonical_rejects_nonfinite_numbers_without_echoing_values(value):
    with pytest.raises(ValueError) as error:
        canonical_json_bytes(value)
    assert "non-finite" in str(error.value)


def test_canonical_bytes_and_hash_match_in_independent_interpreters():
    program = """
from config import canonical_json_bytes, sha256_hex
value = {'z': [1.0, -0.0, 'é'], 'a': {'right': True, 'none': None}}
data = canonical_json_bytes(value)
print(data.hex())
print(sha256_hex(data))
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(ROOT / "src")
    results = [
        subprocess.run(
            [sys.executable, "-c", program],
            check=True,
            capture_output=True,
            text=True,
            env=environment,
            cwd=ROOT,
        ).stdout
        for _ in range(2)
    ]
    assert results[0] == results[1]


def test_same_typed_config_from_comment_only_yaml_change_has_same_resolved_hash(tmp_path):
    first = tmp_path / "first" / "config"
    second = tmp_path / "second" / "config"
    shutil.copytree(ROOT / "config", first)
    shutil.copytree(ROOT / "config", second)
    second_base = second / "control-plane.yaml"
    second_base.write_text(
        "# source-only change\n" + second_base.read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )
    first_loaded = load_configuration(
        first / "control-plane.yaml", profile_name="mock_a", environment={}, runtime_override_path=None
    )
    second_loaded = load_configuration(
        second / "control-plane.yaml", profile_name="mock_a", environment={}, runtime_override_path=None
    )
    first_resolved = build_resolved_control_plane_config(first_loaded, reload_generation=1)
    second_resolved = build_resolved_control_plane_config(second_loaded, reload_generation=2)
    assert first_resolved.resolved_config_hash == second_resolved.resolved_config_hash
    assert first_resolved.sources["base"].sha256 != second_resolved.sources["base"].sha256


def test_resolved_hash_changes_for_candidate_order_and_effective_profile():
    loaded_a = _loaded("mock_a")
    loaded_b = _loaded("mock_b")
    resolved_a = build_resolved_control_plane_config(loaded_a, reload_generation=0)
    resolved_b = build_resolved_control_plane_config(loaded_b, reload_generation=0)
    assert resolved_a.resolved_config_hash != resolved_b.resolved_config_hash

    role = loaded_a.config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    changed_role = replace(
        role,
        selection=replace(
            role.selection,
            candidate_order=tuple(reversed(role.selection.candidate_order)) + ("inert_order_fact",),
        ),
    )
    roles = dict(loaded_a.config.roles)
    roles[LogicalRole.IMPLEMENTATION_WORKER] = changed_role
    changed_config = replace(loaded_a.config, roles=roles)
    changed_loaded = replace(loaded_a, config=changed_config)
    changed = build_resolved_control_plane_config(changed_loaded, reload_generation=0)
    assert changed.resolved_config_hash != resolved_a.resolved_config_hash


def test_reload_generation_is_operational_metadata_and_does_not_change_hash():
    loaded = _loaded()
    first = build_resolved_control_plane_config(loaded, reload_generation=1)
    second = build_resolved_control_plane_config(loaded, reload_generation=99)
    assert first.reload_generation != second.reload_generation
    assert first.resolved_config_hash == second.resolved_config_hash


def test_runtime_revision_source_hash_and_safe_environment_override_are_captured(tmp_path):
    override = tmp_path / "runtime-override.json"
    raw = {
        "override_version": 1,
        "revision": 17,
        "actor": "operator-id",
        "reason": "incident narrowing",
        "created_at": "2026-08-31T10:00:00Z",
        "patch": {"runtime": {"concurrency": {"global": 1}}},
    }
    override.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    loaded = load_configuration(
        BASE,
        profile_name="mock_a",
        environment={"ORCHID_IMPLEMENTATION_MAX_CONCURRENCY": "1"},
        runtime_override_path=override,
        now=datetime(2026, 8, 31, 11, tzinfo=timezone.utc),
    )
    resolved = build_resolved_control_plane_config(loaded, reload_generation=3)
    assert resolved.runtime_override_revision == 17
    assert resolved.sources["runtime_override"].sha256 == sha256_hex(override.read_bytes())
    assert [(item.name, item.target_path, item.parsed_safe_value) for item in resolved.applied_environment_overrides] == [
        ("ORCHID_IMPLEMENTATION_MAX_CONCURRENCY", "/runtime/concurrency/implementation", 1)
    ]


def test_resolved_representation_has_no_absolute_host_paths_or_credential_values():
    environment = {name: f"value-for-{name}" for name in SECRETS}
    loaded = _loaded(environment=environment)
    resolved = build_resolved_control_plane_config(loaded, reload_generation=0, repository_root=ROOT)
    primitive = resolved_config_to_primitive(resolved)
    encoded = canonical_json_bytes(primitive)
    assert str(ROOT).encode() not in encoded
    for name in SECRETS:
        assert f"value-for-{name}".encode() not in encoded
    assert sha256_hex(canonical_json_bytes(to_primitive(resolved.config))) == resolved.resolved_config_hash


def test_snapshot_is_deterministic_and_captures_selected_trace_availability_retry_and_source_facts():
    retry = RetryContext({"mock_implementation": 0}, 0, 0)
    _, resolved, request, selected, availability, first = _snapshot(retry_context=retry)
    second = build_execution_snapshot(
        resolved,
        request,
        selected,
        availability,
        invocation_id="invoke-snapshot-test",
        created_at=CREATED_AT,
    )
    primitive = snapshot_to_primitive(first)
    assert primitive == snapshot_to_primitive(second)
    assert primitive["selection"]["provider_alias"] == selected.provider_alias
    assert primitive["selection"]["independence_group"] == selected.independence_group
    assert primitive["candidate_evaluation"] == to_primitive(selected.candidate_evaluation)
    assert set(primitive["availability"]) == {"engine", "provider", "model", "adapter"}
    assert primitive["retry_context"]["candidate_invocation_counts"] == {"mock_implementation": 0}
    assert primitive["source_hashes"]["base"] == resolved.sources["base"].sha256
    assert verify_execution_snapshot(first) == first
    assert snapshot_from_primitive(primitive) == first


def test_review_snapshot_captures_verified_contributor_constraints_and_conversion():
    *_, implementation = _snapshot()
    identity = contributor_identity_from_snapshot(implementation)
    _, _, _, reviewer, _, review_snapshot = _snapshot(
        role=LogicalRole.STANDARD_REVIEWER, contributors=(identity,)
    )
    constraints = snapshot_to_primitive(review_snapshot)["review_constraints"]
    assert constraints["contributor_snapshot_ids"] == [implementation.snapshot_id]
    assert constraints["compared_independence_groups"] == [identity.independence_group]
    assert reviewer.independence_group != identity.independence_group
    assert contributor_identity_from_snapshot(review_snapshot).snapshot_id == review_snapshot.snapshot_id


def test_native_model_id_occurs_only_as_selected_execution_fact_and_secrets_are_absent():
    _, _, _, selected, _, snapshot = _snapshot()
    primitive = snapshot_to_primitive(snapshot)
    native_paths = [path for path, value in _all_string_paths(primitive) if value == selected.native_model_id]
    assert native_paths == ["$.selection.native_model_id"]
    encoded = canonical_json_bytes(primitive)
    for secret in SECRETS:
        assert secret.encode() not in encoded


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value["selection"].__setitem__("provider_alias", "mock_c_provider"),
        lambda value: value["candidate_evaluation"][0].__setitem__("outcome", "rejected"),
        lambda value: value["selection"].__setitem__("independence_group", "mock_group_c"),
        lambda value: value["source_hashes"].__setitem__("base", "0" * 64),
        lambda value: value["retry_context"].__setitem__("total_invocation_count", 22),
        lambda value: value.__setitem__("created_at", "2026-08-31T12:34:57Z"),
        lambda value: value.__setitem__("snapshot_id", "cfgsnap-v1-" + "0" * 64),
    ],
)
def test_snapshot_tampering_is_detected(mutation):
    *_, snapshot = _snapshot()
    primitive = deepcopy(snapshot_to_primitive(snapshot))
    mutation(primitive)
    with pytest.raises(SnapshotError) as error:
        verify_execution_snapshot(primitive)
    assert error.value.code in {"SNAPSHOT_INVALID_FIELD", "SNAPSHOT_ID_MISMATCH"}


def test_snapshot_missing_fields_and_unsupported_versions_are_not_repaired():
    *_, snapshot = _snapshot()
    missing = deepcopy(snapshot_to_primitive(snapshot))
    del missing["selection"]
    with pytest.raises(SnapshotError) as error:
        verify_execution_snapshot(missing)
    assert error.value.code == "SNAPSHOT_MISSING_FIELD"
    unsupported = deepcopy(snapshot_to_primitive(snapshot))
    unsupported["snapshot_version"] = 2
    with pytest.raises(SnapshotError) as error:
        verify_execution_snapshot(unsupported)
    assert error.value.code == "SNAPSHOT_UNSUPPORTED_VERSION"


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        (
            lambda value: value["selection"].__setitem__(
                "subscription_capacity_shadow_cost", {"basis": "per_execution"}
            ),
            "SNAPSHOT_MISSING_FIELD",
        ),
        (
            lambda value: value["retry_context"]["prior_failures"].append(
                {
                    "candidate_alias": "mock_implementation",
                    "failure_kind": "timeout",
                    "candidate_invocation_number": 1,
                    "candidate_index": 0,
                }
            ),
            "SNAPSHOT_MISSING_FIELD",
        ),
        (
            lambda value: value.__setitem__("logical_role", "invented_role"),
            "SNAPSHOT_INVALID_FIELD",
        ),
        (
            lambda value: value["candidate_evaluation"][0]["reason_codes"].append(
                "invented_reason"
            ),
            "SNAPSHOT_INVALID_FIELD",
        ),
        (
            lambda value: value["availability"]["provider"].__setitem__(
                "alias", "mock_c_provider"
            ),
            "SNAPSHOT_INVALID_FIELD",
        ),
    ],
)
def test_recomputed_id_cannot_make_malformed_nested_snapshot_valid(mutation, expected_code):
    *_, snapshot = _snapshot()
    primitive = deepcopy(snapshot_to_primitive(snapshot))
    mutation(primitive)
    primitive.pop("snapshot_id")
    primitive["snapshot_id"] = "cfgsnap-v1-" + sha256_hex(
        canonical_json_bytes(primitive)
    )
    with pytest.raises(SnapshotError) as error:
        verify_execution_snapshot(primitive)
    assert error.value.code == expected_code


def test_snapshot_builder_rejects_reviewer_authored_replacements():
    _, resolved, request, selected, availability, _ = _snapshot()
    with pytest.raises(SnapshotError) as error:
        build_execution_snapshot(
            resolved,
            request,
            selected,
            availability,
            invocation_id="invoke-snapshot-test",
            created_at=CREATED_AT,
            retry_context=RetryContext({}, 1, 1),
        )
    assert error.value.code == "SNAPSHOT_INPUT_MISMATCH"


def test_legacy_metadata_is_explicitly_unresolved_and_never_redispatchable():
    result = read_execution_snapshot_metadata(
        {"provider": "old-provider", "model": "old-native-model"}
    )
    assert result.state is ExecutionSnapshotReadState.LEGACY_UNRESOLVED
    assert result.snapshot is None
    assert result.automatic_redispatch_allowed is False


def test_snapshot_work_added_no_database_migration():
    # Guards the snapshot work only: migration 0003 belongs to the provider availability tracker
    # and 0001/0002 must stay byte-for-name stable as the history this feature builds on.
    names = [path.name for path in sorted((ROOT / "migrations").glob("*.sql"))]
    assert names[:2] == ["0001_persistent_state.sql", "0002_truth_slice.sql"]
    assert names[2:] == ["0003_provider_availability.sql"]
