"""C2 uses public qualification/dispatch with an intercepted native boundary."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import threading

import pytest

from config import load_configuration, build_resolved_control_plane_config
from contracts import CancellationToken
from execution.candidate_demo import prepare_candidate_fixture
from execution.candidate_proposal import prepare_candidate_proposal, dry_run_candidate_proposal
from execution.process.managed import read_record, write_record
from providers import codex_trial_authorization as trial
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile, build_proposal_prompt
from tests.providers.test_restricted_trial_authorization import native_fixture, intercept, invoke
from tools import run_restricted_candidate as driver


def second_fixture(tmp_path, monkeypatch, *, issue=True):
    old, old_profile, evidence, proofs = native_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(trial, 'SECOND_TRIAL_ROOT', tmp_path/'controller'/'second-fixed-approval')
    calls = intercept(monkeypatch, old, old_profile)
    invoke(old)
    assert len(calls) == 1
    baseline = {p.name:p.read_bytes() for p in trial.CONTROLLER_ROOT.iterdir()}
    inputs, source = prepare_candidate_fixture(tmp_path/'second', operation_id='trial-two')
    resolved = build_resolved_control_plane_config(load_configuration(driver.SECOND_TRIAL_CONFIGURATION,
        environment={}, runtime_override_path=None), reload_generation=0)
    qualification = inputs.authority/'qualification.json';write_record(qualification, evidence)
    engine = replace(old.adapter.engine_config, qualification_path=qualification)
    new = prepare_candidate_proposal(inputs=inputs, source=source, resolved=resolved,
        engine_config=engine, capabilities=old.adapter.capabilities, managed=True,
        runtime_mode='persistent_account_v1', account_status_authority=tmp_path/'status')
    scratch = CodexInvocationScratch.create(scratch_base=new.adapter.engine_config.scratch_base_path,
        invocation_id='profile', worktree_path=Path(source.directory))
    profile = build_candidate_profile(source=source, scratch=scratch, runtime_paths=(engine.binary_path,))
    if issue:
        new = trial.provision_second_trial(new, profile, account_proofs=proofs)
    return old, new, profile, proofs, baseline


@pytest.mark.linux_only
def test_second_trial_public_dispatch_and_first_family_remains_consumed(tmp_path, monkeypatch):
    old, new, profile, proofs, baseline = second_fixture(tmp_path, monkeypatch)
    assert new.prepared.selected_target.timeout_seconds == 180
    for _ in range(3): assert dry_run_candidate_proposal(new).status == 'ready'
    assert not (trial.SECOND_TRIAL_ROOT/'reservation.json').exists()
    assert dry_run_candidate_proposal(old).status != 'ready'
    assert invoke(old).proposal is None
    calls = intercept(monkeypatch, new, profile)
    result = invoke(new)
    assert len(calls) == 1 and result.proposal is None
    assert (trial.SECOND_TRIAL_ROOT/'reservation.json').is_file()
    assert not read_record(trial.SECOND_TRIAL_ROOT/'disposition.json')['allowance_reusable']
    inputs, source = new.request.inputs, new.request.source
    intent = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'proposal-intent'))['payload']
    trial.verify_authorization_link(inputs, source, intent, terminal=True)
    loaded = trial.load_restricted_trial_authorization(second_trial=True)
    assert trial.authorization_reference(loaded) == trial.authorization_reference(new.request.authorization)
    restarted = replace(new, request=replace(new.request, authorization=loaded))
    assert invoke(restarted).proposal is None and len(calls) == 1
    assert {p.name:p.read_bytes() for p in trial.CONTROLLER_ROOT.iterdir()} == baseline
    with pytest.raises((ValueError, OSError)):
        trial.provision_second_trial(new, profile, account_proofs=proofs)
    prompt = (Path(intent['artifacts']['prompt.txt']['path'])).read_text()
    assert '/usr/bin/python3' in prompt and '`python` is not provided' in prompt
    assert 'Orchid runs the required checks after trusted finalization.' in prompt
    assert 'names = (' not in prompt


@pytest.mark.linux_only
def test_concurrent_second_issue_has_exactly_one_usable_grant(tmp_path, monkeypatch):
    _, new, profile, proofs, _ = second_fixture(tmp_path, monkeypatch, issue=False)
    def issue(_):
        try: return trial.provision_second_trial(new, profile, account_proofs=proofs)
        except (ValueError, OSError): return None
    with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(issue, range(2)))
    winners=[x for x in results if x is not None]
    assert len(winners) == 1 and dry_run_candidate_proposal(winners[0]).status == 'ready'
    assert sorted(p.name for p in trial.SECOND_TRIAL_ROOT.iterdir()) == ['authorization.json']


@pytest.mark.linux_only
@pytest.mark.parametrize('mutation', ['task','source','invocation','snapshot','model','budget','first-scope',
                                     'caller-object','caller-json','arbitrary-root','stop-all','grant-missing'])
def test_second_scope_rejects_mismatched_request(tmp_path, monkeypatch, mutation):
    _, new, profile, _, _ = second_fixture(tmp_path, monkeypatch)
    request=new.request
    if mutation in ('task','source','invocation'):
        key={'task':'task_id','source':'directory','invocation':'operation_id'}[mutation]
        value='other'
        if mutation=='source':
            other=tmp_path/'other';other.mkdir();value=str(other)
        request=replace(request, source=replace(request.source, **{key:value}))
    elif mutation=='snapshot': request=replace(request, snapshot=replace(request.snapshot,snapshot_id='cfgsnap-v1-'+'0'*64))
    elif mutation=='model': new.adapter.selected_target=replace(new.adapter.selected_target,native_model_id='other')
    elif mutation=='budget': new.adapter.selected_target=replace(new.adapter.selected_target,timeout_seconds=90)
    elif mutation=='first-scope': request=replace(request,authorization=replace(request.authorization,second_trial=False))
    elif mutation=='caller-object': request=replace(request,authorization=trial.RestrictedTrialAuthorization(request.authorization.record_sha256,second_trial=True))
    elif mutation=='caller-json': request=replace(request,authorization={'owner_approval_reference':trial.SECOND_APPROVAL_REFERENCE})
    elif mutation=='arbitrary-root':
        reference={**trial.authorization_reference(request.authorization),'path':str(tmp_path/'arbitrary/authorization.json')}
        with pytest.raises(ValueError): trial._authorization_from_reference(reference)
        return
    elif mutation=='stop-all': request.inputs.store.set_control_mode('STOPPED')
    else: (trial.SECOND_TRIAL_ROOT/'authorization.json').unlink()
    new=replace(new,request=request)
    monkeypatch.setattr(new.adapter.process_runner,'start',lambda *a,**k:pytest.fail('unexpected dispatch'))
    assert dry_run_candidate_proposal(new).status != 'ready'
    assert invoke(new).proposal is None
    assert not (trial.SECOND_TRIAL_ROOT/'reservation.json').exists()


@pytest.mark.linux_only
@pytest.mark.parametrize('when', ['before-invocation','before-release','concurrent'])
def test_second_reservation_cancellation_and_concurrency(tmp_path,monkeypatch,when):
    _,new,profile,_,_=second_fixture(tmp_path,monkeypatch)
    token=CancellationToken()
    if when=='before-invocation':
        token.cancel();calls=intercept(monkeypatch,new,profile)
        assert invoke(new,token).proposal is None and calls==[]
        assert not (trial.SECOND_TRIAL_ROOT/'reservation.json').exists()
    elif when=='before-release':
        calls=intercept(monkeypatch,new,profile,cancel=token)
        assert invoke(new,token).proposal is None and len(calls)==1
        assert not (trial.SECOND_TRIAL_ROOT/'release-authorized.json').exists()
        assert invoke(new).proposal is None and len(calls)==1
    else:
        gate=(threading.Event(),threading.Event());calls=intercept(monkeypatch,new,profile,gate=gate)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(invoke,new);assert gate[0].wait(10)
            other=pool.submit(invoke,new).result(timeout=10);gate[1].set();first.result(timeout=10)
        assert other.proposal is None and len(calls)==1


@pytest.mark.linux_only
def test_second_issuance_rejects_old_budget_without_publication(tmp_path,monkeypatch):
    old,_,_,proofs,_=second_fixture(tmp_path,monkeypatch,issue=False)
    # The original fixture's valid source/profile is still intact; its short
    # deadline cannot be turned into the specifically approved 180-second trial.
    scratch=CodexInvocationScratch.create(scratch_base=old.adapter.engine_config.scratch_base_path,
        invocation_id='budget-check',worktree_path=Path(old.request.source.directory))
    profile=build_candidate_profile(source=old.request.source,scratch=scratch,
        runtime_paths=(old.adapter.engine_config.binary_path,))
    with pytest.raises(ValueError,match='second_budget_required'):
        trial.provision_second_trial(old,profile,account_proofs=proofs)
    assert not trial.SECOND_TRIAL_ROOT.exists()


@pytest.mark.parametrize('blocker',['existing-scope','uncommitted','missing-offline-proof','wrong-config'])
def test_second_driver_blocks_before_provisioning(tmp_path,monkeypatch,blocker):
    scope=tmp_path/'controller';monkeypatch.setattr(driver,'SECOND_TRIAL_ROOT',scope)
    if blocker=='existing-scope': scope.mkdir()
    def head(_):
        if blocker=='uncommitted': raise ValueError('implementation_commit_or_clean_tree_required')
    monkeypatch.setattr(driver,'verify_implementation_head',head)
    monkeypatch.setattr(driver,'prepare_candidate_fixture',lambda *a,**k:pytest.fail('must stop before preparation'))
    with pytest.raises(ValueError):
        driver.prepare(tmp_path/'fresh',tmp_path/'wrong' if blocker=='wrong-config' else driver.SECOND_TRIAL_CONFIGURATION,
            tmp_path/'transport',[],account_home=tmp_path/'home',account_root=tmp_path/'account',
            status_authority=tmp_path/'status',second_trial=True,implementation_head='a'*40)


@pytest.mark.linux_only
def test_second_configuration_changes_only_the_candidate_budget(tmp_path,monkeypatch):
    from config.schema import to_primitive
    old,new,_,_,_=second_fixture(tmp_path,monkeypatch)
    old_config=to_primitive(load_configuration(old.request.inputs.authority/'proposal-smoke.yaml',
        environment={},runtime_override_path=None).config)
    new_config=to_primitive(load_configuration(driver.SECOND_TRIAL_CONFIGURATION,
        environment={},runtime_override_path=None).config)
    old_budget=old_config['roles']['implementation_worker']['candidates']['candidate_proposal']['timeout_seconds']
    assert old_budget==3
    old_config['roles']['implementation_worker']['candidates']['candidate_proposal']['timeout_seconds']=180
    assert old_config==new_config
    target=new.prepared.selected_target
    assert target.native_model_id=='gpt-5.6-luna' and target.billing_mode.value=='subscription'
    assert target.timeout_seconds==180 and target.credential_env_refs==()
    assert old.prepared.selected_target.timeout_seconds==3
