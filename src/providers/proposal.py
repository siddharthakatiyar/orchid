"""Versioned edits-only proposal boundary. No WorkerOutput or commit authority."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import canonical_json_bytes, load_persisted_execution_snapshot, snapshot_to_primitive
from config.snapshot import ExecutionConfigurationSnapshot, sha256_hex
from execution.candidate import CandidateError, CandidateInputs, SourceView, read_trusted_file, source_path
from execution.process import ProcessResult
from .codex_schema import validate_codex_transport_response, validate_codex_transport_schema
from .outcome import RawAdapterOutcome

PROPOSAL_VERSION = "candidate-proposal/v1"
PROPOSAL_OPERATION = "candidate_edits"
MAX_PROPOSAL_BYTES = 65536
MAX_CONTEXT_BYTES = 32768


def proposal_schema() -> dict:
    text = {"type": "string", "maxLength": 4096}
    claim = {"type": "object", "additionalProperties": False,
             "properties": {"command": {**text, "minLength": 1},
                            "exit_code": {"type": ["integer", "null"]}},
             "required": ["command", "exit_code"]}
    properties = {
        "proposal_version": {"type": "string", "enum": [PROPOSAL_VERSION], "maxLength": 32},
        "status": {"type": "string", "enum": ["proposed", "blocked", "failed"], "maxLength": 8},
        "input_sha": {"type": "string", "minLength": 40, "maxLength": 64},
        "source_manifest_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
        "summary": {**text, "minLength": 1},
        "files_changed": {"type": "array", "maxItems": 256,
                          "items": {"type": "string", "minLength": 1, "maxLength": 512}},
        "commands_run": {"type": "array", "maxItems": 32, "items": claim},
        "tests_run": {"type": "array", "maxItems": 32, "items": claim},
        "risks": {"type": "array", "maxItems": 32, "items": text},
        "blocking_reason": {"type": ["string", "null"], "minLength": 1, "maxLength": 4096},
    }
    schema = {"type": "object", "additionalProperties": False,
              "properties": properties, "required": list(properties)}
    validate_codex_transport_schema(schema)
    return schema


def strict_json(data: bytes) -> Any:
    if len(data) > MAX_PROPOSAL_BYTES:
        raise ValueError("proposal_response_oversized")
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("proposal_duplicate_key")
            result[key] = value
        return result
    def constant(value):
        raise ValueError("proposal_nonfinite_json")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    except RecursionError:
        raise ValueError("proposal_response_too_deep") from None


@dataclass(frozen=True)
class CommandClaim:
    command: str
    exit_code: int | None


@dataclass(frozen=True)
class CandidateProposal:
    proposal_version: str
    status: str
    input_sha: str
    source_manifest_sha256: str
    summary: str
    files_changed: tuple[str, ...]
    commands_run: tuple[CommandClaim, ...]
    tests_run: tuple[CommandClaim, ...]
    risks: tuple[str, ...]
    blocking_reason: str | None


def validate_proposal(data: bytes, source: SourceView) -> CandidateProposal:
    payload = strict_json(data)
    validate_codex_transport_response(payload, proposal_schema())
    if payload["input_sha"] != source.base_sha or payload["source_manifest_sha256"] != source.sha256:
        raise ValueError("proposal_source_identity_mismatch")
    if (payload["status"] == "proposed") != (payload["blocking_reason"] is None):
        raise ValueError("proposal_disposition_inconsistent")
    paths = payload["files_changed"]
    if len(paths) != len(set(paths)):
        raise ValueError("proposal_duplicate_changes")
    for name in paths:
        source_path(name, source.limits)
    return CandidateProposal(**{**payload, "files_changed": tuple(paths), "risks": tuple(payload["risks"]),
        "commands_run": tuple(CommandClaim(**item) for item in payload["commands_run"]),
        "tests_run": tuple(CommandClaim(**item) for item in payload["tests_run"])})


@dataclass(frozen=True)
class ProposalRequest:
    inputs: CandidateInputs
    source: SourceView
    snapshot: ExecutionConfigurationSnapshot
    context: bytes = b'{}'
    # Trusted controller context. Never serialized into the worker prompt/schema.
    authorization: object | None = None

    def verify(self) -> None:
        self.inputs.verify_source(self.source)
        persisted = load_persisted_execution_snapshot(self.inputs.store, self.snapshot.snapshot_id)
        if self.inputs.store.get_artifact(self.snapshot.snapshot_id)["task_id"] != self.source.task_id:
            raise CandidateError("proposal_snapshot_task_mismatch")
        if snapshot_to_primitive(persisted) != snapshot_to_primitive(self.snapshot):
            raise CandidateError("proposal_snapshot_changed")
        if (self.snapshot.invocation_id != self.source.operation_id
                or self.snapshot.project_id != self.source.project_id
                or self.snapshot.logical_role != "implementation_worker"
                or self.snapshot.lifecycle_role != "implement"):
            raise CandidateError("proposal_assignment_identity_mismatch")
        if len(self.context) > MAX_CONTEXT_BYTES or not isinstance(strict_json(self.context), dict):
            raise CandidateError("proposal_context_invalid")
        assignment = self.inputs.store.get_artifact(self.inputs._artifact_id(self.source.operation_id, 'assignment'))
        if assignment is not None:
            from execution.candidate_completion import assignment_owner
            value = assignment['payload']
            self.inputs.verify_record(self.source.operation_id, 'assignment', value)
            if (value['snapshot_id'] != self.snapshot.snapshot_id
                    or value['execution_id'] != self.snapshot.execution_id
                    or value['source_sha256'] != self.source.sha256):
                raise CandidateError('proposal_recorded_assignment_mismatch')
            assignment_owner(self.inputs, value)
        if self.authorization is not None:
            from .codex_trial_authorization import verify_request_authorization
            verify_request_authorization(self)


@dataclass(frozen=True)
class ProposalExecutionResult:
    raw: RawAdapterOutcome
    proposal: CandidateProposal | None = None
    process: ProcessResult | None = None
    native_path: Path | None = None


def evidence_file(path: Path, limit: int = MAX_PROPOSAL_BYTES) -> dict:
    data = read_trusted_file(path, limit)
    return {"path": str(path), "sha256": sha256_hex(data), "byte_count": len(data)}


def verify_proposal_link(inputs: CandidateInputs, source: SourceView, *, terminal: bool = True) -> str:
    """Verify the separate immutable source and genuine snapshot links on every capture use."""
    return _verify_proposal_link(inputs, source, terminal=terminal)


def _verify_proposal_link(inputs, source, *, terminal=True, blocked_failure=False):
    # Only terminal-failure recovery may inspect a blocked proposal. The public
    # capture/admission verifier always requires a proposed, unrejected result.
    inputs.verify_source(source)
    if not blocked_failure and inputs.store.get_artifact(inputs._artifact_id(source.operation_id, "proposal-rejection")) is not None:
        raise CandidateError("proposal_operation_rejected")
    artifact = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, "proposal-intent"))
    if artifact is None:
        raise CandidateError("proposal_intent_missing")
    intent = artifact["payload"]
    inputs.verify_record(source.operation_id, "proposal-intent", intent)
    if "source_layout_sha256" in intent:
        from execution.candidate_layout import load, sha
        if sha(load(inputs, source, required=True)) != intent["source_layout_sha256"]:
            raise CandidateError("proposal_source_layout_mismatch")
        if 'source_layout_qualification_sha256' in intent:
            from execution.candidate_layout import verify_native_proof
            artifact = inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'source-layout-qualification'))
            if artifact is None:
                raise CandidateError('candidate_layout_qualification_missing')
            value = artifact['payload']
            inputs.verify_record(source.operation_id,'source-layout-qualification',value)
            if sha(value) != intent['source_layout_qualification_sha256']:
                raise CandidateError('candidate_layout_qualification_changed')
            verify_native_proof(value,load(inputs,source,required=True),current=False)
    from .codex_trial_authorization import verify_authorization_link
    verify_authorization_link(inputs, source, intent, terminal=terminal)
    snapshot = load_persisted_execution_snapshot(inputs.store, intent["snapshot_id"])
    if inputs.store.get_artifact(snapshot.snapshot_id)["task_id"] != source.task_id:
        raise CandidateError("proposal_snapshot_task_mismatch")
    if (intent["version"] != "candidate-proposal-intent/v1"
            or intent["operation"] != PROPOSAL_OPERATION
            or intent["source_sha256"] != source.sha256 or intent["task_sha256"] != source.task_sha256
            or snapshot.invocation_id != source.operation_id or snapshot.project_id != source.project_id
            or snapshot.logical_role != "implementation_worker" or snapshot.lifecycle_role != "implement"
            or canonical_json_bytes(snapshot.selection) != canonical_json_bytes(intent["selection"])):
        raise CandidateError("proposal_intent_identity_mismatch")
    for item in intent["artifacts"].values():
        path = Path(item["path"])
        if inputs.authority not in path.parents or evidence_file(path) != item:
            raise CandidateError("proposal_artifact_changed")
    from .codex_account_runtime import ACCOUNT_MODE, validate_live, verify_historical
    runtime_record = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'native-runtime-binding'))
    if intent.get('managed_required') and runtime_record is None:
        raise CandidateError('proposal_runtime_binding_missing')
    if runtime_record is not None:
        binding = runtime_record['payload']
        inputs.verify_record(source.operation_id, 'native-runtime-binding', binding)
        if not intent.get('managed_required') or intent.get('runtime_binding') != binding:
            raise CandidateError('proposal_runtime_mode_or_marker_changed')
        if binding.get('mode') == ACCOUNT_MODE:
            if (binding['operation_id'] != source.operation_id or binding['snapshot_id'] != snapshot.snapshot_id
                    or binding['source_sha256'] != source.sha256
                    or binding['topology']['source'] != source.directory
                    or binding['topology']['authority'] != str(inputs.authority)
                    or Path(intent['scratch_directory']).parent != Path(binding['topology']['scratch'])):
                raise CandidateError('proposal_account_invocation_changed')
            if terminal:
                verify_historical(inputs, source, binding)
            else:
                validate_live(binding)
    if terminal:
        if intent.get('managed_required'):
            from .codex_smoke import inventory_codex_runtime
            binding = intent['runtime_binding']
            record = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'native-runtime-binding'))
            if record is None or record['payload'] != binding:
                raise CandidateError('proposal_runtime_binding_missing')
            inputs.verify_record(source.operation_id, 'native-runtime-binding', binding)
            runtime = (verify_historical(inputs, source, binding) if binding.get('mode') == ACCOUNT_MODE else
                inventory_codex_runtime(Path(binding['root']), Path(binding['pinned_binary']),
                    binding['pinned_sha256'], runtime_binding=binding))
            postflight = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'proposal-postflight'))
            if postflight is None:
                raise CandidateError('proposal_postflight_missing')
            observed = postflight['payload']
            inputs.verify_record(source.operation_id, 'proposal-postflight', observed)
            if runtime != observed['runtime'] or runtime['findings'] or observed['authority_scan']['findings']:
                raise CandidateError('proposal_postflight_invalid')
        artifact = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, "proposal-result"))
        if artifact is None:
            raise CandidateError("proposal_result_missing")
        result = artifact["payload"]
        inputs.verify_record(source.operation_id, "proposal-result", result)
        if intent.get('managed_required'):
            managed = result['managed_evidence']
            if set(managed) != {'completion.json', 'transport.json', 'native-session.json'}:
                raise CandidateError('proposal_managed_result_incomplete')
            for item in managed.values():
                if inputs.authority not in Path(item['path']).parents or evidence_file(Path(item['path'])) != item:
                    raise CandidateError('proposal_managed_result_changed')
        for item in result["native_logs"]:
            if evidence_file(Path(item["path"]), inputs.limits.manifest_bytes) != item:
                raise CandidateError("proposal_native_log_changed")
        native = result["native"]
        if (result["status"] != ("blocked" if blocked_failure else "proposed") or result["snapshot_id"] != snapshot.snapshot_id
                or result["source_sha256"] != source.sha256
                or native["path"] != intent["final_output_path"]
                or evidence_file(Path(native["path"])) != native):
            raise CandidateError("proposal_result_invalid")
        if validate_proposal(read_trusted_file(Path(native["path"]), MAX_PROPOSAL_BYTES), source).status != ("blocked" if blocked_failure else "proposed"):
            raise CandidateError("proposal_result_invalid")
    return snapshot.snapshot_id
