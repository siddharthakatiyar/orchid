"""Deterministic qualification/selection tests; never a live provider call."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
import json

import pytest

from config import (AdapterCapabilityView, build_ready_availability_view, build_resolved_control_plane_config,
                    load_configuration, resolve_execution_target, RouteExhaustedDecision)
from config.schema import ContributorIdentity, LogicalRole, LifecycleRole, ExecutionRoutingRequest
from contracts import WorkerInput
from contracts.review_report import reserve_review_report
from execution.candidate import CandidateError
from execution.process.managed import write_record
from providers.opencode_review_runtime import CANDIDATE, TASK, EXECUTION
from providers.registry import ProviderRegistry
from supervisor.opencode_review import IndependentReviewContinuation
from supervisor.configured_execution import ConfiguredExecutionService
from tools.run_independent_review import CONFIG, compose


def resolved_target(contributor_group='openai_primary_organization', adapters=('opencode_v1',)):
    resolved=build_resolved_control_plane_config(load_configuration(CONFIG,environment={},runtime_override_path=None),reload_generation=0)
    contributor=ContributorIdentity('original-snapshot',LogicalRole.IMPLEMENTATION_WORKER,'codex_cli',
                                     'openai_primary',contributor_group,'openai_general')
    request=ConfiguredExecutionService.routing_request(None, execution_id=EXECUTION,project_id='truth-slice-demo',
        lifecycle_role=LifecycleRole.REVIEW,risk='ordinary',contributors=(contributor,))
    capabilities=AdapterCapabilityView(frozenset(adapters))
    target=resolve_execution_target(resolved.config,request,build_ready_availability_view(resolved.config,capabilities),capabilities)
    return resolved,target,contributor


def test_actual_config_selects_independent_api_route_without_writer_adapter():
    resolved,target,contributor=resolved_target()
    assert not isinstance(target,RouteExhaustedDecision)
    assert target.native_model_id=='deepseek-flash' and target.billing_mode.value=='api'
    assert target.independence_group!=contributor.independence_group
    composition=compose(resolved)
    assert set(composition.active_routes)=={'standard_reviewer:deepseek_exact_review'}
    assert not composition.registry.names()


@pytest.mark.parametrize('group,adapters',[('deepseek_primary_organization',('opencode_v1',)),('openai_primary_organization',())])
def test_same_group_or_missing_adapter_exhausts(group,adapters):
    assert isinstance(resolved_target(group,adapters)[1],RouteExhaustedDecision)


def setup_selection(tmp_path,monkeypatch):
    import supervisor.opencode_review as module
    _,target,contributor=resolved_target()
    source=tmp_path/'worktree';source.mkdir()
    for name in ('greeting.py','test_greeting.py','README.md'):(source/name).write_text('synthetic source\n')
    task={'task_id':TASK,'base_sha':'a'*40,'required_report':{'relative_path':'.orchid/worker-output.json'}}
    worker=WorkerInput(EXECUTION,task,source,source,{},('filesystem.read',),180,1,
                       role='review',input_sha=CANDIDATE,candidate_sha=CANDIDATE)
    route=IndependentReviewContinuation(tmp_path/'candidate',checks=(NS(check_id='unit'),),review_root=tmp_path/'review',
        qualification=tmp_path/'qualification',account_status=tmp_path/'account',owner_authority=tmp_path/'owner')
    route.owner_authority.write_text('owner-approved synthetic fixture')
    write_record(route.account_status,{'account':{'synthetic':True},'model':'deepseek-flash','eligible':True,
        'generation_calls':0,'expires_at':(datetime.now(UTC)+timedelta(hours=1)).isoformat()})
    inputs=NS(git=NS(text=lambda *a:'b'*40,read_object=lambda *a,**kw:b'synthetic source\n'))
    monkeypatch.setattr(route,'verify',lambda task:(inputs,'old-implementation',{'observed_head_sha':CANDIDATE}))
    monkeypatch.setattr(module,'verify_qualification',lambda p:'qualified')
    monkeypatch.setattr(module,'account_identity',lambda:({'synthetic':True},'fake'))
    monkeypatch.setattr(module,'runtime_identity',lambda:{'synthetic':True})
    monkeypatch.setattr(module,'load_stage',lambda *a:{'status':'passed','candidate_sha':CANDIDATE})
    grants=[];monkeypatch.setattr(module,'issue_review_authorization',grants.append)
    snapshot=NS(snapshot_id='review-snapshot')
    service=NS(load_verified_snapshot=lambda sid:snapshot,contributor_from_execution=lambda e:contributor,
               composition=NS(registry=ProviderRegistry()))
    (tmp_path/'artifacts').mkdir(mode=0o700)
    reserved=reserve_review_report(tmp_path/'artifacts'/'review-reports')
    supervisor=NS(configured_execution=service,_latest_execution=lambda *a,**kw:{},
                  review_report_path={EXECUTION:reserved}.__getitem__)
    prepared=NS(selected_target=target,snapshot=snapshot,snapshot_artifact={'sha256':'snapshot-hash'})
    return route,supervisor,task,prepared,worker,grants


def test_prepared_grant_binds_source_prompt_snapshot_and_account(tmp_path,monkeypatch):
    route,supervisor,task,prepared,worker,grants=setup_selection(tmp_path,monkeypatch)
    route.validate_selection(supervisor,task,prepared,worker)
    assert len(grants)==1 and grants[0]['snapshot_sha256']=='snapshot-hash'
    # the binding names the private destination the supervisor reserved for this dispatch, outside the checkout
    reserved=Path(grants[0]['output_path'])
    assert reserved.parent.parent==(tmp_path/'artifacts'/'review-reports').resolve() and reserved.parent.is_dir()
    assert worker.worktree_path not in reserved.parents
    assert grants[0]['account']=={'synthetic':True}
    assert set(grants[0]['view'])=={'greeting.py','test_greeting.py','README.md'}
    prompt=json.loads((route.review_root/'prompt.txt').read_text())
    assert prompt['trusted_checks']['unit']['status']=='passed'
    assert supervisor.configured_execution.composition.registry.names()==('deepseek_primary',)


@pytest.mark.parametrize('failure',['mock','same_group','wrong_candidate','writer','failed_check','source_tamper','ineligible_account'])
def test_no_grant_on_invalid_selection_or_evidence(tmp_path,monkeypatch,failure):
    import supervisor.opencode_review as module
    route,supervisor,task,prepared,worker,grants=setup_selection(tmp_path,monkeypatch)
    if failure=='mock':prepared.selected_target=replace(prepared.selected_target,provider_alias='mock_provider')
    if failure=='same_group':prepared.selected_target=replace(prepared.selected_target,independence_group='openai_primary_organization')
    if failure=='wrong_candidate':worker=replace(worker,candidate_sha='f'*40)
    if failure=='writer':worker=replace(worker,role='implement')
    if failure=='failed_check':monkeypatch.setattr(module,'load_stage',lambda *a:{'status':'failed','candidate_sha':CANDIDATE})
    if failure=='source_tamper':(worker.worktree_path/'greeting.py').write_text('modified')
    if failure=='ineligible_account':
        data=json.loads(route.account_status.read_text());data['eligible']=False;route.account_status.write_text(json.dumps(data))
    with pytest.raises(CandidateError):route.validate_selection(supervisor,task,prepared,worker)
    assert not grants and not supervisor.configured_execution.composition.registry.names()


@pytest.mark.parametrize('failure',['missing','altered','consumed'])
def test_adapter_refuses_missing_altered_or_consumed_grant(tmp_path,monkeypatch,failure):
    import providers.opencode_review as module
    from contracts import ProviderRequest
    route,supervisor,task,prepared,worker,grants=setup_selection(tmp_path,monkeypatch)
    route.validate_selection(supervisor,task,prepared,worker)
    adapter=supervisor.configured_execution.composition.registry.get('deepseek_primary')
    grant=tmp_path/'fixed-grant';grant.mkdir()
    monkeypatch.setattr(module,'GRANT_ROOT',grant)
    if failure!='missing':
        write_record(grant/'authorization.json',{'binding':{} if failure=='altered' else grants[0]})
    if failure=='consumed':write_record(grant/'reservation.json',{'allowance_reusable':False})
    request=ProviderRequest(EXECUTION,worker,'deepseek_primary',output_path=grants[0]['output_path'])
    result=adapter.preflight_for_request(request)
    assert result.status=='misconfigured'
    assert not (grant/'disposition.json').exists()


def test_prompt_distinguishes_candidate_context_from_reviewer_work(tmp_path,monkeypatch):
    route,supervisor,task,prepared,worker,grants=setup_selection(tmp_path,monkeypatch)
    route.validate_selection(supervisor,task,prepared,worker)
    prompt=json.loads((route.review_root/'prompt.txt').read_text())
    text=prompt['instruction']
    for instruction in ('files YOU changed','commits YOU created','changed_files: []','commit_shas: []',
                        'both input_sha and head_sha','must not modify repository files or create commits',
                        'Do not copy candidate file lists','no mandatory fields omitted','do not fabricate findings'):
        assert instruction in text
    assert prompt['output_template']['changed_files']==[]
    assert prompt['output_template']['commit_shas']==[]
    assert prompt['output_template']['head_sha']==CANDIDATE
    assert prompt['output_template']['input_sha']==CANDIDATE
