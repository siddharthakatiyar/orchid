"""Configured proposal → admission → trusted candidate, outside lifecycle dispatch."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from config import AdapterCapabilityView, RouteExhaustedDecision, build_ready_availability_view
from config.schema import LogicalRole
from execution.environment import ExplicitEnvironmentCredentialSource
from execution.process import LocalProcessRunner
from execution.candidate import CandidateError
from execution.candidate_checks import run_candidate_checks
from execution.candidate_finalize import CandidateFinalizer, CommitIdentity
from providers import ProviderGateway, build_mock_composition
from providers.codex_cli import CodexCliAdapter
from providers.outcome import AdapterStatus
from providers.proposal import ProposalRequest
from supervisor.configured_execution import ConfiguredExecutionService, PreparedInvocation, selected_target_from_snapshot


@dataclass(frozen=True)
class PreparedCandidateProposal:
    request: ProposalRequest
    prepared: PreparedInvocation
    gateway: ProviderGateway
    adapter: CodexCliAdapter
    service: ConfiguredExecutionService


def prepare_candidate_proposal(*, inputs, source, resolved, engine_config, capabilities,
                               context=b'{}', process_environment=None, managed=False,
                               runtime_mode='fresh_private_v1', account_status_authority=None,
                               runtime_retirement_evidence=None, execution_id=None,
                               selected_operation=None, configured_service=None):
    """Use the genuine loader result, resolver, environment builder and persisted snapshot.

    Standalone preparation requires the existing implementation-only smoke config.
    Explicit supervisor composition may instead pass its already selected
    operation and service, preserving reviewer policy and the original snapshot.
    Real proposal dispatch still requires the existing account qualification and grant.
    """
    from providers.codex_account_runtime import ACCOUNT_MODE, FRESH_MODE
    if (runtime_mode not in (ACCOUNT_MODE, FRESH_MODE) or (runtime_mode == ACCOUNT_MODE and not managed)
            or (runtime_retirement_evidence is not None and runtime_mode != ACCOUNT_MODE)):
        raise CandidateError('proposal_runtime_mode_invalid')
    active = [(key, role) for key, role in resolved.config.roles.items() if role.enabled]
    if selected_operation is None and (len(active) != 1 or active[0][0] is not LogicalRole.IMPLEMENTATION_WORKER):
        raise CandidateError("proposal_smoke_config_required")
    role = resolved.config.roles[LogicalRole.IMPLEMENTATION_WORKER]
    if (len(role.selection.candidate_order) != 1 or role.selection.fallback_on
            or role.retries.max_invocations_per_candidate != 1
            or role.retries.max_total_invocations != 1 or role.retries.max_candidate_switches != 0
            or role.retries.retryable_failure_kinds):
        raise CandidateError("proposal_single_invocation_required")
    if selected_operation is None:
        if configured_service is not None:
            raise CandidateError('proposal_selected_operation_required')
        adapters = AdapterCapabilityView(frozenset({"codex_cli_v1"}))
        availability = build_ready_availability_view(resolved.config, adapters)
        composition = build_mock_composition(resolved, adapter_factories={}, mock_plans={})
        service = ConfiguredExecutionService(resolved=resolved, availability=availability,
            adapter_capabilities=adapters, composition=composition, store=inputs.store,
            clock=lambda: datetime.now(UTC), invocation_id_generator=lambda _: source.operation_id,
            credential_source=ExplicitEnvironmentCredentialSource(), process_environment=process_environment or {})
        routing = service.routing_request(execution_id=execution_id or f"exec-{source.operation_id}", project_id=source.project_id,
                                         lifecycle_role="implement", risk=inputs.task["risk"])
        prepared = service.prepare_invocation(task_id=source.task_id, routing_request=routing)
    else:
        service, prepared = configured_service, selected_operation
        if (not isinstance(prepared, PreparedInvocation) or service is None
                or service.store is not inputs.store or service.resolved is not resolved
                or prepared.routing_request.lifecycle_role.value != 'implement'
                or prepared.snapshot.execution_id != source.operation_id
                or prepared.snapshot.invocation_id != source.operation_id
                or prepared.snapshot.project_id != source.project_id
                or prepared.selected_target != selected_target_from_snapshot(prepared.snapshot)
                or inputs.store.get_artifact(prepared.snapshot.snapshot_id)['task_id'] != source.task_id
                or service.load_verified_snapshot(prepared.snapshot.snapshot_id) != prepared.snapshot):
            raise CandidateError('proposal_selected_operation_mismatch')
        composition = service.composition
    if (isinstance(prepared, RouteExhaustedDecision)
            or prepared.selected_target.adapter_alias != "codex_cli_v1"
            or prepared.selected_target.billing_mode.value != "subscription"
            or prepared.selected_target.credential_env_refs):
        raise CandidateError("proposal_local_codex_route_unavailable")
    engine = replace(engine_config, artifact_base_path=inputs.authority / "native",
                     scratch_base_path=Path(source.directory).parent / "scratch")
    from providers.codex_launch import REVIEWED_CODEX, qualified_offline_native
    if engine.trusted_runtime_paths == (REVIEWED_CODEX,):
        qualified_offline_native()
        parent_tmp = Path(source.directory).parent / 'parent-tmp'
        parent_tmp.mkdir(mode=0o700)
        engine = replace(engine, parent_tmp_path=parent_tmp)
    if managed:
        from execution.process.managed import digest
        from execution.process.managed_transport import ManagedProcessRunner
        from providers.codex_smoke import prepare_codex_runtime
        from providers.codex_qualification import sha256_file
        if engine.parent_codex_home_path is None:
            raise CandidateError('proposal_private_runtime_missing')
        runtime = engine.parent_codex_home_path
        roots = (Path(source.directory), inputs.authority, engine.scratch_base_path)
        if any(runtime == root or runtime in root.parents or root in runtime.parents for root in roots):
            raise CandidateError('proposal_runtime_topology_overlap')
        observer = None
        if runtime_mode == ACCOUNT_MODE:
            from providers.codex_account_runtime import prepare_account_runtime, AccountRuntimeObserver
            if account_status_authority is None or engine.parent_home_path is None:
                raise CandidateError('proposal_account_status_missing')
            binding = prepare_account_runtime(home=engine.parent_home_path, account=runtime,
                native=engine.trusted_runtime_paths[0], native_sha256=sha256_file(engine.trusted_runtime_paths[0]),
                status_authority=account_status_authority, operation_id=source.operation_id,
                snapshot_id=prepared.snapshot.snapshot_id, source_sha256=source.sha256,
                source=source.directory, scratch=engine.scratch_base_path, authority=inputs.authority,
                retirement_evidence=runtime_retirement_evidence, parent_tmp=engine.parent_tmp_path)
            observer = AccountRuntimeObserver(binding,
                lambda name, value: inputs.persist(source.operation_id, name, value), inputs=inputs, source=source)
        else:
            binding = prepare_codex_runtime(runtime, engine.trusted_runtime_paths[0],
                                            sha256_file(engine.trusted_runtime_paths[0]))
        inputs.persist(source.operation_id, 'native-runtime-binding', binding)
        def bind(intent, root):
            if observer is not None:
                from providers.codex_account_runtime import validate_job_binding
                validate_job_binding(binding, intent)
            inputs.persist(source.operation_id, 'managed-job-intent',
                           {'root': str(root), 'intent_sha256': digest(intent)})
            from providers.codex_trial_authorization import bind_managed_reservation
            bind_managed_reservation(inputs, source, intent, root)
        def complete(receipt, root):
            inputs.persist(source.operation_id, 'managed-job-completion',
                           {'receipt_sha256': digest(receipt)})
            if observer is not None and ('retirement_policy' not in binding or receipt['outcome'] != 'succeeded'):
                observer.finalize(receipt, root)
        runner = ManagedProcessRunner(inputs.authority / 'proposal-process',
            source_manifest_sha256=source.sha256, on_intent=bind, on_completion=complete,
            defer_reference_release=True, on_observation=observer)
        runner.runtime_binding = binding
        runner.account_runtime_observer = observer
    else:
        runner = LocalProcessRunner(inputs.authority / "proposal-process", cancellation_grace_seconds=.2)
    adapter = CodexCliAdapter(selected_target=prepared.selected_target, engine_config=engine,
                             capabilities=capabilities, process_runner=runner)
    composition.registry.register(prepared.selected_target.provider_alias, adapter)
    request = ProposalRequest(inputs, source, prepared.snapshot, context)
    request.verify()
    return PreparedCandidateProposal(request, prepared, composition.gateway, adapter, service)


def dry_run_candidate_proposal(operation):
    """Evaluate the actual public native/fixture gate without consuming a claim."""
    from providers.codex_permissions import CodexInvocationScratch
    from providers.codex_proposal import build_candidate_profile
    config = operation.adapter.engine_config
    scratch = CodexInvocationScratch.create(scratch_base=config.scratch_base_path.parent / 'qualification-scratch',
        invocation_id='dry-run', worktree_path=Path(operation.request.source.directory),
        parent_tmp=config.parent_tmp_path,
        protected_roots=tuple(p for p in (config.parent_home_path, config.parent_codex_home_path, operation.request.inputs.authority)
                            if p is not None and (p == config.parent_home_path or config.parent_home_path is None
                                                  or config.parent_home_path not in p.parents)))
    try:
        profile = build_candidate_profile(source=operation.request.source, scratch=scratch,
                                           runtime_paths=config.trusted_runtime_paths)
        return operation.gateway.qualify_proposal(operation.request, profile,
                                                  selected_target=operation.prepared.selected_target)
    finally:
        scratch.cleanup()


def run_candidate_proposal(operation, *, checks, check_runner=None, cancellation=None):
    """At most one generation; a failed or uncertain proposal never reaches capture."""
    request, prepared = operation.request, operation.prepared
    inputs, source = request.inputs, request.source
    if inputs.store.get_artifact(inputs._artifact_id(source.operation_id, "proposal-intent")) is not None:
        return {"status": "invocation_already_attempted"}
    environment = prepared.child_environment
    if request.authorization is not None:
        # Supervisor metadata belongs to the immutable snapshot/managed intent,
        # not the strictly bounded native account environment. Keep that lower
        # allowlist unchanged and remove only these two controller-local fields.
        environment = {name: value for name, value in environment.items()
                       if name not in {'ORCHID_EXECUTION_ID', 'ORCHID_INVOCATION_ROLE'}}
    outcome = operation.gateway.invoke_proposal(request, cancellation, selected_target=prepared.selected_target,
                                                child_environment=environment)
    if (outcome.raw.adapter_status is not AdapterStatus.COMPLETED or outcome.proposal is None
            or outcome.proposal.status != "proposed" or outcome.process is None):
        if inputs.store.get_artifact(inputs._artifact_id(source.operation_id, "proposal-rejection")) is None:
            inputs.persist(source.operation_id, "proposal-rejection", {
                "status": outcome.raw.adapter_status.value,
                "reason": outcome.raw.safe_error_code or "proposal_not_proposed",
                "snapshot_id": request.snapshot.snapshot_id, "source_sha256": source.sha256})
        return {"status": "proposal_rejected", "outcome": outcome}
    capture = inputs.capture(source, outcome.process, claimed_changes=outcome.proposal.files_changed)
    admission = inputs.admit(source, capture)
    if not admission.accepted:
        return {"status": "admission_rejected", "outcome": outcome, "capture": capture, "admission": admission}
    finalizer = CandidateFinalizer(inputs)
    receipt = finalizer.finalize(source, capture, admission, candidate_ref=finalizer.candidate_ref(source.operation_id),
        expected_old_sha=None,
        author=CommitIdentity("Orchid Candidate", "orchid-candidate@example.invalid", 1788134400),
        committer=CommitIdentity("Orchid Finalizer", "orchid-finalizer@example.invalid", 1788134401))
    verification = finalizer.verify(source, capture, admission, receipt)
    tests = run_candidate_checks(finalizer, source, capture, admission, receipt,
                                  directory=Path(source.directory).parent / "tested", checks=checks, runner=check_runner)
    return {"status": "candidate_produced", "outcome": outcome, "capture": capture, "admission": admission,
            "receipt": receipt, "verification": verification, "tests": tests,
            "candidate_accepted": verification.verified and tests.tests_passed}
