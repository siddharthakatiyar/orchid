"""Public native gate with a generated, closed family; no native model process."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
import json
from pathlib import Path

import pytest

from config import load_configuration, build_resolved_control_plane_config
from execution.candidate_demo import prepare_candidate_fixture
from execution.candidate_proposal import prepare_candidate_proposal, dry_run_candidate_proposal
from execution.process.managed import digest, read_record, write_record
from providers import codex_trial_authorization as trial
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from tests.providers.test_restricted_trial_authorization import native_fixture, intercept, invoke


def family(tmp_path, monkeypatch):
    old, old_profile, evidence, proofs = native_fixture(tmp_path, monkeypatch)
    reference = trial.authorization_reference(old.request.authorization)
    old.request.inputs.persist(old.request.source.operation_id, 'restricted-trial-dry-run', {
        'authorization': reference, 'snapshot_id':old.request.snapshot.snapshot_id,
        'source_sha256':old.request.source.sha256,'provider_dispatch_count':0,
        'reservation_created':False,'status':'ready'})
    stop = {'status':'blocked_before_reservation','controller_stopped':True,
        'actual_provider_dispatch_count':0,'reservation_created':False,'replacement_attempt_started':False}
    closed = {'authorization':reference,'status':'blocked_before_reservation','reservation_created':False,
        'reservation_sha256':None,'actual_dispatch_count':0,'managed_release_observed':False,
        'invocation_allowance_consumed':False,'allowance_reusable':False,'process_state':'not_started',
        'managed_root':None,'evidence':str(trial.CONTROLLER_ROOT/'preflight-blocked.json')}
    write_record(trial.CONTROLLER_ROOT/'preflight-blocked.json', stop)
    write_record(trial.CONTROLLER_ROOT/'disposition.json', closed)
    monkeypatch.setattr(trial, 'PREDECESSOR_RECORDS', {name:digest(read_record(trial.CONTROLLER_ROOT/name))
        for name in ('authorization.json','disposition.json','preflight-blocked.json')})
    baseline = {name:(trial.CONTROLLER_ROOT/name).read_bytes() for name in trial.PREDECESSOR_RECORDS}
    inputs, source = prepare_candidate_fixture(tmp_path/'successor', operation_id='successor-one')
    resolved = build_resolved_control_plane_config(load_configuration(
        old.request.inputs.authority/'proposal-smoke.yaml', environment={}, runtime_override_path=None),reload_generation=0)
    qualification = inputs.authority/'qualification.json'
    write_record(qualification, evidence)
    engine = replace(old.adapter.engine_config, qualification_path=qualification)
    operation = prepare_candidate_proposal(inputs=inputs, source=source, resolved=resolved,
        engine_config=engine, capabilities=old.adapter.capabilities, managed=True,
        runtime_mode='persistent_account_v1',account_status_authority=tmp_path/'status')
    scratch = CodexInvocationScratch.create(scratch_base=operation.adapter.engine_config.scratch_base_path,invocation_id='profile',worktree_path=Path(source.directory))
    profile = build_candidate_profile(source=source,scratch=scratch,runtime_paths=(engine.binary_path,))
    return old, old_profile, operation, profile, proofs, baseline


@pytest.mark.linux_only
def test_one_successor_public_path_and_shared_reservation(tmp_path,monkeypatch):
    old, old_profile, new, profile, proofs, baseline = family(tmp_path,monkeypatch)
    assert old.adapter.qualify_proposal(old.request,old_profile).status != 'ready'
    assert trial.verify_unreserved_predecessor()['no_launch_evidence']
    new = trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)
    for _ in range(3): assert dry_run_candidate_proposal(new).status == 'ready'
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()
    assert old.adapter.qualify_proposal(old.request,old_profile).status != 'ready'
    calls = intercept(monkeypatch,new,profile)
    result = invoke(new)
    assert len(calls)==1 and result.proposal is None
    assert (trial.CONTROLLER_ROOT/'reservation.json').is_file()
    assert (trial.CONTROLLER_ROOT/'successor-disposition.json').is_file()
    assert invoke(new).raw.safe_error_code == 'proposal_invocation_already_attempted'
    assert len(calls)==1
    assert {name:(trial.CONTROLLER_ROOT/name).read_bytes() for name in baseline} == baseline
    with pytest.raises(ValueError): trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)


@pytest.mark.linux_only
@pytest.mark.parametrize('mutation', ['wrong-predecessor','reserved','managed','released','uncertain','partial-job',
                                      'spawn-claim','dispatch-context','missing-dry-run','closure-changed','unknown-file'])
def test_successor_rejects_inconsistent_or_possible_execution(tmp_path,monkeypatch,mutation):
    old, _, new, profile, proofs, _ = family(tmp_path,monkeypatch)
    if mutation=='wrong-predecessor':
        monkeypatch.setattr(trial,'PREDECESSOR_RECORDS',{**trial.PREDECESSOR_RECORDS,'authorization.json':'0'*64})
    elif mutation in ('reserved','managed','released'):
        name={'reserved':'reservation.json','managed':'managed-reservation.json','released':'release-authorized.json'}[mutation]
        write_record(trial.CONTROLLER_ROOT/name,{'uncertain':True})
    elif mutation=='uncertain':
        path=trial.CONTROLLER_ROOT/'disposition.json';value=read_record(path);value['actual_dispatch_count']=None
        path.write_text(json.dumps(value));monkeypatch.setattr(trial,'PREDECESSOR_RECORDS',{**trial.PREDECESSOR_RECORDS,'disposition.json':digest(value)})
    elif mutation=='partial-job':
        Path(read_record(trial.CONTROLLER_ROOT/'authorization.json')['binding']['managed_root']).mkdir(mode=0o700)
    elif mutation=='spawn-claim':
        root=old.adapter.engine_config.artifact_base_path/'partial';root.mkdir(mode=0o700,parents=True)
        (root/'spawn-claim').write_text('possible')
    elif mutation=='dispatch-context':
        old.request.inputs.persist(old.request.source.operation_id,'restricted-trial-dispatch-context',{'possible':True})
    elif mutation=='missing-dry-run':
        row=old.request.inputs.store.get_artifact(old.request.inputs._artifact_id(old.request.source.operation_id,'restricted-trial-dry-run'))
        Path(row['path']).unlink()
    elif mutation=='closure-changed':
        (trial.CONTROLLER_ROOT/'preflight-blocked.json').write_text('{}')
    elif mutation=='unknown-file': write_record(trial.CONTROLLER_ROOT/'unknown.json',{})
    with pytest.raises((OSError,ValueError)):
        trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)
    assert not (trial.CONTROLLER_ROOT/'successor.json').exists()
    assert dry_run_candidate_proposal(new).status != 'ready'


@pytest.mark.linux_only
def test_concurrent_successor_selection_has_one_winner(tmp_path,monkeypatch):
    _,_,new,profile,proofs,_=family(tmp_path,monkeypatch)
    def issue(_):
        try: return trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)
        except (OSError,ValueError): return None
    with ThreadPoolExecutor(max_workers=2) as pool: outcomes=list(pool.map(issue,range(2)))
    winners=[value for value in outcomes if value is not None]
    assert len(winners)==1
    assert dry_run_candidate_proposal(winners[0]).status=='ready'
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


@pytest.mark.linux_only
@pytest.mark.parametrize('mutation',['publication-missing','publication-altered','selection-missing','grant-altered'])
def test_prepared_or_tampered_successor_is_not_usable(tmp_path,monkeypatch,mutation):
    _,_,new,profile,proofs,_=family(tmp_path,monkeypatch)
    new=trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)
    name = {'publication-missing':'successor.json','publication-altered':'successor.json',
            'selection-missing':'successor-selection.json','grant-altered':'successor-authorization.json'}[mutation]
    path=trial.CONTROLLER_ROOT/name
    if mutation.endswith('missing'): path.unlink()
    else: path.write_text('{}')
    assert dry_run_candidate_proposal(new).status!='ready'
    with pytest.raises((ValueError,OSError)):
        trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


@pytest.mark.linux_only
@pytest.mark.parametrize('kind',['empty','dangling-link'])
def test_any_predecessor_native_artifact_root_is_uncertain(tmp_path,monkeypatch,kind):
    old,_,new,profile,proofs,_=family(tmp_path,monkeypatch)
    path=old.adapter.engine_config.artifact_base_path
    if kind=='empty': path.mkdir(mode=0o700)
    else: path.symlink_to(tmp_path/'missing')
    with pytest.raises(ValueError,match='possible_execution'):
        trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)
    assert not (trial.CONTROLLER_ROOT/'successor-selection.json').exists()


@pytest.mark.linux_only
def test_failed_publication_leaves_unusable_exclusive_selection(tmp_path,monkeypatch):
    _,_,new,profile,proofs,_=family(tmp_path,monkeypatch)
    original=trial.write_record
    def fail_publication(path,value):
        if path.name=='successor.json': raise OSError('generated publication failure')
        original(path,value)
    monkeypatch.setattr(trial,'write_record',fail_publication)
    with pytest.raises(OSError): trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)
    assert (trial.CONTROLLER_ROOT/'successor-selection.json').exists()
    assert (trial.CONTROLLER_ROOT/'successor-authorization.json').exists()
    with pytest.raises(OSError): trial.load_restricted_trial_authorization(successor=True)
    with pytest.raises(ValueError): trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


@pytest.mark.linux_only
def test_matching_live_predecessor_controller_prevents_successor(tmp_path,monkeypatch):
    import subprocess
    import sys
    old,_,new,profile,proofs,_=family(tmp_path,monkeypatch)
    child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(20)',
        'tools.run_restricted_candidate',str(old.request.inputs.authority.parent)])
    try:
        with pytest.raises(ValueError,match='controller_live'):
            trial.provision_restricted_trial_successor(new,profile,account_proofs=proofs)
        assert not (trial.CONTROLLER_ROOT/'successor-selection.json').exists()
    finally:
        child.terminate();child.wait(timeout=5)


@pytest.mark.parametrize('blocker',['uncommitted','missing-offline-proof'])
def test_successor_driver_checks_offline_and_commit_before_preparation(tmp_path,monkeypatch,blocker):
    from tools import run_restricted_candidate as driver
    def check_head(head):
        if blocker=='uncommitted': raise ValueError('implementation_commit_or_clean_tree_required')
    def forbidden(*args,**kwargs): raise AssertionError('must not prepare or issue')
    monkeypatch.setattr(driver,'verify_implementation_head',check_head)
    monkeypatch.setattr(driver,'prepare_candidate_fixture',forbidden)
    with pytest.raises(ValueError,match='implementation_commit|offline_completion_proof_required'):
        driver.prepare(tmp_path/'fresh',tmp_path/'config',tmp_path/'transport',[],account_home=tmp_path/'home',
            account_root=tmp_path/'account',status_authority=tmp_path/'status',successor=True,implementation_head='a'*40)
