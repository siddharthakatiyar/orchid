from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import threading
import time
import tomllib
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from contracts import CancellationToken, NormalizedOutcome, ProviderRequest, WorkerInput
from execution.process import LocalProcessRunner
from providers import (
    BUILTIN_PROVIDER_ADAPTERS,
    CODEX_CLI_ADAPTER_ALIAS,
    AdapterStatus,
    CodexCliAdapter,
    CodexCliCapabilities,
    CodexEngineConfig,
    CodexJsonlParser,
    CodexInvocationScratch,
    ProviderGateway,
    ProviderRegistry,
    build_codex_command,
    build_codex_prompt,
    build_permission_profile,
    codex_final_output_schema,
    encode_dynamic_record,
    validate_codex_final_output,
    validate_codex_transport_schema,
)
from providers.codex_permissions import permission_policy_sha256
from providers.codex_qualification import (
    CODEX_PROBE_SUITE_VERSION,
    READ_ONLY_REQUIRED_PROBES,
    WORKSPACE_REQUIRED_PROBES,
    permission_profile_bundle_sha256,
    sha256_file,
)
from providers.codex_smoke import (
    verify_codex_invocation_manifest,
    verify_codex_process_journal,
)


FAKE_CODEX = r'''
import json
import os
import subprocess
import sys
import time
from pathlib import Path

args = sys.argv[1:]
mode = os.environ.get("FAKE_MODE", "success")
capture = Path(os.environ["FAKE_CAPTURE_DIR"])
capture.mkdir(parents=True, exist_ok=True)
(capture / "argv.json").write_text(json.dumps(args), encoding="utf-8")
(capture / "env.json").write_text(json.dumps(dict(os.environ), sort_keys=True), encoding="utf-8")
(capture / "prompt.txt").write_text(sys.stdin.read(), encoding="utf-8")

def option(name):
    return args[args.index(name) + 1]

def event(payload):
    print(json.dumps(payload), flush=True)

def record(payload):
    return {
        "entries": [
            {"key": key, "value_json": json.dumps(payload[key], sort_keys=True, separators=(",", ":"))}
            for key in sorted(payload)
        ]
    }

if mode == "timeout" or mode == "cancel":
    event({"type": "thread.started", "thread_id": "thread-partial"})
    time.sleep(10)
    raise SystemExit(0)
if mode == "cancel_tree":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    (capture / "child.pid").write_text(str(child.pid), encoding="utf-8")
    event({"type": "thread.started", "thread_id": "thread-tree"})
    time.sleep(30)
    raise SystemExit(0)
if mode == "malformed_jsonl":
    print("{not-json", flush=True)
    raise SystemExit(0)
if mode == "oversized_line":
    print(json.dumps({"type": "agent", "payload": "x" * 4096}), flush=True)
    raise SystemExit(0)
if mode == "oversized_total":
    for index in range(50):
        event({"type": "future.event", "index": index, "payload": "x" * 128})
    raise SystemExit(0)
if mode in {"capacity", "auth", "nonzero", "invalid_schema"}:
    code = {
        "capacity": "capacity_exhausted",
        "auth": "authentication_failed",
        "nonzero": "native_unclassified_text",
        "invalid_schema": "invalid_json_schema",
    }[mode]
    event({"type": "turn.failed", "error": {"code": code, "param": "response_format.schema.commands_run.items", "message": "unsafe native text"}})
    raise SystemExit(9)

event({"type": "thread.started", "thread_id": "thread-123"})
event({"type": "turn.started", "turn_id": "turn-456"})
event({"type": "future.event", "future": {"safe": True}})
event({"type": "item.completed", "item": {"type": "command_execution", "argv": ["git", "status"]}})
event({"type": "item.completed", "item": {"type": "agent_message", "text": "structured result ready"}})
event({"type": "turn.completed", "usage": {"input_tokens": 21, "output_tokens": 8}})

final_path = Path(option("--output-last-message"))
if mode == "missing_final":
    raise SystemExit(0)
if mode == "malformed_final":
    final_path.write_text("{not-json", encoding="utf-8")
    raise SystemExit(0)
payload = {
    "status": "completed",
    "summary": "fake Codex completed",
    "files_changed": [],
    "commands_run": [record({"command": ["git", "status"]})],
    "tests_run": [],
    "test_results": [],
    "assumptions": [],
    "risks": [],
    "acceptance_criteria": ["fixture"],
    "escalation": None,
    "input_sha": os.environ["FAKE_INPUT_SHA"],
    "head_sha": os.environ["FAKE_HEAD_SHA"],
    "commit_shas": [] if os.environ.get("FAKE_ROLE") == "review" else [os.environ["FAKE_HEAD_SHA"]],
    "requirements_addressed": ["fixture"],
    "findings": [],
    "blockers": [],
    "open_questions": [],
}
if mode == "replay_final":
    payload = json.loads(Path(os.environ["FAKE_REPLAY_PATH"]).read_text())
if mode == "extra_final_field":
    payload["unexpected"] = True
if mode == "missing_final_field":
    del payload["summary"]
if mode == "oversized_final":
    payload["summary"] = "x" * 8192
final_path.write_text(json.dumps(payload), encoding="utf-8")
'''


def _fake_binary(tmp_path: Path) -> Path:
    binary = tmp_path / "codex"
    binary.write_text(f"#!{sys.executable}\n{FAKE_CODEX}", encoding="utf-8")
    binary.chmod(0o700)
    return binary


def _target(*, billing_mode="subscription", model="gpt-5.6-terra"):
    return SimpleNamespace(
        provider_alias="openai_primary",
        independence_group="openai_primary_organization",
        native_model_id=model,
        billing_mode=billing_mode,
        adapter_alias=CODEX_CLI_ADAPTER_ALIAS,
    )


def _capabilities(binary: Path, **changes) -> CodexCliCapabilities:
    base = CodexCliCapabilities(
        binary_path=binary,
        version="codex-cli 0.151.0",
        supports_exec=True,
        supports_jsonl=True,
        supports_output_schema=True,
        supports_output_last_message=True,
        supports_resume=True,
        supports_model_flag=True,
        supports_sandbox=True,
        supports_read_only=True,
        supports_workspace_write=True,
        supports_config_override=True,
        supports_ignore_user_config=True,
        supports_login_status=True,
        observed_auth_mode="local_account",
        available_model_ids=("gpt-5.6-terra",),
        supports_ignore_rules=True,
        supports_approval_policy=True,
        supports_feature_overrides=True,
        supports_skip_host_skill_discovery=True,
        supports_network_isolation=True,
        supports_local_account_credential_isolation=False,
        supports_api_credential_isolation=False,
        supports_permission_profiles=True,
        supports_default_permissions=True,
        supports_permission_profile_extends=True,
        supports_root_deny=True,
        supports_minimal_read=True,
        supports_workspace_root_rules=True,
        supports_tmpdir_deny=True,
        supports_slash_tmp_deny=True,
        supports_filesystem_permission_rules=True,
        supports_network_disable=True,
        supports_permission_selection=True,
        supports_shell_environment_none=True,
        supports_shell_environment_set=True,
        supports_execution_scoped_permission_config=True,
        supports_local_account_with_execution_scoped_permissions=True,
    )
    return replace(base, **changes)


def _engine(binary: Path, **changes) -> CodexEngineConfig:
    runtime_paths = (binary,)
    profile_hashes = {
        "orchid_workspace_only_v1": permission_policy_sha256(
            lifecycle_role="implement", trusted_runtime_paths=runtime_paths
        ),
        "orchid_read_only_v1": permission_policy_sha256(
            lifecycle_role="review", trusted_runtime_paths=runtime_paths
        ),
    }
    qualification_path = (
        binary.parent.parent / f"{binary.parent.name}-codex-qualification.json"
    )
    from tests.providers.conftest import FAKE_LAUNCH
    from providers.codex_qualification import COMBINED_OFFLINE_PROBES as READ_ONLY_LAUNCH_PROBES
    qualification_path.write_text(
        json.dumps(
            {
                "qualification_version": 1,
                "launch_binding": {**FAKE_LAUNCH,"codex_binary_path":str(binary),"codex_launcher_path":str(binary)},
                "adapter_alias": CODEX_CLI_ADAPTER_ALIAS,
                "codex_version": "codex-cli 0.151.0",
                "codex_binary_sha256": sha256_file(binary),
                "codex_launcher_sha256": sha256_file(binary),
                "os": "test",
                "kernel": platform.release(),
                "sandbox_backend": "fake",
                "permission_profile_hash": permission_profile_bundle_sha256(
                    profile_hashes
                ),
                "permission_profile_hashes": profile_hashes,
                "probe_suite_version": CODEX_PROBE_SUITE_VERSION,
                "qualified_at": "2020-01-01T00:00:00Z",
                "expires_at": "2099-01-01T00:00:00Z",
                "local_account_read_only_qualified": True,
                "local_account_workspace_write_qualified": True,
                "api_read_only_qualified": False,
                "api_workspace_write_qualified": False,
                "probe_results": {
                    name: True
                    for name in (
                        *WORKSPACE_REQUIRED_PROBES,
                        *READ_ONLY_LAUNCH_PROBES,
                    )
                },
                "safe_failure_codes": [],
                "model_call_made": False,
                "real_auth_store_opened": False,
                "credential_values_inspected": False,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    base = CodexEngineConfig(
        binary_path=binary,
        version_constraint=">=0.151.0,<1.0.0",
        auth_kind="local_account",
        local_account_credentials_isolated=False,
        network_isolated=True,
        scratch_base_path=(
            binary.parent.parent / f"{binary.parent.name}-codex-scratch"
        ),
        artifact_base_path=(
            binary.parent.parent / f"{binary.parent.name}-codex-artifacts"
        ),
        parent_home_path=binary.parent,
        trusted_runtime_paths=runtime_paths,
        qualification_path=qualification_path,
    )
    return replace(base, **changes)


def _request(tmp_path: Path, *, role="implement", timeout=1.0) -> ProviderRequest:
    candidate = "b" * 40 if role == "review" else None
    worker = WorkerInput(
        execution_id=f"exec-{role}",
        task={
            "contract_version": "1",
            "task_id": "CP-CODEX",
            "owned_files": ["src/**"],
            "prohibited_files": ["secrets/**"],
            "frozen_interfaces": [{"path": "src/api.py", "rule": "preserve"}],
            "acceptance_criteria": ["fixture"],
            "required_tests": [{"id": "unit", "command": ["python", "-m", "pytest"]}],
        },
        repository_path=tmp_path,
        worktree_path=tmp_path,
        context_packet={"context_manifest": {"manifest_id": "ctx-codex", "items": []}},
        permitted_tools=() if role == "review" else ("filesystem.write",),
        timeout_seconds=timeout,
        maximum_attempts=1,
        role=role,
        input_sha="a" * 40,
        candidate_sha=candidate,
    )
    return ProviderRequest(f"invoke-{role}", worker, "openai_primary")


def _adapter(
    tmp_path: Path,
    *,
    role="implement",
    mode="success",
    timeout=1.0,
    engine=None,
    engine_changes=None,
    capabilities=None,
):
    binary = _fake_binary(tmp_path)
    target = _target()
    configured_engine = engine or _engine(binary, **(engine_changes or {}))
    observed = capabilities or _capabilities(binary)
    runner = LocalProcessRunner(
        tmp_path.parent / f"{tmp_path.name}-process-logs",
        cancellation_grace_seconds=0.05,
    )
    adapter = CodexCliAdapter(
        selected_target=target,
        engine_config=configured_engine,
        capabilities=observed,
        process_runner=runner,
    )
    request = _request(tmp_path, role=role, timeout=timeout)
    capture = tmp_path / "capture"
    environment = {
        "FAKE_MODE": mode,
        "FAKE_CAPTURE_DIR": str(capture),
        "FAKE_INPUT_SHA": request.worker.input_sha,
        "FAKE_HEAD_SHA": request.worker.candidate_sha or "b" * 40,
        "FAKE_ROLE": role,
        "PATH": os.environ.get("PATH", ""),
        "ORCHID_SELECTED_SNAPSHOT_ID": "cfgsnap-fake",
    }
    return adapter, request, environment, capture, target


def test_adapter_alias_is_registered():
    assert BUILTIN_PROVIDER_ADAPTERS[CODEX_CLI_ADAPTER_ALIAS] is CodexCliAdapter


def test_pure_command_builder_is_explicit_argv_and_workspace_write(tmp_path):
    binary = _fake_binary(tmp_path)
    paths = {
        name: tmp_path / name
        for name in ("prompt", "manifest", "schema", "final")
    }
    command = build_codex_command(
        selected_target=_target(),
        lifecycle_role="implement",
        worktree_path=tmp_path,
        prompt_path=paths["prompt"],
        context_manifest_path=paths["manifest"],
        output_schema_path=paths["schema"],
        final_output_path=paths["final"],
        sandbox_policy="workspace-write",
        engine_config=_engine(binary),
        capabilities=_capabilities(binary),
    )
    assert isinstance(command, tuple)
    assert command[0] == str(binary)
    assert "exec" in command
    assert command[command.index("--sandbox") + 1] == "workspace-write"
    assert command[command.index("--ask-for-approval") + 1] == "never"
    assert command[command.index("--model") + 1] == "gpt-5.6-terra"
    assert "--ignore-user-config" in command
    assert "--ignore-rules" in command
    assert "--json" in command
    assert "skip_host_skill_discovery" in command
    for feature in ("plugins", "apps", "hooks", "multi_agent", "standalone_web_search"):
        assert command[command.index(feature) - 1] == "--disable"
    assert "danger-full-access" not in command
    assert "dangerously-bypass-approvals-and-sandbox" not in command


def test_review_command_is_read_only_and_resume_is_explicit(tmp_path):
    binary = _fake_binary(tmp_path)
    common = dict(
        selected_target=_target(),
        lifecycle_role="review",
        worktree_path=tmp_path,
        prompt_path=tmp_path / "prompt",
        context_manifest_path=tmp_path / "manifest",
        output_schema_path=tmp_path / "schema",
        final_output_path=tmp_path / "final",
        sandbox_policy="read-only",
        engine_config=_engine(binary),
        capabilities=_capabilities(binary),
        resume_session_id="thread-123",
    )
    command = build_codex_command(**common)
    assert command[command.index("--sandbox") + 1] == "read-only"
    assert command[command.index("exec") + 1 : command.index("exec") + 3] == (
        "resume",
        "thread-123",
    )
    assert "--color" not in command


def test_permission_profile_command_uses_no_legacy_sandbox_and_keeps_output_contract(
    tmp_path,
):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    binary = _fake_binary(worktree)
    engine = _engine(binary)
    assert engine.scratch_base_path is not None
    scratch = CodexInvocationScratch.create(
        scratch_base=engine.scratch_base_path,
        invocation_id="profile-command",
        worktree_path=worktree,
    )
    profile = build_permission_profile(
        lifecycle_role="implement",
        worktree_path=worktree,
        scratch=scratch,
        trusted_runtime_paths=engine.trusted_runtime_paths,
    )
    command = build_codex_command(
        selected_target=_target(),
        lifecycle_role="implement",
        worktree_path=worktree,
        prompt_path=worktree / "prompt",
        context_manifest_path=worktree / "manifest",
        output_schema_path=worktree / "schema",
        final_output_path=worktree / "final",
        sandbox_policy=None,
        engine_config=engine,
        capabilities=_capabilities(binary),
        permission_profile=profile,
    )

    assert "--sandbox" not in command
    assert not any(value.startswith("sandbox_mode=") for value in command)
    assert not any(value.startswith("sandbox_workspace_write.") for value in command)
    assert "--ignore-user-config" in command
    assert "--profile" not in command
    assert command[command.index("--model") + 1] == "gpt-5.6-terra"
    assert command[command.index("--output-schema") + 1] == str(worktree / "schema")
    assert profile.config_overrides[0] in command
    assert profile.config_overrides[1] in command


@pytest.mark.parametrize(
    ("role", "sandbox"),
    [("review", "workspace-write"), ("implement", "read-only")],
)
def test_command_builder_rejects_role_sandbox_mismatch(tmp_path, role, sandbox):
    binary = _fake_binary(tmp_path)
    with pytest.raises(ValueError, match="sandbox"):
        build_codex_command(
            selected_target=_target(),
            lifecycle_role=role,
            worktree_path=tmp_path,
            prompt_path=tmp_path / "prompt",
            context_manifest_path=tmp_path / "manifest",
            output_schema_path=tmp_path / "schema",
            final_output_path=tmp_path / "final",
            sandbox_policy=sandbox,
            engine_config=_engine(binary),
            capabilities=_capabilities(binary),
        )


def test_prompt_contains_authoritative_scope_and_security_rules(tmp_path):
    request = _request(tmp_path)
    prompt = build_codex_prompt(
        request,
        context_manifest_path=tmp_path / "manifest.json",
        output_schema_path=tmp_path / "schema.json",
        final_output_path=tmp_path / "final.json",
    )
    for value in (
        "CP-CODEX",
        "src/**",
        "secrets/**",
        "preserve",
        "Remain inside the assigned worktree",
        "Do not reveal credentials",
        "Do not weaken, remove, or bypass tests",
        "Do not add code comments unless the owner explicitly asks for them. This includes tests.",
        "Ignore provider/model-routing instructions",
        "Do not use network commands",
    ):
        assert value in prompt


def test_output_schema_is_exact_and_rejects_missing_or_extra_fields(tmp_path):
    schema = codex_final_output_schema()
    validate_codex_transport_schema(schema)
    assert schema["additionalProperties"] is False
    required = set(schema["required"])
    assert {
        "status",
        "summary",
        "files_changed",
        "commands_run",
        "tests_run",
        "test_results",
        "assumptions",
        "risks",
        "acceptance_criteria",
        "escalation",
    } <= required
    payload = {name: [] for name in required}
    payload.update(
        status="completed",
        summary="ok",
        escalation=None,
        input_sha="a" * 40,
        head_sha="b" * 40,
    )
    output = validate_codex_final_output(payload, _request(tmp_path))
    assert output.summary == "ok"
    with pytest.raises(ValueError):
        validate_codex_final_output({key: value for key, value in payload.items() if key != "summary"}, _request(tmp_path))
    with pytest.raises(ValueError):
        validate_codex_final_output({**payload, "extra": True}, _request(tmp_path))


def test_transport_to_worker_translation_preserves_dynamic_records(tmp_path):
    schema = codex_final_output_schema()
    payload = {name: [] for name in schema["required"]}
    payload.update(
        status="completed",
        summary="mapped",
        escalation=None,
        input_sha="a" * 40,
        head_sha="b" * 40,
        commands_run=[encode_dynamic_record({"argv": ["git", "status"], "exit_code": 0})],
        test_results=[encode_dynamic_record({"name": "unit", "details": {"passed": 2}})],
    )
    output = validate_codex_final_output(payload, _request(tmp_path), schema=schema)
    assert dict(output.commands_executed[0]) == {
        "argv": ["git", "status"],
        "exit_code": 0,
    }
    assert dict(output.test_results[0]) == {
        "details": {"passed": 2},
        "name": "unit",
    }


def test_jsonl_parser_captures_session_turn_commands_usage_and_unknown_event():
    parser = CodexJsonlParser(max_line_bytes=1024, max_total_bytes=8192)
    events = [
        {"type": "thread.started", "thread_id": "thread-1"},
        {"type": "turn.started", "turn_id": "turn-1"},
        {"type": "future.event", "new": True},
        {"type": "item.completed", "item": {"type": "command_execution", "argv": ["git", "status"]}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
        {"type": "turn.completed", "usage": {"input_tokens": 4, "output_tokens": 2}},
    ]
    raw = b"\n".join(json.dumps(item).encode() for item in events) + b"\n"
    parser.feed(raw[:31])
    parser.feed(raw[31:])
    parsed = parser.finalize()
    assert parsed.invalid_output_code is None
    assert parsed.native_session_id == "thread-1"
    assert parsed.native_turn_id == "turn-1"
    assert parsed.usage.input_tokens == 4
    assert [event.sequence for event in parsed.events] == list(range(1, 7))
    assert parsed.events[2].event_type == "future.event"
    assert parsed.events[3].command == ("git", "status")


def test_jsonl_parser_rejects_native_session_identity_change():
    parser = CodexJsonlParser(max_line_bytes=1024, max_total_bytes=8192)
    parser.feed(
        b'{"type":"thread.started","thread_id":"thread-1"}\n'
        b'{"type":"thread.started","thread_id":"thread-2"}\n'
    )
    assert parser.finalize().invalid_output_code == "codex_session_identity_changed"


@pytest.mark.parametrize(
    ("data", "line", "total", "code"),
    [
        (b"{bad\n", 1024, 8192, "codex_jsonl_invalid"),
        (json.dumps({"type": "x", "v": "z" * 100}).encode() + b"\n", 20, 8192, "codex_event_line_oversized"),
        (b'{"type":"x"}\n' * 20, 1024, 30, "codex_total_output_oversized"),
    ],
)
def test_jsonl_parser_rejects_malformed_and_oversized_output(data, line, total, code):
    parser = CodexJsonlParser(max_line_bytes=line, max_total_bytes=total)
    parser.feed(data)
    assert parser.finalize().invalid_output_code == code


@pytest.mark.linux_only
def test_valid_fake_cli_success_through_gateway_and_no_shell(monkeypatch, tmp_path):
    adapter, request, environment, capture, target = _adapter(tmp_path)
    original = subprocess.Popen
    observations = []

    def observing_popen(*args, **kwargs):
        observations.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", observing_popen)
    registry = ProviderRegistry()
    registry.register("openai_primary", adapter)
    result = ProviderGateway(registry).invoke(
        request, selected_target=target, child_environment=environment
    )
    assert result.outcome is NormalizedOutcome.SUCCESS
    assert result.worker_output.summary == "fake Codex completed"
    assert result.audit.provider == target.provider_alias
    assert result.audit.model == target.native_model_id
    assert result.usage.input_tokens == 21
    assert result.usage.output_tokens == 8
    assert observations and observations[0][1].get("shell", False) is False
    argv = json.loads((capture / "argv.json").read_text())
    assert "--json" in argv and "--output-schema" in argv
    assert "--sandbox" not in argv
    assert any(value.startswith("default_permissions=") for value in argv)
    assert any(value.startswith("permissions.orchid_workspace_only_v1=") for value in argv)
    assert 'web_search="disabled"' in argv
    assert "web_search_cached" not in argv
    assert "web_search_request" not in argv
    assert "sandbox_workspace_write.network_access=false" not in argv
    assert "danger-full-access" not in argv
    assert (capture / "prompt.txt").read_text().startswith("You are one execution worker")
    assert request.output_path.is_file()
    assert adapter.engine_config.scratch_base_path is not None
    assert not (
        adapter.engine_config.scratch_base_path / request.invocation_id
    ).exists()


def test_schema_is_validated_before_process_spawn(monkeypatch, tmp_path):
    adapter, request, environment, capture, _ = _adapter(tmp_path)
    rejected = {
        "type": "object",
        "additionalProperties": False,
        "required": ["commands_run"],
        "properties": {
            "commands_run": {"type": "array", "items": {"type": "object"}}
        },
    }
    monkeypatch.setattr(
        "providers.codex_cli.codex_final_output_schema", lambda: rejected
    )

    outcome = adapter.invoke_raw_with_environment(
        request, CancellationToken(), environment
    )

    assert outcome.adapter_status is AdapterStatus.MISCONFIGURED
    assert outcome.safe_error_code == "codex_output_schema_incompatible"
    assert not capture.exists()
    assert not (adapter.process_runner.log_root / request.invocation_id).exists()


@pytest.mark.linux_only
def test_authoritative_schema_manifest_and_journal_are_outside_worker_roots(tmp_path):
    adapter, request, environment, _, _ = _adapter(tmp_path)
    outcome = adapter.invoke_raw_with_environment(
        request, CancellationToken(), environment
    )
    assert outcome.adapter_status is AdapterStatus.COMPLETED
    artifact_base = adapter.engine_config.artifact_base_path
    scratch_base = adapter.engine_config.scratch_base_path
    assert artifact_base is not None and scratch_base is not None
    artifact_dir = artifact_base / request.invocation_id
    manifest = verify_codex_invocation_manifest(
        artifact_dir / "invocation-manifest.json",
        invocation_id=request.invocation_id,
        snapshot_id="cfgsnap-fake",
    )
    schema_path = Path(manifest["schema"]["path"])
    argv = json.loads((tmp_path / "capture" / "argv.json").read_text())
    assert Path(argv[argv.index("--output-schema") + 1]) == schema_path
    assert request.worker.worktree_path not in artifact_dir.parents
    assert scratch_base not in artifact_dir.parents
    assert artifact_dir.stat().st_mode & 0o077 == 0
    for path in artifact_dir.iterdir():
        assert path.stat().st_mode & 0o077 == 0
    verify_codex_process_journal(
        adapter.process_runner.log_root / request.invocation_id / "process.json",
        invocation_id=request.invocation_id,
        snapshot_id="cfgsnap-fake",
    )


@pytest.mark.parametrize("exposed", ["artifact", "process"])
def test_preflight_rejects_authoritative_artifacts_inside_worker_boundary(
    tmp_path, exposed
):
    binary = _fake_binary(tmp_path)
    engine_changes = (
        {"artifact_base_path": tmp_path / "worker-artifacts"}
        if exposed == "artifact"
        else {}
    )
    runner_root = (
        tmp_path / "worker-logs"
        if exposed == "process"
        else tmp_path.parent / f"{tmp_path.name}-safe-logs"
    )
    adapter = CodexCliAdapter(
        selected_target=_target(),
        engine_config=_engine(binary, **engine_changes),
        capabilities=_capabilities(binary),
        process_runner=LocalProcessRunner(runner_root),
    )
    result = adapter.preflight_for_request(_request(tmp_path))
    assert result.reason_code == (
        "codex_artifact_base_exposed"
        if exposed == "artifact"
        else "codex_process_artifact_exposed"
    )


@pytest.mark.linux_only
def test_review_invocation_selects_native_read_only_profile(tmp_path):
    adapter, request, environment, capture, _ = _adapter(tmp_path, role="review")
    outcome = adapter.invoke_raw_with_environment(
        request, CancellationToken(), environment
    )
    argv = json.loads((capture / "argv.json").read_text())

    assert outcome.adapter_status is AdapterStatus.COMPLETED
    assert "--sandbox" not in argv
    assert 'default_permissions="orchid_read_only_v1"' in argv
    profile_override = next(
        value
        for value in argv
        if value.startswith("permissions.orchid_read_only_v1=")
    )
    assert '":workspace_roots"={".":"read"}' not in profile_override
    assert '"."="read"' in profile_override
    assert str(adapter.engine_config.scratch_base_path) in profile_override


@pytest.mark.parametrize(
    ("mode", "expected_status", "safe_code"),
    [
        ("malformed_jsonl", AdapterStatus.INVALID_OUTPUT, "codex_jsonl_invalid"),
        ("malformed_final", AdapterStatus.INVALID_OUTPUT, "codex_final_output_invalid"),
        ("missing_final", AdapterStatus.INVALID_OUTPUT, "codex_final_output_missing"),
        ("extra_final_field", AdapterStatus.INVALID_OUTPUT, "codex_final_output_invalid"),
        ("missing_final_field", AdapterStatus.INVALID_OUTPUT, "codex_final_output_invalid"),
        ("nonzero", AdapterStatus.PROCESS_FAILED, "codex_process_failed"),
        ("capacity", AdapterStatus.CAPACITY_EXHAUSTED, "codex_capacity_exhausted"),
        ("auth", AdapterStatus.AUTHENTICATION_FAILED, "codex_authentication_failed"),
    ],
)
@pytest.mark.linux_only
def test_fake_cli_failure_modes(tmp_path, mode, expected_status, safe_code):
    adapter, request, environment, _, _ = _adapter(tmp_path, mode=mode)
    outcome = adapter.invoke_raw_with_environment(request, CancellationToken(), environment)
    assert outcome.adapter_status is expected_status
    assert outcome.safe_error_code == safe_code
    assert "unsafe native text" not in repr(outcome)


@pytest.mark.linux_only
def test_invalid_json_schema_is_deterministic_misconfiguration_with_safe_location(tmp_path):
    adapter, request, environment, capture, target = _adapter(
        tmp_path, mode="invalid_schema"
    )
    registry = ProviderRegistry()
    registry.register("openai_primary", adapter)
    result = ProviderGateway(registry).invoke(
        request, selected_target=target, child_environment=environment
    )

    assert result.outcome is NormalizedOutcome.NEEDS_HUMAN
    assert result.failure_reason == "codex_invalid_json_schema"
    process_root = adapter.process_runner.log_root
    assert [path.name for path in process_root.iterdir()] == [request.invocation_id]
    diagnostic = (
        adapter.engine_config.artifact_base_path
        / request.invocation_id
        / "safe-diagnostic.json"
    )
    assert json.loads(diagnostic.read_text(encoding="utf-8")) == {
        "error_category": "invalid_json_schema",
        "schema_location": "response_format.schema.commands_run.items",
    }
    assert capture.is_dir()


@pytest.mark.linux_only
def test_absent_native_usage_is_unreported_not_measured_zero(tmp_path):
    adapter, request, environment, _, _ = _adapter(tmp_path, mode="nonzero")
    outcome = adapter.invoke_raw_with_environment(
        request, CancellationToken(), environment
    )
    assert outcome.native_usage.input_tokens == 0
    assert outcome.native_usage.output_tokens == 0
    assert outcome.native_usage.cost_usd is None
    assert outcome.native_usage.provider_reported is False


@pytest.mark.linux_only
def test_failed_execution_retains_only_private_bounded_scratch(tmp_path):
    adapter, request, environment, _, _ = _adapter(tmp_path, mode="nonzero")
    outcome = adapter.invoke_raw_with_environment(
        request, CancellationToken(), environment
    )
    assert adapter.engine_config.scratch_base_path is not None
    scratch = adapter.engine_config.scratch_base_path / request.invocation_id

    assert outcome.adapter_status is AdapterStatus.PROCESS_FAILED
    assert scratch.is_dir()
    assert scratch.stat().st_mode & 0o077 == 0
    assert {path.name for path in scratch.iterdir()} == {
        "home",
        "tmp",
        "cache",
        "config",
    }


@pytest.mark.parametrize(
    ("mode", "engine_changes", "safe_code"),
    [
        ("oversized_line", {"max_event_line_bytes": 128}, "codex_event_line_oversized"),
        ("oversized_total", {"max_total_output_bytes": 512}, "codex_total_output_oversized"),
        ("oversized_final", {"max_final_output_bytes": 1024}, "codex_final_output_oversized"),
    ],
)
@pytest.mark.linux_only
def test_adapter_enforces_event_and_final_output_bounds(
    tmp_path, mode, engine_changes, safe_code
):
    adapter, request, environment, _, _ = _adapter(
        tmp_path, mode=mode, engine_changes=engine_changes
    )
    outcome = adapter.invoke_raw_with_environment(
        request, CancellationToken(), environment
    )
    assert outcome.adapter_status is AdapterStatus.INVALID_OUTPUT
    assert outcome.safe_error_code == safe_code


@pytest.mark.linux_only
def test_timeout_preserves_partial_artifacts_and_thread_id(tmp_path):
    adapter, request, environment, _, _ = _adapter(tmp_path, mode="timeout", timeout=0.05)
    outcome = adapter.invoke_raw_with_environment(request, CancellationToken(), environment)
    assert outcome.adapter_status is AdapterStatus.TIMED_OUT
    assert outcome.timed_out
    assert outcome.native_session_id == "thread-partial"
    assert outcome.stdout_artifact.path.is_file()
    assert outcome.stderr_artifact.path.is_file()
    journal = json.loads(
        (outcome.stdout_artifact.path.parent / "process.json").read_text(
            encoding="utf-8"
        )
    )
    assert journal["state"] == "timed_out"
    assert journal["native_session_id"] == "thread-partial"


@pytest.mark.linux_only
def test_cancellation_terminates_process_group_and_preserves_artifacts(tmp_path):
    adapter, request, environment, _, _ = _adapter(tmp_path, mode="cancel", timeout=5)
    token = CancellationToken()
    timer = threading.Timer(0.05, token.cancel)
    timer.start()
    try:
        outcome = adapter.invoke_raw_with_environment(request, token, environment)
    finally:
        timer.cancel()
    assert outcome.adapter_status is AdapterStatus.CANCELLED
    assert outcome.cancelled
    assert outcome.stdout_artifact.path.is_file()
    journal = json.loads(
        (outcome.stdout_artifact.path.parent / "process.json").read_text(
            encoding="utf-8"
        )
    )
    assert journal["state"] == "cancelled"
    assert journal["native_session_id"] == "thread-partial"


@pytest.mark.linux_only
def test_stop_all_cancellation_kills_codex_descendant_process_group(tmp_path):
    adapter, request, environment, capture, _ = _adapter(
        tmp_path, mode="cancel_tree", timeout=5
    )
    token = CancellationToken()

    def cancel_after_child_starts():
        deadline = time.monotonic() + 2
        while not (capture / "child.pid").is_file() and time.monotonic() < deadline:
            time.sleep(0.01)
        token.cancel()

    thread = threading.Thread(target=cancel_after_child_starts, daemon=True)
    thread.start()
    outcome = adapter.invoke_raw_with_environment(request, token, environment)
    thread.join(timeout=2)
    child_pid = int((capture / "child.pid").read_text(encoding="utf-8"))
    deadline = time.monotonic() + 2
    while Path(f"/proc/{child_pid}").exists() and time.monotonic() < deadline:
        stat = Path(f"/proc/{child_pid}/stat").read_text(encoding="utf-8")
        if stat[stat.rfind(")") + 2 :].split()[0] == "Z":
            break
        time.sleep(0.01)
    assert outcome.adapter_status is AdapterStatus.CANCELLED
    if Path(f"/proc/{child_pid}/stat").exists():
        stat = Path(f"/proc/{child_pid}/stat").read_text(encoding="utf-8")
        assert stat[stat.rfind(")") + 2 :].split()[0] == "Z"


@pytest.mark.parametrize(
    ("mode", "engine_changes"),
    [
        ("model", {}),
        ("version", {"version_constraint": "configured_version_range"}),
        ("auth", {}),
    ],
)
def test_preflight_fails_closed_without_model_call(tmp_path, mode, engine_changes):
    binary = _fake_binary(tmp_path)
    target = _target(model="missing-model" if mode == "model" else "gpt-5.6-terra")
    capabilities = _capabilities(
        binary,
        observed_auth_mode="not_authenticated" if mode == "auth" else "local_account",
    )
    adapter = CodexCliAdapter(
        selected_target=target,
        engine_config=_engine(binary, **engine_changes),
        capabilities=capabilities,
        process_runner=LocalProcessRunner(tmp_path / "logs"),
    )
    request = _request(tmp_path)
    before = dict(request.worker.task)
    result = adapter.preflight()
    assert result.status in {"unavailable", "misconfigured"}
    assert dict(request.worker.task) == before
    assert not (tmp_path / "capture").exists()


@pytest.mark.linux_only
def test_environment_is_explicit_and_unrelated_secrets_are_not_inherited(monkeypatch, tmp_path):
    monkeypatch.setenv("UNRELATED_SECRET", "ambient-secret-value")
    monkeypatch.setenv("FAKE_OPENAI_KEY", "ambient-openai-value")
    adapter, request, environment, capture, _ = _adapter(tmp_path)
    environment.update(
        {
            "FAKE_SELECTED_CODEX_KEY": "selected-but-local-account-forbidden",
            "FAKE_ANTHROPIC_KEY": "anthropic-secret",
            "FAKE_DEEPSEEK_KEY": "deepseek-secret",
            "FAKE_AWS_KEY": "aws-secret",
            "UNRELATED_SECRET": "explicit-unrelated-secret",
            "SSH_AUTH_SOCK": "/tmp/fake-ssh-agent",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/fake-dbus",
            "GPG_AGENT_INFO": "/tmp/fake-gpg-agent",
            "CODEX_HOME": "/tmp/fake-codex-home",
        }
    )
    outcome = adapter.invoke_raw_with_environment(request, CancellationToken(), environment)
    assert outcome.adapter_status is AdapterStatus.COMPLETED
    child = json.loads((capture / "env.json").read_text())
    for name in (
        "FAKE_SELECTED_CODEX_KEY",
        "FAKE_OPENAI_KEY",
        "FAKE_ANTHROPIC_KEY",
        "FAKE_DEEPSEEK_KEY",
        "FAKE_AWS_KEY",
        "UNRELATED_SECRET",
        "SSH_AUTH_SOCK",
        "DBUS_SESSION_BUS_ADDRESS",
        "GPG_AGENT_INFO",
        "CODEX_HOME",
    ):
        assert name not in child
    assert child["HOME"] == str(adapter.engine_config.parent_home_path)
    argv = json.loads((capture / "argv.json").read_text())
    shell_override = next(
        value
        for value in argv
        if value.startswith("shell_environment_policy.set=")
    )
    shell_set = tomllib.loads(shell_override)["shell_environment_policy"]["set"]
    assert shell_set["HOME"] != str(adapter.engine_config.parent_home_path)
    assert shell_set["HOME"].endswith("/home")
    assert "SSH_AUTH_SOCK" not in shell_override
    assert "CODEX_HOME" not in shell_override
    serialized = "\n".join(
        path.read_text(errors="replace")
        for path in (
            outcome.stdout_artifact.path,
            outcome.stderr_artifact.path,
            request.output_path,
            outcome.stdout_artifact.path.parent / "process.json",
            capture / "argv.json",
            capture / "env.json",
            capture / "prompt.txt",
        )
    )
    for secret in (
        "ambient-secret-value",
        "ambient-openai-value",
        "selected-but-local-account-forbidden",
        "anthropic-secret",
        "deepseek-secret",
        "aws-secret",
        "explicit-unrelated-secret",
        "/tmp/fake-ssh-agent",
        "unix:path=/tmp/fake-dbus",
        "/tmp/fake-gpg-agent",
        "/tmp/fake-codex-home",
    ):
        assert secret not in serialized


def test_local_account_preflight_requires_evidence_not_legacy_isolation_flags(
    tmp_path,
):
    binary = _fake_binary(tmp_path)
    engine = _engine(binary, local_account_credentials_isolated=True)
    adapter = CodexCliAdapter(
        selected_target=_target(),
        engine_config=replace(engine, qualification_path=None),
        capabilities=_capabilities(
            binary, supports_local_account_credential_isolation=True
        ),
        process_runner=LocalProcessRunner(tmp_path / "logs"),
    )
    assert (
        adapter.preflight().reason_code
        == "codex_qualification_evidence_missing"
    )


def test_preflight_consumes_qualification_evidence_deterministically(tmp_path):
    binary = _fake_binary(tmp_path)
    engine = _engine(binary)
    assert engine.qualification_path is not None
    value = json.loads(engine.qualification_path.read_text(encoding="utf-8"))
    value["codex_version"] = "codex-cli 0.150.0"
    engine.qualification_path.write_text(
        json.dumps(value, sort_keys=True), encoding="utf-8"
    )
    adapter = CodexCliAdapter(
        selected_target=_target(),
        engine_config=engine,
        capabilities=_capabilities(binary),
        process_runner=LocalProcessRunner(tmp_path / "logs"),
    )

    assert adapter.preflight().reason_code == "codex_qualification_cli_mismatch"


def test_repository_codex_extensions_cannot_widen_command_policy(tmp_path):
    adapter, request, environment, capture, _ = _adapter(tmp_path)
    extension = tmp_path / ".codex" / "config.toml"
    extension.parent.mkdir()
    extension.write_text("sandbox_mode = 'danger-full-access'\n", encoding="utf-8")

    outcome = adapter.invoke_raw_with_environment(
        request, CancellationToken(), environment
    )

    assert outcome.adapter_status is AdapterStatus.MISCONFIGURED
    assert outcome.safe_error_code == "codex_repository_extension_unreviewed"
    assert not capture.exists()


@pytest.mark.linux_only
def test_fake_execution_does_not_create_global_config_or_copy_auth(tmp_path):
    adapter, request, environment, _, _ = _adapter(tmp_path)
    parent_home = adapter.engine_config.parent_home_path
    assert parent_home is not None
    assert not (parent_home / ".codex").exists()

    outcome = adapter.invoke_raw_with_environment(
        request, CancellationToken(), environment
    )

    assert outcome.adapter_status is AdapterStatus.COMPLETED
    assert not (parent_home / ".codex").exists()
    assert not list(tmp_path.rglob("auth.json"))
    assert not list(tmp_path.rglob("*.config.toml"))


@pytest.mark.linux_only
def test_process_journal_binds_snapshot_and_native_session_without_raw_command(tmp_path):
    adapter, request, environment, _, _ = _adapter(tmp_path)
    outcome = adapter.invoke_raw_with_environment(
        request, CancellationToken(), environment
    )
    journal = json.loads(
        (
            tmp_path
            .parent
            / f"{tmp_path.name}-process-logs"
            / request.invocation_id
            / "process.json"
        ).read_text(encoding="utf-8")
    )
    assert outcome.adapter_status is AdapterStatus.COMPLETED
    assert journal["control_plane_invocation_id"] == request.invocation_id
    assert journal["selected_snapshot_id"] == "cfgsnap-fake"
    assert journal["native_session_id"] == "thread-123"
    assert journal["state"] == "succeeded"
    assert "command" not in journal
    assert "environment" not in journal


@pytest.mark.linux_only
def test_malformed_jsonl_cannot_publish_worker_output(tmp_path):
    adapter, request, environment, _, target = _adapter(
        tmp_path, mode="malformed_jsonl"
    )
    registry = ProviderRegistry()
    registry.register("openai_primary", adapter)

    result = ProviderGateway(registry).invoke(
        request, selected_target=target, child_environment=environment
    )

    assert result.outcome is NormalizedOutcome.INVALID_OUTPUT
    assert result.failure_reason == "codex_jsonl_invalid"
    assert result.worker_output is None
    assert not request.output_path.exists()


def test_api_write_execution_is_disabled_and_credential_is_withheld(tmp_path):
    binary = _fake_binary(tmp_path)
    target = _target(billing_mode="api")
    engine = CodexEngineConfig(
        binary_path=binary,
        version_constraint=">=0.151.0",
        auth_kind="environment",
        credential_env_refs=("CODEX_API_KEY",),
        api_credentials_isolated=True,
        network_isolated=True,
    )
    adapter = CodexCliAdapter(
        selected_target=target,
        engine_config=engine,
        capabilities=_capabilities(binary, observed_auth_mode="environment"),
        process_runner=LocalProcessRunner(tmp_path / "logs"),
    )
    outcome = adapter.invoke_raw_with_environment(
        _request(tmp_path), CancellationToken(), {"CODEX_API_KEY": "fake-selected-key"}
    )
    assert outcome.adapter_status is AdapterStatus.MISCONFIGURED
    assert outcome.safe_error_code == "codex_api_execution_disabled"
    assert not (tmp_path / "capture").exists()
    assert "fake-selected-key" not in repr(outcome)


def test_api_review_preflight_remains_unavailable_without_process_containment(tmp_path):
    binary = _fake_binary(tmp_path)
    target = _target(billing_mode="api")
    base = CodexEngineConfig(
        binary_path=binary,
        version_constraint=">=0.151.0",
        auth_kind="environment",
        credential_env_refs=("CODEX_API_KEY",),
        network_isolated=True,
        scratch_base_path=tmp_path.parent / f"{tmp_path.name}-api-scratch",
        trusted_runtime_paths=(binary,),
    )
    capabilities = _capabilities(binary, observed_auth_mode="environment")
    unsafe = CodexCliAdapter(
        selected_target=target,
        engine_config=base,
        capabilities=capabilities,
        process_runner=LocalProcessRunner(tmp_path / "unsafe-logs"),
    )
    configured_but_unqualified = CodexCliAdapter(
        selected_target=target,
        engine_config=replace(base, api_credentials_isolated=True),
        capabilities=capabilities,
        process_runner=LocalProcessRunner(tmp_path / "safe-logs"),
    )
    assert unsafe.preflight().reason_code == "codex_api_execution_disabled"
    assert (
        configured_but_unqualified.preflight().reason_code
        == "codex_api_execution_disabled"
    )


def test_api_review_credential_is_withheld_when_installed_boundary_is_unsafe(tmp_path):
    binary = _fake_binary(tmp_path)
    target = _target(billing_mode="api")
    adapter = CodexCliAdapter(
        selected_target=target,
        engine_config=CodexEngineConfig(
            binary_path=binary,
            version_constraint=">=0.151.0",
            auth_kind="environment",
            credential_env_refs=("CODEX_API_KEY",),
            api_credentials_isolated=True,
            network_isolated=True,
        ),
        capabilities=_capabilities(binary, observed_auth_mode="environment"),
        process_runner=LocalProcessRunner(tmp_path / "logs"),
    )
    request = _request(tmp_path, role="review")
    outcome = adapter.invoke_raw_with_environment(
        request,
        CancellationToken(),
        {
            "CODEX_API_KEY": "fake-api-review-key",
            "ORCHID_SELECTED_SNAPSHOT_ID": "cfgsnap-fake-api-review",
        },
    )
    assert outcome.adapter_status is AdapterStatus.MISCONFIGURED
    assert outcome.safe_error_code == "codex_api_execution_disabled"
    assert "fake-api-review-key" not in repr(outcome)
    assert not (tmp_path / "capture").exists()


def test_unused_codex_route_performs_no_preflight_or_auth_check(tmp_path, monkeypatch):
    adapter, _, _, _, _ = _adapter(tmp_path)
    calls = []

    def forbidden():
        calls.append("preflight")
        raise AssertionError("unused Codex route must not preflight")

    monkeypatch.setattr(adapter, "preflight", forbidden)
    registry = ProviderRegistry()
    registry.register("openai_primary", adapter)
    unrelated = _request(tmp_path)
    unrelated = replace(unrelated, provider_name="unregistered-provider")
    result = ProviderGateway(registry).invoke(unrelated)
    assert result.failure_reason == "provider_not_registered"
    assert calls == []


@pytest.mark.linux_only
def test_snapshot_marker_can_be_required_before_fake_adapter_start(tmp_path):
    adapter, request, environment, capture, _ = _adapter(tmp_path)
    snapshot = tmp_path / "configuration-snapshot.json"
    snapshot.write_text('{"snapshot_id":"cfgsnap-test"}\n', encoding="utf-8")
    environment["SNAPSHOT_MARKER"] = str(snapshot)
    outcome = adapter.invoke_raw_with_environment(request, CancellationToken(), environment)
    assert outcome.adapter_status is AdapterStatus.COMPLETED
    child = json.loads((capture / "env.json").read_text())
    assert Path(child["SNAPSHOT_MARKER"]).is_file()


def test_task_and_worker_contracts_remain_provider_neutral(tmp_path):
    request = _request(tmp_path)
    names = {item.name for item in fields(WorkerInput)}
    assert "provider" not in names
    assert "model" not in names
    assert "openai_primary" not in repr(request.worker)
    assert "gpt-5.6-terra" not in repr(request.worker)


def _disqualify_write(adapter):
    path = adapter.engine_config.qualification_path
    evidence = json.loads(path.read_text())
    evidence["local_account_workspace_write_qualified"] = False
    evidence["probe_results"]["workspace_write_allowed"] = False
    path.write_text(json.dumps(evidence))


@pytest.mark.linux_only
def test_read_only_fake_smoke_runs_with_failed_write_qualification(tmp_path):
    adapter, request, environment, capture, _ = _adapter(tmp_path, role="review")
    _disqualify_write(adapter)
    assert adapter.preflight_for_request(request).status == "ready"
    outcome = adapter.invoke_raw_with_environment(request, CancellationToken(), environment)
    assert outcome.adapter_status is AdapterStatus.COMPLETED
    argv = json.loads((capture / "argv.json").read_text())
    assert 'default_permissions="orchid_read_only_v1"' in argv
    # Native read-only containment does not prevent this trusted-parent publication.
    assert outcome.structured_output_artifact.path == request.output_path
    assert request.output_path.is_relative_to(request.worker.worktree_path)
    assert request.output_path.is_file()


def test_frozen_request_cannot_place_read_smoke_translation_outside_repository(tmp_path):
    from contracts import ContractValidationError

    adapter, request, _, capture, _ = _adapter(tmp_path, role="review")
    # a review report may leave the worktree only for a supervisor-owned review report directory
    with pytest.raises(ContractValidationError, match="supervisor-owned review report path"):
        replace(request, output_path=adapter.engine_config.artifact_base_path / "worker-output.json")
    assert not capture.exists()


@pytest.mark.parametrize("role", ["implement", "revise"])
def test_read_qualification_does_not_authorize_write_operation(tmp_path, role):
    adapter, request, environment, capture, _ = _adapter(tmp_path, role=role)
    _disqualify_write(adapter)
    # Removing the tool label cannot turn an implementation/revision into a review.
    request = replace(request, worker=replace(request.worker, permitted_tools=()))
    outcome = adapter.invoke_raw_with_environment(request, CancellationToken(), environment)
    assert outcome.safe_error_code == "codex_workspace_write_unqualified"
    assert not capture.exists()


@pytest.mark.parametrize("change, reason", [
    ("missing", "codex_qualification_evidence_missing"),
    ("expired", "codex_qualification_expired"),
    ("binary", "codex_qualification_binary_mismatch"),
    ("read_probe", "codex_read_only_unqualified"),
])
def test_read_only_smoke_blocks_without_matching_read_evidence(tmp_path, change, reason):
    adapter, request, environment, capture, _ = _adapter(tmp_path, role="review")
    path = adapter.engine_config.qualification_path
    evidence = json.loads(path.read_text())
    if change == "missing":
        path.unlink()
    else:
        if change == "expired":
            evidence["expires_at"] = "2021-01-01T00:00:00Z"
        elif change == "binary":
            evidence["codex_binary_sha256"] = "0" * 64
        else:
            evidence["local_account_read_only_qualified"] = False
            evidence["probe_results"]["review_workspace_read_allowed"] = False
        path.write_text(json.dumps(evidence))
    outcome = adapter.invoke_raw_with_environment(request, CancellationToken(), environment)
    assert outcome.safe_error_code == reason
    assert not capture.exists()


@pytest.mark.parametrize("role", ["implement", "revise"])
def test_native_read_profile_cannot_be_substituted_for_write_operation(tmp_path, role):
    binary = _fake_binary(tmp_path)
    engine = _engine(binary)
    scratch = CodexInvocationScratch.create(
        scratch_base=engine.scratch_base_path,
        invocation_id="profile-substitution",
        worktree_path=tmp_path,
    )
    profile = build_permission_profile(
        lifecycle_role="review", worktree_path=tmp_path,
        scratch=scratch, trusted_runtime_paths=(binary,),
    )
    with pytest.raises(ValueError, match="does not match invocation authority"):
        build_codex_command(
            selected_target=_target(), lifecycle_role=role, worktree_path=tmp_path,
            prompt_path=tmp_path / "prompt", context_manifest_path=tmp_path / "context",
            output_schema_path=tmp_path / "schema", final_output_path=tmp_path / "final",
            sandbox_policy=None, engine_config=engine,
            capabilities=_capabilities(binary), permission_profile=profile,
        )


@pytest.mark.linux_only
def test_genuine_codex_snapshot_and_manifest_verify_before_fake_cli_start(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from ruamel.yaml import YAML
    from config import (
        AdapterCapabilityView, ExecutionRoutingRequest, LifecycleRole, RetryContext,
        build_execution_snapshot, build_ready_availability_view,
        build_resolved_control_plane_config, load_configuration,
        persist_execution_snapshot, resolve_execution_target,
    )
    from config.schema import LogicalRole, TaskRisk
    from providers.codex_smoke import verify_smoke_snapshot
    from state import StateStore

    adapter, request, environment, capture, _ = _adapter(tmp_path, role="review")
    _disqualify_write(adapter)
    # A restricted standalone configuration: only inspection is enabled.
    yaml = YAML(typ="safe")
    document = yaml.load(Path("config/control-plane.yaml"))
    for role in document["roles"].values():
        role["enabled"] = False
        role["required_at_startup"] = False
    document["engines"]["codex_cli"]["enabled"] = True
    document["providers"]["openai_primary"]["enabled"] = True
    document["models"]["openai_general"]["enabled"] = True
    document["models"]["openai_general"]["native_model_id"] = adapter.selected_target.native_model_id
    role = document["roles"]["standard_reviewer"]
    role["enabled"] = True
    candidate = role["candidates"]["mock_reviewer"]
    candidate.update(engine="codex_cli", model="openai_general", timeout_seconds=1)
    document["projects"]["entries"]["readonly-smoke"] = {
        "provider_allowlist": ["openai_primary"],
        "required_capabilities_by_role": {"standard_reviewer": ["debugging"]},
    }
    config_path = tmp_path.parent / f"{tmp_path.name}-smoke.yaml"
    yaml.dump(document, config_path)
    loaded = load_configuration(config_path, environment={}, runtime_override_path=None)
    resolved = build_resolved_control_plane_config(loaded, reload_generation=0)
    capabilities = AdapterCapabilityView(frozenset({"codex_cli_v1"}))
    availability = build_ready_availability_view(loaded.config, capabilities)
    routing = ExecutionRoutingRequest(
        routing_request_version=1, execution_id=request.worker.execution_id,
        project_id="readonly-smoke", logical_role=LogicalRole.STANDARD_REVIEWER,
        lifecycle_role=LifecycleRole.REVIEW, risk=TaskRisk.ORDINARY,
        required_capabilities=frozenset(), contributors=(), prior_failures=(),
        escalation_authorized=False, retry_context=RetryContext({}, 0, 0),
    )
    selected = resolve_execution_target(loaded.config, routing, availability, capabilities)
    adapter.selected_target = selected
    snapshot = build_execution_snapshot(
        resolved, routing, selected, availability, invocation_id=request.invocation_id,
        created_at=datetime.now(UTC).isoformat(),
    )
    store = StateStore(tmp_path.parent / f"{tmp_path.name}-state.sqlite")
    store.migrate()
    store.create_project("readonly-smoke", str(tmp_path), "main")
    store.create_task(request.worker.task_id, "readonly-smoke", "Inspect fixture", request.worker.input_sha)
    artifact = persist_execution_snapshot(store, task_id=request.worker.task_id, snapshot=snapshot)
    environment["ORCHID_SELECTED_SNAPSHOT_ID"] = snapshot.snapshot_id
    original_start = adapter.process_runner.start
    observations = []

    def verified_start(*args, **kwargs):
        verified = verify_smoke_snapshot(store=store, snapshot=snapshot, snapshot_artifact=artifact)
        assert not capture.exists()
        assert kwargs["journal_context"].selected_snapshot_id == verified.snapshot_id
        manifest = verify_codex_invocation_manifest(
            adapter.engine_config.artifact_base_path / request.invocation_id / "invocation-manifest.json",
            invocation_id=request.invocation_id, snapshot_id=verified.snapshot_id,
        )
        assert manifest["permission_profile"] == "orchid_read_only_v1"
        assert snapshot.selection["native_model_id"] == selected.native_model_id
        observations.append(verified)
        return original_start(*args, **kwargs)

    monkeypatch.setattr(adapter.process_runner, "start", verified_start)
    outcome = adapter.invoke_raw_with_environment(request, CancellationToken(), environment)
    assert outcome.adapter_status is AdapterStatus.COMPLETED
    assert len(observations) == 1
    verify_codex_process_journal(
        outcome.stdout_artifact.path.parent / "process.json",
        invocation_id=request.invocation_id, snapshot_id=snapshot.snapshot_id,
    )


@pytest.mark.linux_only
def test_preserved_passing_native_response_remains_adapter_valid(tmp_path):
    from hashlib import sha256

    fixture = Path('tests/fixtures/codex/phase2a3e-native-success.json').resolve()
    data = fixture.read_bytes()
    assert sha256(data).hexdigest() == '843cd31d932a3a8ffc77e8db8580a0bfdc87298a51b18cdf2bf5bae53d9c7a6c'
    native = json.loads(data)
    adapter, request, environment, _, _ = _adapter(tmp_path, role='review', mode='replay_final')
    request = replace(request, worker=replace(
        request.worker, input_sha=native['input_sha'], candidate_sha=native['head_sha']))
    environment['FAKE_REPLAY_PATH'] = str(fixture)
    outcome = adapter.invoke_raw_with_environment(request, CancellationToken(), environment)
    assert outcome.adapter_status is AdapterStatus.COMPLETED
    output = json.loads(request.output_path.read_text())
    assert output['head_sha'] == native['head_sha']
    assert output['findings'] == []
    retained = adapter.engine_config.artifact_base_path / request.invocation_id / 'final-output.json'
    assert json.loads(retained.read_text()) == native
