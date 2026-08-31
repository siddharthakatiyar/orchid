from __future__ import annotations

import json
from pathlib import Path


def test_installed_sandbox_qualification_is_sanitized_and_fails_closed():
    record_path = (
        Path(__file__).resolve().parents[2]
        / "docs"
        / "phase2a_codex_security_probe.json"
    )
    record = json.loads(record_path.read_text(encoding="utf-8"))
    capabilities = json.loads(
        (record_path.parent / "phase2a_codex_cli_capabilities.json").read_text(
            encoding="utf-8"
        )
    )

    assert record["probe_version"] == 1
    assert record["probe_kind"] == "non_model_installed_sandbox_helper"
    assert record["credential_values_inspected"] is False
    assert record["real_auth_store_opened"] is False
    assert record["workspace_read_allowed"] is True
    assert record["workspace_write_allowed"] is True
    assert record["read_only_workspace_write_allowed"] is False
    assert record["workspace_write_external_home_read_allowed"] is True
    assert record["workspace_write_external_home_write_allowed"] is False
    assert record["temporary_sibling_write_allowed"] is True
    assert record["inherited_fake_credential_read_allowed"] is True
    assert record["fake_auth_layout_read_allowed"] is True
    assert record["network_access_allowed"] is False
    assert record["autonomous_write_ready"] is False
    assert capabilities["supports_local_account_credential_isolation"] is False
    assert capabilities["supports_api_credential_isolation"] is False
