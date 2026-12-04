"""One scoped greeting trial using the existing account-aware proposal pipeline.

Preparation and dry-run do not reserve or launch a provider. The optional wait
keeps that exact prepared request in memory across the implementation commit.
EOF/interruption stops; a restart never prepares a replacement for an issued grant.
Only the trusted controller runs this tool. It is never exposed to a model.
"""
import argparse
from dataclasses import asdict, fields
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from config import load_configuration, build_resolved_control_plane_config
from config.schema import to_primitive
from execution.candidate_demo import prepare_candidate_fixture, EDITABLE_UNIT, INDEPENDENT_GREETING
from execution.candidate_contained import QualifiedFixtureRunner
from execution.candidate_test_completion import completion_code_binding
from execution.candidate_proposal import (prepare_candidate_proposal, dry_run_candidate_proposal,
                                          run_candidate_proposal)
from execution.process.managed import digest, read_record, write_record
from providers.codex_cli import CodexCliCapabilities, CodexEngineConfig
from providers.codex_permissions import CodexInvocationScratch, permission_policy_sha256
from providers.codex_proposal import build_candidate_profile
from providers.codex_qualification import (CodexContainmentQualification, current_qualification_facts,
    evaluate_qualification, managed_proposal_code_binding, sha256_file)
from providers.codex_trial_authorization import (CONTROLLER_ROOT, provision_restricted_trial,
                                                authorization_reference, provision_restricted_trial_successor,
                                                verify_unreserved_predecessor, disposition_name,
                                                close_unreserved_trial, SECOND_TRIAL_ROOT,
                                                provision_second_trial, controller_root, THIRD_TRIAL_ROOT, provision_third_trial)
from providers.proposal import evidence_file, proposal_schema
from tools.evaluate_account_trial import load_proof, diagnose_prepared_trial
from tools.probe_managed_proposal import native_trial_evidence

REPO = Path(__file__).resolve().parents[1]
CHECKS = (EDITABLE_UNIT, INDEPENDENT_GREETING)
SECOND_TRIAL_CONFIGURATION = REPO / 'config/trials/phase2b2-second-writer.yaml'
THIRD_TRIAL_CONFIGURATION = REPO / 'config/trials/phase2b2-third-writer.yaml'


def contained_readiness(inputs, qualification_path):
    """Reuse the contained runner's existing qualification evaluator; no test code runs."""
    evidence = CodexContainmentQualification.from_mapping(read_record(qualification_path))
    native = Path(evidence.launch_binding['codex_binary_path'])
    launcher = Path(evidence.launch_binding['codex_launcher_path'])
    hashes = {name:permission_policy_sha256(lifecycle_role=role,trusted_runtime_paths=(native,))
              for name,role in (('orchid_read_only_v1','review'),('orchid_workspace_only_v1','implement'))}
    facts = current_qualification_facts(adapter_alias='codex_cli_v1',codex_version=evidence.codex_version,
        codex_binary_path=native,codex_launcher_path=launcher,permission_profile_hashes=hashes)
    ready,reason = evaluate_qualification(evidence,facts,lifecycle_role='review',
        billing_mode='subscription',permission_profile='orchid_read_only_v1')
    if not ready:
        raise ValueError(reason or 'contained_runner_unavailable')
    record = {'qualification':evidence_file(qualification_path),'facts':to_primitive(facts),
              'checks':[{'id':check.check_id,'sha256':check.sha256} for check in CHECKS],
              'timeout_seconds':10,'output_limit_bytes':1048576,
              'current_candidate_checks_executed':False,'completion_code_binding':completion_code_binding(),
              'creation_mask':'0077','integrated_postflight_required':True}
    return record,QualifiedFixtureRunner(inputs,qualification_path=qualification_path,binary=native,launcher=launcher)


# `main` is the default branch now; the original integration branch is still accepted.
INTEGRATION_BRANCHES = ('main', 'integration/mvp-foundation')


def verify_implementation_head(implementation_head):
    def git(*args):
        return subprocess.check_output(['/usr/bin/git',*args],cwd=REPO,text=True).strip()
    if (not re.fullmatch('[0-9a-f]{40}',implementation_head or '')
            or git('rev-parse','HEAD') != implementation_head
            or git('branch','--show-current') not in INTEGRATION_BRANCHES
            or git('status','--porcelain')):
        raise ValueError('implementation_commit_or_clean_tree_required')


def prepare(root, configuration, transport, proof_references, *, account_home, account_root, status_authority,
            successor=False, second_trial=False, third_trial=False, implementation_head=None, offline_proof=None,
            retirement_proof=None, layout_proof=None):
    if sum((successor, second_trial, third_trial)) > 1:
        raise ValueError('restricted_trial_scope_conflict')
    if third_trial:
        if os.path.lexists(THIRD_TRIAL_ROOT):
            raise ValueError('existing_third_trial_requires_inspection_not_replacement')
        if configuration.resolve() != THIRD_TRIAL_CONFIGURATION.resolve():
            raise ValueError('third_trial_committed_configuration_required')
        if retirement_proof is None or layout_proof is None:
            raise ValueError('third_trial_combined_policy_proofs_required')
    elif retirement_proof is not None or layout_proof is not None:
        raise ValueError('compatibility_selection_requires_third_trial')
    if second_trial:
        if os.path.lexists(SECOND_TRIAL_ROOT):
            raise ValueError('existing_second_trial_requires_inspection_not_replacement')
        if configuration.resolve() != SECOND_TRIAL_CONFIGURATION.resolve():
            raise ValueError('second_trial_committed_configuration_required')
    if successor or second_trial or third_trial:
        verify_implementation_head(implementation_head)
        from tools.contained_runtime_evidence import verify_offline_proof
        verify_offline_proof(offline_proof, require_compatibility=third_trial)
        if successor:
            verify_unreserved_predecessor()
    elif (CONTROLLER_ROOT/'authorization.json').exists() or (CONTROLLER_ROOT/'reservation.json').exists():
        raise ValueError('existing_restricted_trial_requires_inspection_not_replacement')
    qualification = REPO/'docs/phase2a3d_codex_containment_qualification.json'
    host = CodexContainmentQualification.from_mapping(read_record(qualification))
    native = Path(host.launch_binding['codex_binary_path'])
    if sha256_file(native) != host.codex_binary_sha256:
        raise ValueError('native_executable_changed')
    # Reuse the previously inspected CLI features and current pinned containment
    # evidence. Model availability remains unknown until the actual remote turn.
    observed = read_record(REPO/'docs/phase2a_codex_cli_capabilities.json')
    observed.update(read_record(REPO/'docs/phase2a1_codex_permission_capabilities.json'))
    observed.update(binary_path=native,version=host.codex_version,available_model_ids=(),
        observed_auth_mode='local_account',supports_skip_git_repo_check=True,
        supports_network_isolation=host.probe_results['review_external_network_denied'])
    allowed = {f.name for f in fields(CodexCliCapabilities)}
    capabilities = CodexCliCapabilities(**{k:v for k,v in observed.items() if k in allowed})
    loaded = load_configuration(configuration,environment={},runtime_override_path=None)
    resolved = build_resolved_control_plane_config(loaded,reload_generation=0)
    inputs,source = prepare_candidate_fixture(root,mount_scaffolds=third_trial,
        operation_id=('checkpoint-c-trial3-compat180s' if third_trial else 'checkpoint-c-trial2-180s' if second_trial else
        'checkpoint-c-20260912-001' if successor else 'checkpoint-c-20260909-001'))
    if third_trial:
        from execution.candidate_layout import bind_native_proof
        bind_native_proof(inputs, source, layout_proof)
    engine = CodexEngineConfig(binary_path=native,version_constraint='==0.153.4',auth_kind='local_account',
        network_isolated=True,parent_home_path=account_home,parent_codex_home_path=account_root,
        trusted_runtime_paths=(native,),qualification_path=inputs.authority/'native-trial-qualification.json')
    operation = prepare_candidate_proposal(inputs=inputs,source=source,resolved=resolved,
        engine_config=engine,capabilities=capabilities,managed=True,runtime_mode='persistent_account_v1',
        account_status_authority=status_authority, runtime_retirement_evidence=retirement_proof)
    # Preserve the existing separately loaded candidate timeout; no probe default.
    if not 60 <= operation.prepared.selected_target.timeout_seconds <= 300:
        raise ValueError('restricted_trial_real_proposal_timeout_required')
    if (second_trial or third_trial) and operation.prepared.selected_target.timeout_seconds != 180:
        raise ValueError('restricted_trial_third_budget_required' if third_trial else 'restricted_trial_second_budget_required')
    proof_inputs = [load_proof(Path(path),operation_id) for path,operation_id in proof_references]
    native_trial_evidence(operation,transport)
    readiness,checks = contained_readiness(inputs,qualification)
    inputs.persist(source.operation_id,'contained-runner-readiness',readiness)
    proposal_schema()  # Existing strict schema compatibility validator, unchanged.
    denied = dry_run_candidate_proposal(operation)
    if denied.reason_code != 'codex_candidate_restricted_trial_authorization_required':
        raise ValueError('native_prerequisite_gate_failed_before_authorization')
    scratch = CodexInvocationScratch.create(scratch_base=engine.qualification_path.parent/'issue-scratch',
        invocation_id='authorize',worktree_path=Path(source.directory))
    try:
        profile = build_candidate_profile(source=source,scratch=scratch,runtime_paths=(native,))
        if successor or second_trial or third_trial:
            verify_implementation_head(implementation_head)
            verify_offline_proof(offline_proof, require_compatibility=third_trial)
        issue = (provision_third_trial if third_trial else provision_second_trial if second_trial else
                 provision_restricted_trial_successor if successor else provision_restricted_trial)
        operation = issue(operation,profile,account_proofs=proof_inputs)
    finally:
        scratch.cleanup()
    try:
        decision = dry_run_candidate_proposal(operation)
        diagnostic = diagnose_prepared_trial(operation,account_proofs=proof_inputs)
        record = {'at':datetime.now(UTC).isoformat(),'status':decision.status,'reason':decision.reason_code,
            'authorization':authorization_reference(operation.request.authorization),
            'snapshot_id':operation.request.snapshot.snapshot_id,'source_sha256':source.sha256,
            'configuration':evidence_file(configuration),
            'code_binding':managed_proposal_code_binding(),'contained_readiness':readiness,
            'schema_sha256':digest(proposal_schema()),'provider_dispatch_count':0,'reservation_created':False,
            'selected_model':operation.prepared.selected_target.native_model_id,
            'timeout_seconds':operation.prepared.selected_target.timeout_seconds,
            'scope':'prepared native request, public gate, no model dispatch','diagnostic':diagnostic}
        inputs.persist(source.operation_id,'restricted-trial-dry-run',record)
        if decision.status != 'ready':
            raise ValueError('authorized_native_dry_run_failed')
    except Exception:
        close_unreserved_trial(operation.request, 'authorized_native_preflight_failed')
        raise
    return operation,checks,record


def execute(operation, checks, prepared_record, implementation_head):
    def git(*args):
        return subprocess.check_output(['/usr/bin/git',*args],cwd=REPO,text=True).strip()
    if (not re.fullmatch('[0-9a-f]{40}',implementation_head)
            or git('rev-parse','HEAD') != implementation_head
            or git('branch','--show-current') not in INTEGRATION_BRANCHES
            or git('status','--porcelain')
            or managed_proposal_code_binding() != prepared_record['code_binding']):
        raise ValueError('implementation_commit_or_clean_tree_required')
    inputs,source = operation.request.inputs,operation.request.source
    readiness,_ = contained_readiness(inputs,checks.qualification_path)
    if readiness != prepared_record['contained_readiness'] or dry_run_candidate_proposal(operation).status != 'ready':
        raise ValueError('restricted_trial_final_preflight_failed')
    inputs.persist(source.operation_id,'restricted-trial-dispatch-context',
        {'implementation_head':implementation_head,'trial_code_head':implementation_head,
         'authorization':authorization_reference(operation.request.authorization),
         'code_binding':prepared_record['code_binding'],'at':datetime.now(UTC).isoformat()})
    try:
        result = run_candidate_proposal(operation,checks=CHECKS,check_runner=checks)
        summary = {'status':result['status']}
        if 'outcome' in result:
            raw=result['outcome'].raw
            summary.update(provider_status=raw.adapter_status.value,safe_error_code=raw.safe_error_code,
                           usage=asdict(raw.native_usage) if raw.native_usage.provider_reported else None,
                           native_session_id=raw.native_session_id,native_turn_id=raw.native_turn_id,
                           native_proposal=asdict(result['outcome'].proposal) if result['outcome'].proposal else None)
        for key in ('capture','admission','receipt','verification','tests'):
            if key in result: summary[key]=asdict(result[key])
        if 'tests' in result:
            summary['candidate_accepted']=result['tests'].tests_passed and result['verification'].verified
    except Exception as error:
        summary={'status':'trial_pipeline_rejected','exception_type':type(error).__name__,
                 'safe_error_code':str(error) if re.fullmatch('[a-z][a-z0-9_]{0,127}',str(error)) else 'pipeline_exception'}
    scope = controller_root(operation.request.authorization)
    summary.update(implementation_head=implementation_head,trial_code_head=implementation_head,
        authorization=authorization_reference(operation.request.authorization),
        reservation=read_record(scope/'reservation.json') if (scope/'reservation.json').exists() else None,
        dispatch=read_record(scope/disposition_name(operation.request.authorization)) if (scope/disposition_name(operation.request.authorization)).exists() else None,
        charge_usd='unknown',subscription_charge='unknown',production_enabled=False)
    inputs.persist(source.operation_id,'restricted-trial-outcome',summary)
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('root','configuration','transport','account-home','account-root','status-authority'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--proof',nargs=2,action='append',required=True,metavar=('ROOT','OPERATION'))
    parser.add_argument('--wait-for-commit',action='store_true')
    choice=parser.add_mutually_exclusive_group()
    choice.add_argument('--successor',action='store_true')
    choice.add_argument('--second-trial',action='store_true')
    choice.add_argument('--third-trial',action='store_true')
    parser.add_argument('--retirement-proof',type=Path)
    parser.add_argument('--layout-proof',type=Path)
    parser.add_argument('--implementation-head')
    parser.add_argument('--offline-proof',type=Path)
    args=parser.parse_args()
    if (args.successor or args.second_trial or args.third_trial) and (args.wait_for_commit or not args.implementation_head or args.offline_proof is None):
        parser.error('successor/second/third trial requires committed implementation and offline proof; no commit wait')
    operation,checks,record=prepare(args.root,args.configuration,args.transport,args.proof,
        account_home=args.account_home,account_root=args.account_root,status_authority=args.status_authority,
        successor=args.successor,second_trial=args.second_trial,third_trial=args.third_trial,
        retirement_proof=args.retirement_proof,layout_proof=args.layout_proof,implementation_head=args.implementation_head,offline_proof=args.offline_proof)
    scope = controller_root(operation.request.authorization)
    print(json.dumps({'dry_run':record,'controller_root':str(scope)},default=str),flush=True)
    if args.successor or args.second_trial or args.third_trial:
        try:
            print(json.dumps(execute(operation,checks,record,args.implementation_head),default=str),flush=True)
        except Exception:
            if not (scope/'reservation.json').exists():
                close_unreserved_trial(operation.request, 'final_preflight_failed')
            raise
        return
    if not args.wait_for_commit:
        return
    # This is a controller commit barrier, not an additional owner-approval prompt.
    line=sys.stdin.readline().strip().split()
    if len(line)!=2 or line[0]!='execute':
        raise SystemExit('No dispatch: controller stopped before implementation commit barrier.')
    print(json.dumps(execute(operation,checks,record,line[1]),default=str),flush=True)


if __name__=='__main__':
    main()
