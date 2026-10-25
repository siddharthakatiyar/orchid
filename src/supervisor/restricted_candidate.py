"""Opt-in restricted native writer through the existing candidate lifecycle.

No issuer, reviewer substitute, retry policy or production composition is installed.
The current real-review authorization contract is absent, so full live completion
is deliberately blocked. An explicit implementation-only route may reach the
ordinary candidate checks, then blocks at review.
"""
from config import RouteExhaustedDecision, contributor_identity_from_snapshot, resolve_execution_target
from execution.candidate import CandidateError
from execution.candidate_proposal import dry_run_candidate_proposal
from providers.codex_account_runtime import ACCOUNT_MODE
from providers.codex_cli import CodexCliAdapter
from providers.codex_trial_authorization import (
    attach_restricted_trial, verify_pending_selection, verify_request_authorization,
)
from supervisor.candidate_execution import OfflineCandidateExecution


def real_reviewer_readiness(service, task, implementation_snapshot):
    """Resolve independence from the persisted contributor without dispatch or account access."""
    snapshot = service.load_verified_snapshot(implementation_snapshot.snapshot_id)
    request = service.routing_request(execution_id='restricted-review-readiness',
        project_id=task['project_id'], lifecycle_role='review', risk=task['risk'],
        contributors=(contributor_identity_from_snapshot(snapshot),))
    selected = resolve_execution_target(service.resolved.config, request,
        service.availability, service.adapter_capabilities)
    if isinstance(selected, RouteExhaustedDecision):
        return {'status': 'BLOCKED', 'reason': 'independent_real_reviewer_unavailable'}
    if selected.provider_family.value == 'local_mock':
        return {'status': 'BLOCKED', 'reason': 'real_review_mock_substitution_forbidden'}
    adapter = service.composition.registry.get(selected.provider_alias)
    if not isinstance(adapter, CodexCliAdapter) or adapter.selected_target != selected:
        return {'status': 'BLOCKED', 'reason': 'independent_real_reviewer_adapter_unavailable'}
    # Existing grants bind candidate_proposal only. Never reinterpret one as review authority.
    return {'status': 'BLOCKED', 'reason': 'real_review_authorization_contract_unavailable'}


class RestrictedCandidateExecution(OfflineCandidateExecution):
    def __init__(self, root, *, operation_factory, checks, read_scope,
                 authorization=None, implementation_only=False):
        super().__init__(root, operation_factory=operation_factory, checks=checks, read_scope=read_scope)
        self.authorization = authorization
        self.implementation_only = implementation_only

    def validate_selection(self, supervisor, task, prepared, worker):
        target = prepared.selected_target
        if (worker.role != 'implement' or target.logical_role.value != 'implementation_worker'
                or target.provider_family.value != 'openai' or target.adapter_alias != 'codex_cli_v1'
                or target.engine_kind.value != 'codex_cli' or target.billing_mode.value != 'subscription'
                or target.credential_env_refs or not 0 < target.timeout_seconds <= 180):
            raise CandidateError('restricted_candidate_selection_unsupported')
        if not self.implementation_only:
            readiness = real_reviewer_readiness(supervisor.configured_execution, task, prepared.snapshot)
            if readiness['status'] != 'READY':
                raise CandidateError(readiness['reason'])
        # A supplied existing reference is checked before runtime preparation.
        # Alternatively the trusted factory returns an already-authorized operation:
        # grants bind the source and snapshot, which do not exist before preparation.
        # This route never issues a grant; validate_operation rejects missing authority.
        if self.authorization is not None:
            verify_pending_selection(self.authorization, prepared.snapshot, task['task_id'])

    def prepare_source(self, inputs, execution):
        return inputs.prepare(operation_id=execution,
            directory=inputs.authority.parent/'editable', read_scope=self.read_scope, mount_scaffolds=True)

    def validate_operation(self, operation):
        adapter = operation.adapter
        if (not isinstance(adapter, CodexCliAdapter)
                or adapter.selected_target != operation.prepared.selected_target
                or adapter.engine_config.trusted_runtime_paths != (adapter.engine_config.binary_path,)
                or getattr(adapter.process_runner, 'runtime_binding', {}).get('mode') != ACCOUNT_MODE):
            raise CandidateError('restricted_candidate_native_account_required')
        verify_request_authorization(operation.request)
        decision = dry_run_candidate_proposal(operation)
        if decision.status != 'ready':
            raise CandidateError(decision.reason_code or 'restricted_candidate_unqualified')

    def bind(self, bridge, source, operation):
        bridge.bind(source, operation.prepared.snapshot, authorization=operation.request.authorization)

    def prepare(self, supervisor, task, prepared, worker):
        factory = self.operation_factory
        def authorized_factory(*args):
            operation = factory(*args)
            return (attach_restricted_trial(operation, self.authorization)
                    if self.authorization is not None else operation)
        self.operation_factory = authorized_factory
        try:
            return super().prepare(supervisor, task, prepared, worker)
        finally:
            self.operation_factory = factory

    def invoke(self, supervisor, task, prepared, worker, token):
        if token.cancelled:
            raise CandidateError('restricted_candidate_cancelled')
        self.validate_operation(self.operations[worker.execution_id])
        return super().invoke(supervisor, task, prepared, worker, token)

    def review_evidence(self, task):
        raise CandidateError('real_review_authorization_contract_unavailable')
