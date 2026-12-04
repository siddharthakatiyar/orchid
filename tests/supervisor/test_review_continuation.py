"""State/action authority and dispatch tests. Native acceptance is tested separately."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
import uuid

import pytest

from execution.candidate import CandidateError
from execution.process.managed import write_record
from state import StateStore, InvalidTransitionError, ClaimUnavailableError
from supervisor.review_continuation import authorize_review_continuation, enforce_review_only, read_operator_authorization, select_reviewer
from supervisor.supervisor import TruthSliceSupervisor
from tests.state.test_store import evidence

CANDIDATE='b'*40


def setup(tmp_path, monkeypatch):
    import supervisor.review_continuation as module
    store=StateStore(tmp_path/'state.db')
    store.create_project('p',str(tmp_path),'main')
    store.create_task('t','p','review existing candidate','a'*40)
    store.transition_task('t','READY',evidence=evidence())
    claim=store.claim_task('t','implement-1')['claim']
    implementation=store.record_execution('t',claim['attempt_id'],role='implement',status='succeeded',
        external_id='implement-1',input_sha='a'*40,output_sha=CANDIDATE,provider_org='openai_primary_organization')
    failed=store.record_execution('t',claim['attempt_id'],role='review',status='invalid_output',
        external_id='review-t-1',input_sha=CANDIDATE,provider_org='deepseek_primary_organization')
    store.transition_task('t','BLOCKED',reason='invalid review',evidence=evidence())
    contributor=NS(snapshot_id='original-snapshot',independence_group='openai_primary_organization')
    artifact={'id':'verified','sha256':'c'*64,'path':str(tmp_path/'verification')}
    task={'task_id':'t','project_id':'p','risk':'ordinary'}
    supervisor=NS(store=store,_artifact_evidence=TruthSliceSupervisor._artifact_evidence,
        _commit_evidence=TruthSliceSupervisor._commit_evidence)
    # Unit tests substitute only expensive candidate reopening and selection;
    # transactional StateStore, lock, private authorization and dispatch guards are real.
    monkeypatch.setattr(module,'inspect_candidate',lambda *a:(store.get_task('t'),implementation,failed,contributor,artifact))
    monkeypatch.setattr(module,'select_reviewer',lambda *a:None)
    auth={'mode':'review_only/v1','purpose':'operator_review_continuation','authorization_id':uuid.uuid4().hex,
        'reason':'test operator authority','task_id':'t','candidate_sha':CANDIDATE,
        'expected_version':store.get_task('t')['version'],'failed_review_id':failed['id'],
        'contributor_snapshot_id':contributor.snapshot_id,'contributor_group':contributor.independence_group,
        'provider':'deepseek_primary','model':'deepseek-flash','reviewer_group':'deepseek_primary_organization',
        'maximum_review_calls':1,'implementation_calls':0,'retries':0,
        'expires_at':(datetime.now(UTC)+timedelta(hours=1)).isoformat()}
    path=tmp_path/'operator.json';write_record(path,auth)
    return supervisor,task,path,auth


@pytest.mark.parametrize('change', ['missing','public','expired','candidate','snapshot','version','failed','same_group','mock','writer','retry','purpose'])
def test_invalid_operator_authority_never_transitions(tmp_path,monkeypatch,change):
    supervisor,task,path,auth=setup(tmp_path,monkeypatch)
    if change=='missing':path.unlink()
    elif change=='public':path.chmod(0o644)
    else:
        fields={'expired':('expires_at','2000-01-01T00:00:00+00:00'), 'candidate':('candidate_sha','d'*40),
            'snapshot':('contributor_snapshot_id','wrong'),'version':('expected_version',999),
            'failed':('failed_review_id','wrong'),'same_group':('reviewer_group','openai_primary_organization'),
            'mock':('provider','mock'),'writer':('implementation_calls',1),'retry':('retries',1),
            'purpose':('purpose','native_review_grant')}
        key,value=fields[change];auth[key]=value;path.unlink();write_record(path,auth)
    with pytest.raises((CandidateError,InvalidTransitionError,OSError)):
        authorize_review_continuation(supervisor,task,authorization_path=path)
    assert supervisor.store.get_task('t')['state']=='BLOCKED'
    assert len(supervisor.store.list_executions('t'))==2


def test_atomic_transition_journal_and_idempotent_restart(tmp_path,monkeypatch):
    supervisor,task,path,auth=setup(tmp_path,monkeypatch)
    with pytest.raises(RuntimeError,match='injected'):
        authorize_review_continuation(supervisor,task,authorization_path=path,interrupt_after='authorization')
    assert supervisor.store.get_task('t')['state']=='BLOCKED'
    assert supervisor.store.review_continuation('t')['status']=='planned'
    supervisor.store=StateStore(supervisor.store.database_path)
    action=authorize_review_continuation(supervisor,task,authorization_path=path)
    assert action['status']=='applied'
    version=supervisor.store.get_task('t')['version']
    assert authorize_review_continuation(supervisor,task,authorization_path=path)==action
    assert supervisor.store.get_task('t')['version']==version
    assert len([e for e in supervisor.store.list_events(task_id='t') if e['from_state']=='BLOCKED' and e['to_state']=='REVIEW'])==1
    assert action['details']['review_execution_id'].startswith('review-cont-')


def test_concurrent_identical_commands_allocate_only_one_identity(tmp_path,monkeypatch):
    supervisor,task,path,auth=setup(tmp_path,monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        actions=list(pool.map(lambda _:authorize_review_continuation(supervisor,task,authorization_path=path),range(2)))
    assert actions[0]==actions[1]
    assert len([a for a in supervisor.store.list_actions('t') if a['kind']=='UNBLOCK_TASK'])==1


@pytest.mark.parametrize('mode',['PAUSED','STOPPED'])
def test_control_mode_prevents_continuation(tmp_path,monkeypatch,mode):
    supervisor,task,path,_=setup(tmp_path,monkeypatch)
    supervisor.store.set_control_mode(mode)
    with pytest.raises(CandidateError,match='control_not_running'):
        authorize_review_continuation(supervisor,task,authorization_path=path)
    assert supervisor.store.review_continuation('t') is None


def test_graph_remains_closed_and_persisted_writer_barrier_survives_resume(tmp_path,monkeypatch):
    supervisor,task,path,_=setup(tmp_path,monkeypatch)
    with pytest.raises(InvalidTransitionError):supervisor.store.transition_task('t','REVIEW',evidence=evidence())
    action=authorize_review_continuation(supervisor,task,authorization_path=path)
    supervisor.store.transition_task('t','BLOCKED',reason='simulated review failure',evidence=evidence())
    supervisor.store.set_control_mode('PAUSED');supervisor.store.set_control_mode('RUNNING')
    for state in ('READY','RUNNING','RETRYABLE'):
        with pytest.raises(InvalidTransitionError):supervisor.store.transition_task('t',state,evidence=evidence())
    with pytest.raises(ClaimUnavailableError):supervisor.store.claim_task('t','new-writer')
    for role in ('implement','revise'):
        with pytest.raises(CandidateError,match='writer_forbidden'):enforce_review_only(supervisor,task,role=role)
    with pytest.raises(CandidateError,match='dispatch_binding'):
        enforce_review_only(supervisor,task,role='review',execution='review-t-1',candidate=CANDIDATE)
    assert authorize_review_continuation(supervisor,task,authorization_path=path)==action
    assert supervisor.store.get_task('t')['state']=='BLOCKED'


def test_unrelated_authority_cannot_replace_pending_intent(tmp_path,monkeypatch):
    supervisor,task,path,auth=setup(tmp_path,monkeypatch)
    with pytest.raises(RuntimeError):authorize_review_continuation(supervisor,task,authorization_path=path,interrupt_after='authorization')
    auth['authorization_id']=uuid.uuid4().hex
    another=tmp_path/'another.json';write_record(another,auth)
    with pytest.raises(CandidateError,match='already_pending'):
        authorize_review_continuation(supervisor,task,authorization_path=another)


def test_operator_authority_cannot_be_changed_after_commit(tmp_path,monkeypatch):
    supervisor,task,path,auth=setup(tmp_path,monkeypatch)
    authorize_review_continuation(supervisor,task,authorization_path=path)
    auth['reason']='different';path.unlink();write_record(path,auth)
    with pytest.raises(CandidateError,match='authority_changed'):
        authorize_review_continuation(supervisor,task,authorization_path=path)

@pytest.mark.parametrize('violation',['expired','wrong_candidate','wrong_execution','wrong_contributor','wrong_purpose','same_group','valid'])
def test_separate_native_grant_is_exact_and_single_use(tmp_path,monkeypatch,violation):
    from providers.opencode_review import issue_continuation_review_authorization
    from tests.supervisor.test_opencode_review import setup_selection
    route,supervisor,task,prepared,worker,grants=setup_selection(tmp_path,monkeypatch)
    route.validate_selection(supervisor,task,prepared,worker)
    binding=grants[0]
    identity=uuid.uuid4().hex
    binding.update(continuation_id='review-continuation:'+identity,execution_id='review-cont-'+identity)
    auth=dict(mode='review_only/v1',authorization_id=identity,reason='FAKE native grant test',
        purpose='native_review_grant',api_billing_approved=True,simulation=True,
        provider='deepseek_primary',model='deepseek-flash',reviewer_group='deepseek_primary_organization',
        maximum_review_calls=1,implementation_calls=0,retries=0,
        expires_at=(datetime.now(UTC)+timedelta(hours=1)).isoformat(),
        **{k:binding[k] for k in ('task_id','execution_id','candidate_sha','contributor_snapshot_id','contributor_group','continuation_id')})
    if violation=='expired':auth['expires_at']='2000-01-01T00:00:00+00:00'
    if violation=='wrong_candidate':auth['candidate_sha']='f'*40
    if violation=='wrong_execution':auth['execution_id']='review-t-1'
    if violation=='wrong_contributor':auth['contributor_snapshot_id']='another-snapshot'
    if violation=='wrong_purpose':auth['purpose']='operator_review_continuation'
    if violation=='same_group':binding['contributor_group']='deepseek_primary_organization';auth['contributor_group']=binding['contributor_group']
    owner=tmp_path/'native-owner.json';write_record(owner,auth)
    binding['owner_authority_sha256']=read_operator_authorization(owner)[1]
    grant=tmp_path/binding['execution_id']
    if violation!='valid':
        with pytest.raises(ValueError):issue_continuation_review_authorization(binding,grant,owner)
        assert not grant.exists()
    else:
        issue_continuation_review_authorization(binding,grant,owner)
        with pytest.raises(FileExistsError):issue_continuation_review_authorization(binding,grant,owner)
        assert (grant/'authorization.json').exists()

@pytest.mark.parametrize('point',['planned','applied'])
def test_stop_all_cancels_continuation_and_resume_cannot_reopen(tmp_path,monkeypatch,point):
    import threading
    from contracts import CancellationToken
    supervisor,task,path,_=setup(tmp_path,monkeypatch)
    if point=='planned':
        with pytest.raises(RuntimeError):
            authorize_review_continuation(supervisor,task,authorization_path=path,interrupt_after='authorization')
    else:
        authorize_review_continuation(supervisor,task,authorization_path=path)
    token=CancellationToken()
    supervisor._token_lock=threading.Lock();supervisor._active_tokens={'review':token}
    TruthSliceSupervisor.stop_all(supervisor)
    assert token.cancelled
    assert supervisor.store.get_task('t')['state']=='CANCELLED'
    TruthSliceSupervisor.resume(supervisor)
    if point=='planned':
        with pytest.raises(CandidateError):authorize_review_continuation(supervisor,task,authorization_path=path)
    else:
        authorize_review_continuation(supervisor,task,authorization_path=path)
    assert supervisor.store.get_task('t')['state']=='CANCELLED'
    assert len(supervisor.store.list_executions('t'))==2


def test_fresh_review_gateway_preserves_writer_and_historical_composition():
    from supervisor.review_continuation import fresh_review_composition
    from providers.registry import ProviderRegistry
    from providers.gateway import ProviderGateway
    from providers.composition import ConfiguredMockComposition
    registry=ProviderRegistry();writer=object();old_review=object()
    registry.register('writer',writer);registry.register('deepseek_primary',old_review)
    original=ConfiguredMockComposition(registry,ProviderGateway(registry),{}, {})
    fresh=fresh_review_composition(original)
    assert fresh.registry.get('writer') is writer
    assert fresh.registry.get('deepseek_primary') is None
    assert original.registry.get('deepseek_primary') is old_review
    assert fresh.gateway is not original.gateway
