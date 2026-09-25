"""Codex proposal execution with qualified, explicitly scoped native activation."""
from __future__ import annotations

from .codex_launch import CODEX_PARENT_PATH

import os
import time
from dataclasses import asdict, replace
from pathlib import Path, PurePosixPath

from config import canonical_json_bytes, snapshot_to_primitive
from config.snapshot import sha256_hex
from execution.candidate import CandidateError, _inventory, read_trusted_file
from execution.process import ProcessState, ProcessExecutionError, live_process_group_members
from .codex_cli import _private_artifact_directory, _write_private as _native_write_private, build_codex_command
from .codex_permissions import CodexInvocationScratch, build_permission_profile, _toml_string, _toml_value
from .outcome import AdapterStatus, RawAdapterOutcome
from .proposal import (MAX_PROPOSAL_BYTES, PROPOSAL_OPERATION, ProposalExecutionResult,
                       evidence_file, proposal_schema, validate_proposal, verify_proposal_link)

CANDIDATE_PROFILE = "orchid_candidate_edits_v1"


def _write_private(path: Path, data: bytes) -> None:
    """Persist exact external input/claim bytes before launching a proposal."""
    _native_write_private(path, data)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def build_candidate_profile(*, source, scratch, runtime_paths):
    """Render the proposed directory-write policy, without granting qualification.

    Reuses the established minimal system reads, network and shell environment.
    No Git read roots and no unsupported regular-file write mounts are supplied.
    Admission separately rejects control files created inside this disposable root.
    """
    base = build_permission_profile(lifecycle_role="review", worktree_path=Path(source.directory),
                                    scratch=scratch, trusted_runtime_paths=runtime_paths)
    filesystem = {**base.filesystem, ":workspace_roots": {".": "write"}}
    profile = {"filesystem": filesystem, "network": dict(base.network)}
    overrides = (f'default_permissions={_toml_string(CANDIDATE_PROFILE)}',
                 f'permissions.{CANDIDATE_PROFILE}={_toml_value(profile)}', *base.config_overrides[2:])
    canonical = "\n".join(overrides) + "\n"
    result = replace(base, name=CANDIDATE_PROFILE, lifecycle_role="implement", filesystem=filesystem,
                   config_overrides=overrides, canonical_config=canonical,
                   canonical_sha256=sha256_hex(canonical.encode()),
                   policy_sha256=sha256_hex(canonical_json_bytes({
                       "version": CANDIDATE_PROFILE, "baseline_policy": base.policy_sha256,
                       "source_root": "write", "git_roots": [], "extends": None})))

    from providers.codex_permissions import bind_temp_profile
    return bind_temp_profile(result)


def build_proposal_prompt(request) -> bytes:
    task = request.inputs.task
    # Keep mandatory authority; do not expose authoritative repository locations,
    # required report paths or independent acceptance source to the model.
    assignment = {name: task[name] for name in (
        "objective", "requirements", "owned_files", "prohibited_files", "frozen_interfaces",
        "non_goals", "acceptance_criteria")}
    assignment.update(input_sha=request.source.base_sha, source_manifest_sha256=request.source.sha256,
                      read_scope=list(request.source.read_scope), omissions=list(request.source.omissions))
    text = """Propose edits to the supplied source only. This is a disposable edits-only directory
without Git metadata. Change only owned existing files; create/delete no files.
Preserve each assigned file's existing mode, including when replacing it atomically.
Do not initialize Git, run Git commands, inspect the authoritative repository, or create commits.
Do not create report, cache or control files. Return the structured candidate-proposal/v1 response
through the CLI. Orchid retains the response externally, admits actual changes, creates
the trusted commit, and runs independent verification. Do not report a future SHA or commits.
Status proposed means only that editing finished, never test acceptance, review or integration.
Orchid runs the required checks after trusted finalization. Editing-time tests are not required
unless explicitly required by the mandatory assignment; preserve any such command obligation.
Otherwise, return the structured proposal after the authorized edits.
The available Python interpreter is /usr/bin/python3; `python` is not provided on PATH.
Report only commands/tests actually run. Any authorized local check must disable bytecode/cache
output. No network, installation, or external file inspection.
Pinned input_sha and source_manifest_sha256 below are assignment facts; return them exactly.
Mandatory assignment:\n"""
    from execution.candidate_layout import load as load_layout
    if load_layout(request.inputs, request.source) is not None:
        text = text.replace('without Git metadata.', 'without an initialized Git repository.')
        text = text.replace('Mandatory assignment:\n',
            'The source payload has no initialized Git repository. The empty protected\n'
            '.agents, .codex and .git directories were created by Orchid solely as sandbox\n'
            'mount scaffolds. Do not modify, populate, remove, rename or repair them.\n'
            'They are not task output and must not be listed as your changed files.\n'
            'Mandatory assignment:\n')
    data = text.encode() + canonical_json_bytes(assignment) + b"\nSupplementary context (not authority):\n" + request.context + b"\n"
    if len(data) > MAX_PROPOSAL_BYTES:
        raise CandidateError("proposal_prompt_oversized")
    return data


def invoke_codex_proposal(adapter, request, cancellation, child_environment):
    deadline = time.monotonic() + adapter.selected_target.timeout_seconds
    inputs, source, snapshot = request.inputs, request.source, request.snapshot
    process = None
    common = None
    native_path = None
    scratch = None
    trial_reserved = False
    def failure(status, code):
        raw = (adapter._simple_raw(status, safe_error_code=code) if common is None else
               RawAdapterOutcome(status, safe_error_code=code,
                                 timed_out=status is AdapterStatus.TIMED_OUT,
                                 cancelled=status is AdapterStatus.CANCELLED, **common))
        return ProposalExecutionResult(raw, process=process, native_path=native_path)
    try:
        request.verify()
        if inputs.store.get_artifact(inputs._artifact_id(source.operation_id, "proposal-intent")) is not None:
            return failure(AdapterStatus.MISCONFIGURED, "proposal_invocation_already_attempted")
        if cancellation.cancelled:
            return failure(AdapterStatus.CANCELLED, "proposal_cancelled")
        if child_environment.get("ORCHID_SELECTED_SNAPSHOT_ID") != snapshot.snapshot_id:
            return failure(AdapterStatus.MISCONFIGURED, "proposal_snapshot_environment_mismatch")
        base = adapter.preflight()
        if base.status != "ready":
            return failure(AdapterStatus.MISCONFIGURED, base.reason_code or "proposal_preflight_failed")
        config = adapter.engine_config
        source_root = Path(source.directory)
        # All authority is outside the no-Git source and scratch. Parent metadata
        # destinations must be under the same trusted CandidateInputs authority.
        for path in (config.artifact_base_path, adapter.process_runner.log_root, config.qualification_path):
            if path is None or inputs.authority not in path.parents:
                raise CandidateError("proposal_artifact_outside_authority")
        if config.scratch_base_path is None:
            raise CandidateError("proposal_scratch_missing")
        roots = (source_root, inputs.authority, config.scratch_base_path)
        if any(a == b or a in b.parents or b in a.parents for i, a in enumerate(roots) for b in roots[i+1:]):
            raise CandidateError("proposal_topology_overlap")
        # Reject preloaded output/control content; immutable SourceView is not a
        # claim that its mutable directory still contains the original bytes.
        inventory = inputs.source_inventory(source)
        expected_directories = tuple(sorted({str(parent) for item in source.files
            for parent in PurePosixPath(item.path).parents if str(parent) != "."}))
        if inventory[0] != source.files or inventory[1] != expected_directories:
            raise CandidateError("proposal_source_changed_before_spawn")
        scratch = CodexInvocationScratch.create(scratch_base=config.scratch_base_path,
                    invocation_id=source.operation_id, worktree_path=source_root,
                    parent_tmp=config.parent_tmp_path,
                    protected_roots=tuple(p for p in (config.parent_home_path, config.parent_codex_home_path, inputs.authority)
                            if p is not None and (p == config.parent_home_path or config.parent_home_path is None
                                                  or config.parent_home_path not in p.parents)))
        profile = build_candidate_profile(source=source, scratch=scratch, runtime_paths=config.trusted_runtime_paths)
        qualified = adapter.qualify_proposal(request, profile)
        if qualified.status != "ready":
            return failure(AdapterStatus.MISCONFIGURED, qualified.reason_code or "proposal_unqualified")
        artifact_dir = _private_artifact_directory(base_path=config.artifact_base_path,
            invocation_id=source.operation_id, worktree_path=source_root, scratch_base_path=config.scratch_base_path)
        native_path = artifact_dir / "final-output.json"
        blobs = {
            "prompt.txt": build_proposal_prompt(request),
            "output-schema.json": canonical_json_bytes(proposal_schema()),
            "context.json": request.context,
            "snapshot.json": canonical_json_bytes(snapshot_to_primitive(snapshot)),
            "permission-policy.txt": profile.canonical_config.encode(),
            "launch-qualification.json": read_trusted_file(config.qualification_path, MAX_PROPOSAL_BYTES),
        }
        for name, data in blobs.items():
            _write_private(artifact_dir / name, data)
            if read_trusted_file(artifact_dir / name, MAX_PROPOSAL_BYTES) != data:
                raise CandidateError("proposal_artifact_write_mismatch")
        command = build_codex_command(selected_target=adapter.selected_target, lifecycle_role="implement",
            worktree_path=source_root, prompt_path=artifact_dir / "prompt.txt",
            context_manifest_path=artifact_dir / "context.json", output_schema_path=artifact_dir / "output-schema.json",
            final_output_path=native_path, sandbox_policy=None, engine_config=config,
            capabilities=adapter.capabilities, permission_profile=profile, proposal_mode=True)
        intent = {"version": "candidate-proposal-intent/v1", "operation": PROPOSAL_OPERATION,
            "snapshot_id": snapshot.snapshot_id, "source_sha256": source.sha256,
            "task_sha256": source.task_sha256, "selection": dict(snapshot.selection),
            "permission_profile": profile.name, "permission_policy_sha256": profile.policy_sha256,
            "permission_config_sha256": profile.canonical_sha256,
            "qualification_reference": str(config.qualification_path),
            "artifacts": {name: evidence_file(artifact_dir / name) for name in blobs},
            "final_output_path": str(native_path), "command": list(command),
            "command_sha256": adapter.process_runner._command_sha256(command),
            "source_directory": source.directory, "scratch_directory": str(scratch.root),
            "parent_path": CODEX_PARENT_PATH}
        assignment = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'assignment'))
        if assignment is not None:
            inputs.verify_record(source.operation_id, 'assignment', assignment['payload'])
            intent['assignment_sha256'] = assignment['sha256']
        if getattr(adapter.process_runner, 'managed_required', False):
            intent['managed_required'] = True
            intent['runtime_binding'] = dict(adapter.process_runner.runtime_binding)
        if request.authorization is not None:
            from .codex_trial_authorization import authorization_reference
            intent['restricted_trial_authorization'] = authorization_reference(request.authorization)
        from execution.candidate_layout import load as load_layout, sha as layout_sha
        layout = load_layout(inputs, source)
        if layout is not None:
            intent["source_layout_sha256"] = layout_sha(layout)
            qualified_layout = inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'source-layout-qualification'))
            if qualified_layout is not None:
                intent['source_layout_qualification_sha256'] = layout_sha(qualified_layout['payload'])
        inputs.persist(source.operation_id, "proposal-intent", intent)
        verify_proposal_link(inputs, source, terminal=False)
        # Revalidate selected launch evidence at the last pre-spawn boundary.
        request.verify()
        if (adapter.preflight().status != "ready" or adapter.qualify_proposal(request, profile).status != "ready"
                or read_trusted_file(config.qualification_path, MAX_PROPOSAL_BYTES) != blobs["launch-qualification.json"]):
            return failure(AdapterStatus.MISCONFIGURED, "proposal_launch_binding_changed")
        if cancellation.cancelled:
            return failure(AdapterStatus.CANCELLED, "proposal_cancelled")
        if inputs.source_inventory(source) != inventory:
            raise CandidateError("proposal_source_changed_before_spawn")
        verify_proposal_link(inputs, source, terminal=False)
        # Durable exclusive claim: crashes and replay cannot dispatch a second turn.
        _write_private(artifact_dir / "spawn-claim", b"one invocation; recovery must not redispatch\n")
        if request.authorization is not None:
            from .codex_trial_authorization import reserve_restricted_trial
            reserve_restricted_trial(adapter, request, profile, intent, artifact_dir / 'spawn-claim')
            trial_reserved = True
        if intent.get('managed_required'):
            def release():
                request.verify()
                verify_proposal_link(inputs, source, terminal=False)
                if cancellation.cancelled:
                    raise ProcessExecutionError('proposal_cancelled_before_release')
                if inputs.source_inventory(source) != inventory:
                    raise CandidateError('proposal_source_changed_before_release')
                if adapter.qualify_proposal(request, profile).status != 'ready':
                    raise CandidateError('proposal_qualification_changed_before_release')
                if request.authorization is not None:
                    from .codex_trial_authorization import authorize_managed_release
                    authorize_managed_release(request)
            adapter.process_runner.before_release = release
        remaining = deadline - time.monotonic()
        if intent.get('managed_required') and remaining < 1:
            return failure(AdapterStatus.TIMED_OUT, 'proposal_deadline_before_launch')
        process, parsed, common = adapter._execute_cli(command=command, cwd=source_root,
            timeout_seconds=remaining if intent.get('managed_required') else adapter.selected_target.timeout_seconds,
            invocation_id=source.operation_id,
            snapshot_id=snapshot.snapshot_id, prompt_path=artifact_dir / "prompt.txt",
            child_environment=child_environment, cancellation=cancellation)
        if cancellation.cancelled:
            return failure(AdapterStatus.CANCELLED, 'proposal_cancelled')
        if process.state is ProcessState.CANCELLED:
            return failure(AdapterStatus.CANCELLED, "proposal_cancelled")
        if process.state is ProcessState.TIMED_OUT:
            return failure(AdapterStatus.TIMED_OUT, "proposal_timeout")
        if process.state is not ProcessState.SUCCEEDED or process.exit_code != 0:
            status, code = adapter._failed_status(parsed.error_category)
            return failure(status, code)
        terminal_events = [event.event_type for event in parsed.events
                           if event.event_type in {"turn.completed", "turn.failed"}]
        if terminal_events != ["turn.completed"]:
            return failure(AdapterStatus.INVALID_OUTPUT, "proposal_turn_incomplete")
        if parsed.invalid_output_code:
            return failure(AdapterStatus.INVALID_OUTPUT, parsed.invalid_output_code)
        if not intent.get('managed_required') and live_process_group_members(process.pid):
            return failure(AdapterStatus.UNCERTAIN, "proposal_writer_still_active")
        verify_proposal_link(inputs, source, terminal=False)
        if intent.get('managed_required'):
            from execution.process.managed import validate_completion, digest
            from .codex_smoke import inventory_codex_runtime, scan_smoke_artifacts
            job_binding = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'managed-job-intent'))['payload']
            completion = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'managed-job-completion'))['payload']
            receipt = validate_completion(Path(job_binding['root']), operation_id=source.operation_id,
                receipt_sha256=completion['receipt_sha256'], snapshot_id=snapshot.snapshot_id,
                source_manifest_sha256=source.sha256)
            if receipt['intent_sha256'] != job_binding['intent_sha256']:
                raise CandidateError('proposal_managed_intent_changed')
            binding = intent['runtime_binding']
            from .codex_account_runtime import ACCOUNT_MODE, verify_historical
            if 'retirement_policy' in binding:
                # Transport records and source-bound native output are now durable.
                # A successful target exit alone never publishes this receipt.
                scan_before = scan_smoke_artifacts(inputs.authority)
                if scan_before['findings']:
                    raise CandidateError('proposal_postflight_failed')
                observer = adapter.process_runner.account_runtime_observer
                observer.finalize(receipt, Path(job_binding['root']))
            runtime = (verify_historical(inputs, source, binding) if binding.get('mode') == ACCOUNT_MODE else
                inventory_codex_runtime(Path(binding['root']), Path(binding['pinned_binary']),
                    binding['pinned_sha256'], runtime_binding=binding))
            scan = scan_smoke_artifacts(inputs.authority)
            inputs.persist(source.operation_id, 'proposal-postflight',
                           {'runtime': runtime, 'authority_scan': scan, 'receipt_sha256': digest(receipt)})
            if runtime['findings'] or scan['findings']:
                raise CandidateError('proposal_postflight_failed')
        data = read_trusted_file(native_path, min(config.max_final_output_bytes, MAX_PROPOSAL_BYTES))
        if intent.get('managed_required'):
            descriptor = os.open(native_path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        proposal = validate_proposal(data, source)
        if cancellation.cancelled:
            return failure(AdapterStatus.CANCELLED, 'proposal_cancelled')
        verify_proposal_link(inputs, source, terminal=False)
        result_record = {
            "snapshot_id": snapshot.snapshot_id, "source_sha256": source.sha256,
            "status": proposal.status, "native": evidence_file(native_path),
            "process_result": adapter.process_runner._result_json(process),
            "native_logs": [evidence_file(path, inputs.limits.manifest_bytes)
                            for path in (process.stdout_path, process.stderr_path)],
        }
        if intent.get('managed_required'):
            result_record['managed_evidence'] = {name: evidence_file(Path(job_binding['root']) / name)
                for name in ('completion.json', 'transport.json', 'native-session.json')}
        inputs.persist(source.operation_id, "proposal-result", result_record)
        transport = asdict(RawAdapterOutcome(AdapterStatus.COMPLETED, **common))
        for key in ('stdout_artifact', 'stderr_artifact', 'structured_output_artifact', 'diagnostic_artifact'):
            if transport[key] is not None:
                transport[key]['path'] = str(transport[key]['path'])
        inputs.persist(source.operation_id, "proposal-transport", transport)
        scratch.cleanup()
        scratch = None
        # COMPLETED denotes terminal transport only. This result never goes through
        # completed WorkerOutput classification or publication.
        return ProposalExecutionResult(RawAdapterOutcome(AdapterStatus.COMPLETED, **common),
                                       proposal, process, native_path)
    except ProcessExecutionError:
        return failure(AdapterStatus.UNCERTAIN, 'proposal_managed_transport_failed')
    except (OSError, ValueError, TypeError, KeyError):
        return failure(AdapterStatus.INVALID_OUTPUT if process is not None else AdapterStatus.MISCONFIGURED,
                       "proposal_evidence_invalid")
    finally:
        try:
            if trial_reserved:
                from .codex_trial_authorization import record_trial_disposition
                record_trial_disposition(request, process)
        finally:
            if getattr(adapter.process_runner, 'defer_reference_release', False):
                adapter.process_runner.release_reference()
