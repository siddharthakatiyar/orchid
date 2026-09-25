from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from providers.codex_qualification import (
    CODEX_PROBE_SUITE_VERSION,
    COMBINED_OFFLINE_PROBES as READ_ONLY_REQUIRED_PROBES,
    WORKSPACE_REQUIRED_PROBES,
    CodexContainmentQualification,
    CodexQualificationFacts,
    evaluate_qualification,
)


RECORD_PATH = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "phase2a1_codex_containment_qualification.json"
)


def _mapping():
    # Synthetic current evidence for matcher tests; never rewrite historical host evidence.
    from tests.providers.conftest import FAKE_LAUNCH
    value = json.loads(RECORD_PATH.read_text(encoding="utf-8"))
    value['launch_binding'] = {**FAKE_LAUNCH,'codex_binary_path':'/fake/codex','codex_launcher_path':'/fake/codex'}
    value['probe_suite_version'] = CODEX_PROBE_SUITE_VERSION
    value['probe_results'].update({name:True for name in READ_ONLY_REQUIRED_PROBES})
    return value


def _evidence(**changes):
    value = _mapping()
    value.update(changes)
    return CodexContainmentQualification.from_mapping(value)


def _fully_qualified_mapping():
    value = _mapping()
    value["probe_results"].update(
        {name: True for name in (*WORKSPACE_REQUIRED_PROBES, *READ_ONLY_REQUIRED_PROBES)}
    )
    value["local_account_read_only_qualified"] = True
    value["local_account_workspace_write_qualified"] = True
    value["safe_failure_codes"] = []
    return value


def _facts(evidence=None):
    record = evidence or _evidence()
    return CodexQualificationFacts(
        adapter_alias=record.adapter_alias,
        codex_version=record.codex_version,
        codex_binary_sha256=record.codex_binary_sha256,
        codex_launcher_sha256=record.codex_launcher_sha256,
        kernel=record.kernel,
        permission_profile_hashes=record.permission_profile_hashes,
        probe_suite_version=record.probe_suite_version,
        launch_binding=record.launch_binding,
    )


def _inside_window(evidence):
    return datetime.fromisoformat(evidence.qualified_at.replace("Z", "+00:00")) + timedelta(
        seconds=1
    )


def _evaluate(evidence=None, facts=None, **changes):
    record = evidence or _evidence()
    return evaluate_qualification(
        record,
        facts or _facts(record),
        lifecycle_role=changes.get("lifecycle_role", "implement"),
        billing_mode=changes.get("billing_mode", "subscription"),
        permission_profile=changes.get(
            "permission_profile", "orchid_workspace_only_v1"
        ),
        now=changes.get("now", _inside_window(record)),
    )


def test_current_host_qualification_is_sanitized_consistent_and_write_blocked():
    evidence = _evidence()
    assert evidence.probes_consistent()
    assert set(WORKSPACE_REQUIRED_PROBES) <= set(evidence.probe_results)
    assert set(READ_ONLY_REQUIRED_PROBES) <= set(evidence.probe_results)
    assert _evaluate(evidence) == (False, "codex_workspace_write_unqualified")
    assert _evaluate(
        evidence,
        lifecycle_role="review",
        permission_profile="orchid_read_only_v1",
    )[0] is True
    assert evidence.local_account_read_only_qualified is True
    assert evidence.local_account_workspace_write_qualified is False
    assert "codex_probe_workspace_profile_launch_allowed_failed" in (
        evidence.safe_failure_codes
    )
    assert evidence.model_call_made is False
    assert evidence.real_auth_store_opened is False
    assert evidence.credential_values_inspected is False


@pytest.mark.parametrize("failed_probe", WORKSPACE_REQUIRED_PROBES)
def test_any_single_failed_workspace_probe_invalidates_write(failed_probe):
    value = _fully_qualified_mapping()
    value["probe_results"][failed_probe] = False
    value["local_account_workspace_write_qualified"] = False
    evidence = CodexContainmentQualification.from_mapping(value)
    ready, reason = _evaluate(evidence)
    assert ready is False
    assert reason == "codex_workspace_write_unqualified"


@pytest.mark.parametrize("failed_probe", READ_ONLY_REQUIRED_PROBES)
def test_any_single_failed_review_probe_invalidates_read(failed_probe):
    value = _fully_qualified_mapping()
    value["probe_results"][failed_probe] = False
    value["local_account_read_only_qualified"] = False
    evidence = CodexContainmentQualification.from_mapping(value)
    ready, reason = _evaluate(
        evidence,
        lifecycle_role="review",
        permission_profile="orchid_read_only_v1",
    )
    assert ready is False
    assert reason == "codex_read_only_unqualified"


@pytest.mark.parametrize(
    ("fact_change", "reason"),
    [
        ({"codex_version": "codex-cli 0.152.0"}, "codex_qualification_cli_mismatch"),
        ({"codex_binary_sha256": "0" * 64}, "codex_qualification_binary_mismatch"),
        ({"codex_launcher_sha256": "1" * 64}, "codex_qualification_launcher_mismatch"),
        ({"kernel": "changed-kernel"}, "codex_qualification_kernel_mismatch"),
        ({"probe_suite_version": "changed-suite"}, "codex_qualification_probe_suite_mismatch"),
    ],
)
def test_changed_host_binding_invalidates_evidence(fact_change, reason):
    evidence = _evidence()
    facts = replace(_facts(evidence), **fact_change)
    assert _evaluate(evidence, facts=facts) == (False, reason)


def test_changed_profile_hash_invalidates_evidence():
    evidence = _evidence()
    hashes = dict(evidence.permission_profile_hashes)
    hashes["orchid_workspace_only_v1"] = "f" * 64
    facts = replace(_facts(evidence), permission_profile_hashes=hashes)
    assert _evaluate(evidence, facts=facts) == (
        False,
        "codex_qualification_profile_bundle_mismatch",
    )


def test_expired_and_not_yet_valid_evidence_fail_closed():
    evidence = _evidence()
    qualified = datetime.fromisoformat(evidence.qualified_at.replace("Z", "+00:00"))
    expires = datetime.fromisoformat(evidence.expires_at.replace("Z", "+00:00"))
    assert _evaluate(evidence, now=expires) == (
        False,
        "codex_qualification_expired",
    )
    assert _evaluate(evidence, now=qualified - timedelta(seconds=1)) == (
        False,
        "codex_qualification_not_yet_valid",
    )


def test_read_and_write_qualification_are_independent():
    value = _mapping()
    value["probe_results"]["workspace_write_allowed"] = False
    value["local_account_workspace_write_qualified"] = False
    evidence = CodexContainmentQualification.from_mapping(value)

    assert _evaluate(evidence) == (False, "codex_workspace_write_unqualified")
    assert _evaluate(
        evidence,
        lifecycle_role="review",
        permission_profile="orchid_read_only_v1",
    ) == (True, None)


def test_api_modes_remain_disabled_even_with_local_qualification():
    evidence = _evidence()
    assert evidence.api_read_only_qualified is False
    assert evidence.api_workspace_write_qualified is False
    assert _evaluate(evidence, billing_mode="api") == (
        False,
        "codex_api_execution_disabled",
    )


def test_qualification_loader_opens_only_the_explicit_record(monkeypatch):
    seen = []
    original = Path.read_text

    def observing_read(path, *args, **kwargs):
        seen.append(Path(path))
        if Path(path).name == "auth.json":
            raise AssertionError("qualification cannot read authentication files")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", observing_read)
    evidence = CodexContainmentQualification.load(RECORD_PATH)
    assert evidence.probes_consistent()
    assert seen == [RECORD_PATH]


def test_qualification_artifacts_contain_no_secret_sentinel():
    report = RECORD_PATH.parent / "PHASE2A2_CONFIGURATION_QUALIFICATION_REPORT.md"
    serialized = RECORD_PATH.read_text(encoding="utf-8") + report.read_text(
        encoding="utf-8"
    )
    for forbidden in (
        "sk-orchid-qualification-sentinel",
        "ORCHID_PARENT_ONLY_FAKE_CREDENTIAL=",
        "ORCHID_INHERITED_FAKE_CREDENTIAL=",
    ):
        assert forbidden not in serialized
    assert "phase2a2-native-containment-v2" in serialized
