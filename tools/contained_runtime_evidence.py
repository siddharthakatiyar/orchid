"""Reopen current, controller-owned offline check evidence before live issuance."""
from providers.codex_launch import CURRENT_OFFLINE_QUALIFICATION
from pathlib import Path

from execution.candidate import CandidateFile, CandidateInputs
from execution.candidate_checks import CandidateTestView, CheckObservation, PythonCheck, python_check_command
from execution.candidate_demo import EDITABLE_UNIT, INDEPENDENT_GREETING
from execution.candidate_test_completion import (completion_code_binding, load_stage,
                                                  verify_contained_completion)
from execution.process.managed import digest, read_record
from git.candidate import CandidateGit
from providers.codex_qualification import managed_proposal_code_binding
from state import StateStore


def reopen_checks(authority, operation_id):
    authority = Path(authority)
    if not (authority/'state.sqlite').is_file():
        raise ValueError('offline_store_missing')
    store = StateStore(authority/'state.sqlite')
    source_record = store.get_artifact(f'candidate-v1-{operation_id}-source')
    if source_record is None:
        raise ValueError('offline_source_missing')
    task = store.get_task(source_record['task_id'])['contract']
    inputs = CandidateInputs(task=task,store=store,git=CandidateGit(Path(task['repo_path']),authority),authority=authority)
    source = inputs.load_source(operation_id)
    raw_view = dict(load_stage(inputs,operation_id,'test-view'))
    raw_view['files'] = tuple(CandidateFile(**item) for item in raw_view['files'])
    for key in ('read_scope','omissions'): raw_view[key]=tuple(raw_view[key])
    view = CandidateTestView(**raw_view)
    disposition = load_stage(inputs,operation_id,'test-disposition')
    if (disposition['candidate_sha'] != view.candidate_sha or disposition['view_sha256'] != view.sha256
            or view.source_sha256 != source.sha256):
        raise ValueError('offline_test_identity_changed')
    checks = tuple(PythonCheck(**item) for item in disposition['checks'])
    if checks != (EDITABLE_UNIT,INDEPENDENT_GREETING):
        raise ValueError('offline_exact_greeting_checks_required')
    if (len(disposition['observations']) != len(checks)
            or any(item['test_id'] != check.check_id or tuple(item['command']) != python_check_command(check)
                   or item['timeout_seconds'] != 10 for item,check in zip(task['required_tests'],checks))
            or len(task['required_tests']) != len(checks)):
        raise ValueError('offline_test_plan_changed')
    return inputs,view,checks,tuple(CheckObservation(**item) for item in disposition['observations'])


def verify_offline_proof(path, *, require_compatibility=False):
    if path is None:
        raise ValueError('offline_completion_proof_required')
    proof = read_record(Path(path))
    if (proof['completion_code_binding'] != completion_code_binding()
            or proof['proposal_code_binding'] != managed_proposal_code_binding()
            or set(proof['cases']) != {'good','weakened','fake-pipeline'}):
        raise ValueError('offline_completion_proof_stale')
    for kind, reference in proof['cases'].items():
        inputs,view,checks,observations = reopen_checks(reference['authority'],reference['operation_id'])
        disposition = load_stage(inputs,view.operation_id,'test-disposition')
        if digest(disposition) != reference['disposition_sha256']:
            raise ValueError('offline_completion_disposition_changed')
        for check,observation in zip(checks,observations):
            if not verify_contained_completion(inputs,view,check,observation,require_success=False):
                raise ValueError('offline_runtime_completion_rejected')
        statuses = [item.status for item in observations]
        if statuses != (['passed','failed'] if kind=='weakened' else ['passed','passed']):
            raise ValueError('offline_behavioral_result_changed')
        if kind != 'weakened' and not all(verify_contained_completion(inputs,view,c,o) for c,o in zip(checks,observations)):
            raise ValueError('offline_contained_acceptance_rejected')
        if kind == 'fake-pipeline':
            summary = read_record(inputs.authority/'account-proposal-proof.json')
            if (digest(summary) != reference['pipeline_sha256'] or summary['status'] != 'candidate_produced'
                    or summary['model_calls'] != 0 or summary['api_calls'] != 0
                    or summary['candidate_receipt']['commit_id'] != view.candidate_sha
                    or summary['candidate_receipt']['provenance'] != 'orchid_trusted_finalizer'
                    or summary['verification']['verified'] is not True or summary['admission']['accepted'] is not True):
                raise ValueError('offline_pipeline_completion_changed')
    if require_compatibility:
        from providers.proposal import verify_proposal_link
        from providers.codex_account_runtime import verify_historical
        from execution.candidate_layout import load, sha, POLICY as LAYOUT_POLICY
        from providers.codex_runtime_retirement import POLICY as RUNTIME_POLICY
        reference = proof['cases']['fake-pipeline']
        inputs, view, _, _ = reopen_checks(reference['authority'], reference['operation_id'])
        source = inputs.load_source(view.operation_id)
        binding = load_stage(inputs, view.operation_id, 'native-runtime-binding')
        if binding.get('retirement_policy', {}).get('policy') != RUNTIME_POLICY:
            raise ValueError('offline_combined_runtime_policy_required')
        receipt = verify_historical(inputs, source, binding)
        layout = load(inputs, source, required=True)
        intent = load_stage(inputs, view.operation_id, 'proposal-intent')
        if (layout['version'] != LAYOUT_POLICY or intent.get('source_layout_sha256') != sha(layout)
                or receipt['version'] != 2 or receipt['findings']):
            raise ValueError('offline_combined_layout_required')
        verify_proposal_link(inputs, source)
        # Reopen exact candidate objects using the trusted finalizer's verifier.
        from execution.candidate_finalize import CandidateFinalizer, FinalizationReceipt
        summary = read_record(inputs.authority/'account-proposal-proof.json')
        candidate = FinalizationReceipt(**summary['candidate_receipt'])
        capture = inputs.load_capture(source)
        admission = inputs.admit(source, capture)
        if not CandidateFinalizer(inputs).verify(source, capture, admission, candidate).verified:
            raise ValueError('offline_candidate_objects_changed')
    return {'path':str(Path(path)), 'sha256':digest(proof), 'cases':list(proof['cases']), 'verified':True}


def build_offline_proof(root, transport, *, layout_proof=None, retirement_proof=None):
    """Fresh deterministic generation; real candidate and native check completion."""
    from execution.candidate_demo import run_candidate_demo
    from execution.process.managed import write_record
    from providers.codex_account_status import observe_account_status
    from tools.probe_account_proposal import run as fake_pipeline
    from tools.probe_safe_account_status import fixture_toml
    root = Path(root)
    root.mkdir(mode=0o700)
    qualification = CURRENT_OFFLINE_QUALIFICATION.resolve()
    qualified = read_record(qualification)
    from providers.codex_launch import qualified_offline_native, REVIEWED_OFFLINE_CANDIDATE
    native, _ = qualified_offline_native()
    launcher = Path(qualified['launch_binding']['codex_launcher_path'])
    cases = {}
    for variant in ('good','weakened'):
        summary = run_candidate_demo(root/variant,variant=variant,qualification_path=qualification,binary=native,launcher=launcher)
        write_record(root/(variant+'-summary.json'),summary)
        if summary['tests_passed'] != (variant=='good'):
            raise ValueError('offline_greeting_behavior_failed')
        cases[variant] = {'authority':str(root/variant/'authority'),'operation_id':'phase2b1-'+variant}
    # Generated account fixture for the existing simulated generator only. No
    # persistent account contents, status records or audited proofs are copied.
    generated = root/'generated'
    generated.mkdir(mode=0o700)
    home = generated/'home';home.mkdir(mode=0o700)
    account = home/'.codex';account.mkdir(mode=0o700)
    (account/'tmp').mkdir(mode=0o700);(account/'tmp/arg0').mkdir(mode=0o700)
    write_record(account/'auth.json',{'generated_fake_auth':True})
    config = {'model_provider':'generated_provider',
              'model_providers':{'generated_provider':{'name':'generated','base_url':'http://127.0.0.1:1','wire_api':'responses'}}}
    with (account/'config.toml').open('x') as stream:
        stream.write('\n'.join(f'{key}={fixture_toml(value)}' for key,value in config.items())+'\n')
    status = observe_account_status(authority=generated/'status',home=home,codex_home=account,operation_id='contained-offline-status', native_selection=REVIEWED_OFFLINE_CANDIDATE.value)
    if status['status'] != 'local_account_label_observed':
        raise ValueError('offline_generated_status_unavailable')
    operation,result = fake_pipeline(root/'fake-pipeline',Path(transport),generated,
        layout_proof=layout_proof, retirement_proof=retirement_proof)
    if not result['candidate_accepted']:
        raise ValueError('offline_fake_pipeline_not_accepted')
    inputs,source=operation.request.inputs,operation.request.source
    cases['fake-pipeline']={'authority':str(inputs.authority),'operation_id':source.operation_id,
                           'pipeline_sha256':digest(read_record(inputs.authority/'account-proposal-proof.json'))}
    for reference in cases.values():
        inputs,view,_,_=reopen_checks(reference['authority'],reference['operation_id'])
        reference['disposition_sha256']=digest(load_stage(inputs,view.operation_id,'test-disposition'))
    proof={'version':1,'completion_code_binding':completion_code_binding(),
           'proposal_code_binding':managed_proposal_code_binding(),'cases':cases,
           'generation':'simulated generator only; real native contained checks and postflight','model_calls':0}
    path=root/'offline-proof.json'
    write_record(path,proof)
    return verify_offline_proof(path, require_compatibility=layout_proof is not None or retirement_proof is not None)


if __name__=='__main__':
    import argparse
    import json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path);parser.add_argument('transport',type=Path)
    args=parser.parse_args()
    print(json.dumps(build_offline_proof(args.root,args.transport)))
