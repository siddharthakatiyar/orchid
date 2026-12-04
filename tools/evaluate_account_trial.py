"""Offline prerequisite and prepared-authorization inspection; never dispatches."""
import argparse
from dataclasses import replace
import json
import os
import pwd
from pathlib import Path

from execution.candidate import CandidateInputs
from execution.process.managed import write_record
from git.candidate import CandidateGit
from state import StateStore
from providers.codex_account_runtime import verify_historical
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_qualification import evaluate_account_trial_prerequisites
from providers.codex_status_wrapper import NATIVE_BINARY
from tests.providers.test_candidate_proposal import prepared
from tools.probe_managed_proposal import fixture_evidence


def diagnose_prepared_trial(operation, *, account_proofs):
    """Use the current public gate with whatever trusted context was attached.

    No context means denial. Valid context may qualify this exact request, but
    this diagnostic never reserves, launches, or changes an existing reservation.
    """
    from execution.candidate_proposal import dry_run_candidate_proposal
    config=operation.adapter.engine_config
    scratch=CodexInvocationScratch.create(scratch_base=config.scratch_base_path.parent/'qualification-scratch',
        invocation_id='account-diagnostic',worktree_path=Path(operation.request.source.directory))
    try:
        profile=build_candidate_profile(source=operation.request.source,scratch=scratch,runtime_paths=config.trusted_runtime_paths)
        prerequisite=evaluate_account_trial_prerequisites(operation.adapter,operation.request,profile,account_proofs=account_proofs)
        gate=dry_run_candidate_proposal(operation)
        return {'prerequisites':prerequisite,'prepared_gate':{'status':gate.status,'reason':gate.reason_code},
                'trusted_authorization_attached':operation.request.authorization is not None,
                'reservation_created':False,'proposal_invocation_started':False,'provider_dispatch_count':0}
    finally:
        scratch.cleanup()


def load_proof(root, operation_id):
    authority=root/'authority'
    source=json.loads((authority/'manifests'/f'candidate-v1-{operation_id}-source.json').read_text())
    store=StateStore(authority/'state.sqlite')
    task=store.get_task(source['task_id'])['contract']
    inputs=CandidateInputs(task=task,store=store,git=CandidateGit(Path(task['repo_path']),authority),authority=authority)
    source=inputs.load_source(operation_id)
    binding=store.get_artifact(inputs._artifact_id(operation_id,'native-runtime-binding'))['payload']
    verify_historical(inputs,source,binding)
    return inputs,source,binding


def run(root,transport,generated,actual):
    home=Path(pwd.getpwuid(os.getuid()).pw_dir)
    operation=prepared(root,None,qualify=False,timeout=90,managed=True,native_binary=NATIVE_BINARY,
        account_runtime=(home,home/'.codex',home/'.local/state/orchid/p2b2-b41-20260909/existing-account-status'))
    _,fixture_decision=fixture_evidence(operation,transport)
    assert fixture_decision.status=='ready',fixture_decision
    operation.adapter.engine_config=replace(operation.adapter.engine_config,binary_path=NATIVE_BINARY)
    operation.adapter.capabilities=replace(operation.adapter.capabilities,binary_path=NATIVE_BINARY)
    source=operation.request.source
    scratch=CodexInvocationScratch.create(scratch_base=operation.adapter.engine_config.scratch_base_path,
        invocation_id='eligibility-only',worktree_path=Path(source.directory))
    profile=build_candidate_profile(source=source,scratch=scratch,runtime_paths=(NATIVE_BINARY,))
    proofs=[load_proof(generated/'generated-one','generated-one'),load_proof(generated/'generated-two','generated-two'),
            load_proof(actual/'real-native','real-native')]
    decision=evaluate_account_trial_prerequisites(operation.adapter,operation.request,profile,account_proofs=proofs)
    missing=evaluate_account_trial_prerequisites(operation.adapter,operation.request,profile,account_proofs=proofs[:2])
    borrowed=evaluate_account_trial_prerequisites(operation.adapter,operation.request,profile,account_proofs=[proofs[0],proofs[0],proofs[2]])
    dispatch=operation.adapter.qualify_proposal(operation.request,profile)
    assert operation.adapter.process_runner.handle is None
    assert decision['status']=='eligible_for_separately_authorized_restricted_trial',decision
    assert missing['status']==borrowed['status']=='ineligible'
    assert dispatch.status=='misconfigured',dispatch
    prepared_diagnostic=diagnose_prepared_trial(operation,account_proofs=proofs)
    assert prepared_diagnostic['prepared_gate']['status']=='misconfigured'
    result={'decision':decision,'missing_proof':missing,'borrowed_proof':borrowed,
            'generation_dispatch_gate':dispatch.reason_code,'model_calls':0,'api_calls':0,
            'proposal_invocation_started':False,'checkpoint_c':False,'prepared_diagnostic':prepared_diagnostic}
    write_record(operation.request.inputs.authority/'account-eligibility.json',result)
    scratch.cleanup()
    print(json.dumps(result))
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for name in ('root','transport','generated','actual'):parser.add_argument(name,type=Path)
    args=parser.parse_args();run(args.root,args.transport,args.generated,args.actual)
