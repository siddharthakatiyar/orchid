from __future__ import annotations

from dataclasses import replace

import pytest

from providers.codex_smoke import CodexSmokeEvidenceError, verify_smoke_snapshot
from supervisor.demo import create_demo_fixture


def _prepared(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    service = fixture.configured_supervisor().configured_execution
    service.store.create_project("truth-slice-demo", str(fixture.repo), "main")
    service.store.create_task(
        fixture.ticket["task_id"],
        "truth-slice-demo",
        fixture.ticket["objective"],
        fixture.base_sha,
        contract=fixture.ticket,
        max_retries=fixture.ticket["max_retries"],
    )
    request = service.routing_request(
        execution_id="exec-smoke-evidence",
        project_id="truth-slice-demo",
        lifecycle_role="implement",
        risk="ordinary",
    )
    prepared = service.prepare_invocation(
        task_id=fixture.ticket["task_id"], routing_request=request
    )
    return service, prepared


def test_real_snapshot_artifact_is_persisted_and_retrieved_before_smoke(tmp_path):
    service, prepared = _prepared(tmp_path)
    verified = verify_smoke_snapshot(
        store=service.store,
        snapshot=prepared.snapshot,
        snapshot_artifact=prepared.snapshot_artifact,
    )
    assert verified.snapshot_id.startswith("cfgsnap-v1-")
    assert verified.artifact_id == verified.snapshot_id
    assert verified.invocation_id == prepared.invocation_id


def test_placeholder_only_snapshot_marker_is_rejected(tmp_path):
    service, prepared = _prepared(tmp_path)
    placeholder = replace(
        prepared.snapshot, snapshot_id="cfgsnap-phase2a1-read-smoke"
    )
    with pytest.raises(CodexSmokeEvidenceError):
        verify_smoke_snapshot(
            store=service.store,
            snapshot=placeholder,
            snapshot_artifact=prepared.snapshot_artifact,
        )
