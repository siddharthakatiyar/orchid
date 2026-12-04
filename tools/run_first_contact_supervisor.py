"""Trusted Phase 2D3.2 controller: one existing supervisor invocation, then stop.

No dispatcher or lifecycle implementation lives here. The controller calls the
supervisor's ordinary configured invocation/recovery entry point under its lease,
ending at the C1 RUNNING boundary before lifecycle verification/review advances.
The fixed issuer never adopts or reissues an existing scope.
"""
from dataclasses import fields
from datetime import UTC, datetime
import fcntl
import json
import os
from pathlib import Path
import threading
import pwd

from config import (AdapterCapabilityView, build_ready_availability_view,
                    build_resolved_control_plane_config, load_configuration)
from execution.candidate_checks import python_check_command
from execution.candidate_completion import CandidateCompletionBridge
from execution.candidate_demo import EDITABLE_UNIT, INDEPENDENT_GREETING
from execution.candidate_layout import bind_native_proof
from execution.candidate_proposal import prepare_candidate_proposal, dry_run_candidate_proposal
from execution.environment import ExplicitEnvironmentCredentialSource
from execution.process import select_managed_manager
from execution.process.managed import read_record, write_record
from providers import build_mock_composition
from providers.codex_cli import CodexCliCapabilities, CodexEngineConfig
from providers.codex_launch import CURRENT_OFFLINE_QUALIFICATION, qualified_offline_native
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_trial_authorization import (FIRST_CONTACT_ROOT, provision_first_contact,
    authorization_reference, close_unreserved_trial)
from state import StateStore
from supervisor.configured_execution import ConfiguredExecutionService
from supervisor.demo import create_demo_fixture
from supervisor.restricted_candidate import RestrictedCandidateExecution
from supervisor.supervisor import TruthSliceSupervisor, SupervisorCrash
from tools.evaluate_account_trial import load_proof
from tools.probe_managed_proposal import native_trial_evidence
from tools.run_restricted_candidate import THIRD_TRIAL_CONFIGURATION
from providers.proposal import evidence_file
from execution.candidate_test_completion import completion_code_binding

REPO = Path(__file__).resolve().parents[1]
CHECKS = (EDITABLE_UNIT, INDEPENDENT_GREETING)


def run(root, proofs_root, *, runtime_pair=False):
    select_managed_manager()
    if type(runtime_pair) is not bool:
        raise ValueError('fixed_controller_scope_required')
    if runtime_pair:
        from providers.codex_trial_authorization import RUNTIME_PAIR_ROOT, provision_runtime_pair_trial
        scope_root, provision = RUNTIME_PAIR_ROOT, provision_runtime_pair_trial
    else:
        scope_root, provision = FIRST_CONTACT_ROOT, provision_first_contact
    if os.path.lexists(scope_root) or root.exists():
        raise ValueError('existing_first_contact_requires_inspection_never_restart')
    native, _ = qualified_offline_native()
    qualification_root = proofs_root / ('q-current' if runtime_pair else 'q')
    host = read_record(CURRENT_OFFLINE_QUALIFICATION)
    observed = read_record(REPO/'docs/phase2a_codex_cli_capabilities.json')
    observed.update(read_record(REPO/'docs/phase2a1_codex_permission_capabilities.json'))
    observed.update(binary_path=native, version=host['codex_version'], available_model_ids=(),
        observed_auth_mode='local_account', supports_skip_git_repo_check=True,
        supports_network_isolation=host['probe_results']['review_external_network_denied'])
    capabilities = CodexCliCapabilities(**{k:v for k,v in observed.items()
        if k in {f.name for f in fields(CodexCliCapabilities)}})
    account_proofs = [load_proof(proofs_root/'generated'/name, name)
        for name in ('generated-one','generated-two')]
    account_proofs.append(load_proof(proofs_root/'selected','selected'))
    retirement = read_record(proofs_root/'selected-retirement/result.json')
    if retirement['status'] != 'verified_selected_account_zero_turn_retirement':
        raise ValueError('selected_retirement_required')
    scaffold = read_record(proofs_root/'scaffolds/scaffold-proof.json')
    if scaffold.get('maintenance_only') or scaffold.get('native_binary') != str(native):
        raise ValueError('operational_scaffold_proof_required')
    fixture = create_demo_fixture(root, task_id="D33-0001" if runtime_pair else "D32-0001")
    task = fixture.ticket
    task['required_tests'] = [{'test_id':c.check_id,'command':list(python_check_command(c)),
        'timeout_seconds':10,'required':True} for c in CHECKS]
    task['required_commit']['minimum_count'] = 1
    task['max_retries'] = 0
    write_record(root/'first-contact-task.json',task)
    store = StateStore(fixture.database)
    resolved = build_resolved_control_plane_config(load_configuration(THIRD_TRIAL_CONFIGURATION,
        environment={},runtime_override_path=None),reload_generation=0)
    adapters = AdapterCapabilityView(frozenset({'codex_cli_v1'}))
    # Empty registry only; the factory registers the real Codex adapter before use.
    composition = build_mock_composition(resolved,adapter_factories={},mock_plans={})
    service = ConfiguredExecutionService(resolved=resolved,
        availability=build_ready_availability_view(resolved.config,adapters),
        adapter_capabilities=adapters,composition=composition,store=store,
        clock=lambda:datetime.now(UTC),invocation_id_generator=lambda execution:execution,
        credential_source=ExplicitEnvironmentCredentialSource(),process_environment={})
    operations = []
    def factory(inputs,source,prepared,configured):
        if operations: raise ValueError('first_contact_second_preparation_forbidden')
        bind_native_proof(inputs,source,proofs_root/'scaffolds/scaffold-proof.json')
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        engine = CodexEngineConfig(binary_path=native,version_constraint='==0.153.4',
            auth_kind='local_account',network_isolated=True,parent_home_path=home,
            parent_codex_home_path=home/'.codex',trusted_runtime_paths=(native,),
            qualification_path=inputs.authority/'native-trial-qualification.json')
        op = prepare_candidate_proposal(inputs=inputs,source=source,resolved=resolved,
            engine_config=engine,capabilities=capabilities,managed=True,
            runtime_mode='persistent_account_v1',account_status_authority=proofs_root/'status',
            runtime_retirement_evidence=qualification_root/'retirement/retirement-proof.json',
            selected_operation=prepared,configured_service=configured)
        native_trial_evidence(op,qualification_root/'transport')
        # This selector evaluates exactly the offline scope used by the
        # QualifiedFixtureRunner installed by RestrictedCandidateExecution.
        qualified_offline_native()
        readiness = {'qualification':evidence_file(CURRENT_OFFLINE_QUALIFICATION),
            'checks':[{'id':c.check_id,'sha256':c.sha256} for c in CHECKS],
            'operation_scope':'offline_contained_checks',
            'completion_code_binding':completion_code_binding(),
            'current_candidate_checks_executed':False}
        inputs.persist(source.operation_id,'contained-runner-readiness',readiness)
        denied = dry_run_candidate_proposal(op)
        if denied.reason_code != 'codex_candidate_restricted_trial_authorization_required':
            raise ValueError('first_contact_local_gate_failed:'+str(denied.reason_code))
        config = op.adapter.engine_config
        scratch = CodexInvocationScratch.create(scratch_base=inputs.authority.parent/'issue-scratch',
            invocation_id='authorize',worktree_path=Path(source.directory),parent_tmp=config.parent_tmp_path,
            protected_roots=(home,home/'.codex',inputs.authority))
        try:
            profile = build_candidate_profile(source=source,scratch=scratch,runtime_paths=(native,))
            op = provision(op,profile,account_proofs=account_proofs)
        finally:
            scratch.cleanup()
        decision = dry_run_candidate_proposal(op)
        if decision.status != 'ready':
            close_unreserved_trial(op.request,'first_contact_preflight_failed')
            raise ValueError('first_contact_authorized_gate_failed:'+str(decision.reason_code))
        grant = read_record(scope_root/'authorization.json')
        write_record(root/'pre-dispatch.json',{'decision':grant['binding']['first_contact'],
            'authorization':authorization_reference(op.request.authorization),
            'binding':grant['binding'],'dispatch_count_before_release':0})
        operations.append(op)
        return op
    def route(factory):
        return RestrictedCandidateExecution(root/'candidate',operation_factory=factory,
            checks=CHECKS,read_scope=('greeting.py','test_greeting.py','README.md'),implementation_only=True)
    selected = route(factory)
    supervisor = TruthSliceSupervisor(store,fixture.repo,root/'supervisor',configured_execution=service,
        offline_candidate=selected,crash_after_state='RUNNING')
    # Existing durable stop hook prepares the task/claim; it cannot generate.
    try: supervisor.run(task)
    except SupervisorCrash: pass
    assert store.get_task(task['task_id'])['state']=='RUNNING'
    def one_step(supervisor):
        lock = store.database_path.resolve().with_name(store.database_path.name+'.supervisor.lock')
        fd = os.open(lock,os.O_RDWR|os.O_CREAT|os.O_CLOEXEC,0o600)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            supervisor._owned_thread = threading.get_ident()
            attempt = store.get_task(task['task_id'])['attempts'][-1]
            execution,context,packet = supervisor._ensure_implementation_dispatch(task,attempt)
            assigned = store.get_worktree(execution)
            return supervisor._invoke_configured_or_recover(task,attempt_id=attempt['id'],
                execution_id=execution,role='implement',attempt=1,branch=assigned['branch'],
                worktree=Path(assigned['path']),input_sha=task['base_sha'],candidate_sha=None,
                context_path=context,packet=packet,contributors=())
        finally:
            supervisor._owned_thread = None
            os.close(fd)
    try:
        result = one_step(supervisor)
        write_record(root/'supervisor-result.json',{'normalized':result.normalized,'uncertain':result.uncertain,
            'state':store.get_task(task['task_id'])['state']})
        if operations and result.normalized and result.normalized['status']=='succeeded':
            op = operations[0]
            reopened = CandidateCompletionBridge(op.request.inputs,supervisor).verify_completion(op.request.source.operation_id)
            def forbidden(*args): raise AssertionError('first_contact_redispatch_forbidden')
            restarted = TruthSliceSupervisor(store,fixture.repo,root/'supervisor',configured_execution=service,
                offline_candidate=route(forbidden))
            recovered = one_step(restarted)
            assert recovered.normalized == result.normalized
            write_record(root/'reopening.json',{'verified':True,'no_redispatch':True,'completion':reopened})
        elif operations and result.normalized and not result.uncertain:
            def forbidden(*args): raise AssertionError('terminal_failure_redispatch_forbidden')
            restarted = TruthSliceSupervisor(store,fixture.repo,root/'supervisor',configured_execution=service,
                offline_candidate=route(forbidden))
            recovered = one_step(restarted)
            assert recovered.normalized == result.normalized and not recovered.uncertain
            write_record(root/'reopening.json',{'verified':True,'no_redispatch':True,
                'terminal_failure':True,'worker_output':None})
    finally:
        write_record(root/'supervisor-state.json',{'state':store.get_task(task['task_id'])['state'],
            'executions':store.list_executions(task['task_id']),'reviews':store.list_reviews(task['task_id']),
            'integration':store.get_integration_result(task['task_id']),
            'provider_invocations':[a for a in store.list_artifacts(task['task_id']) if a['kind']=='provider_invocation']})


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path);parser.add_argument('proofs_root',type=Path)
    args=parser.parse_args();run(args.root,args.proofs_root)
