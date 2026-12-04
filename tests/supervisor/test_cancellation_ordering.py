"""Force STOP_ALL between the failure handler's read and transactional write."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from supervisor.demo import create_demo_fixture
from supervisor.supervisor import SupervisorCrash


@pytest.mark.parametrize('handler', ['_retry_or_block', '_block'])
def test_stop_all_wins_late_failure_transition(tmp_path, monkeypatch, handler):
    fixture = create_demo_fixture(tmp_path)
    supervisor = fixture.supervisor(crash_after_state='RUNNING')
    with pytest.raises(SupervisorCrash):
        supervisor.run(fixture.ticket)
    reached, release = threading.Event(), threading.Event()
    transition = supervisor.store.transition_task

    def interleave(task_id, target, **kwargs):
        if str(getattr(target, 'value', target)) in {'RETRYABLE', 'BLOCKED'}:
            reached.set()
            assert release.wait(10)
        return transition(task_id, target, **kwargs)

    monkeypatch.setattr(supervisor.store, 'transition_task', interleave)
    with ThreadPoolExecutor(max_workers=1) as pool:
        late = pool.submit(getattr(supervisor, handler), fixture.ticket,
            evidence=[supervisor._commit_evidence('base', fixture.base_sha)], reason='late_provider_failure')
        assert reached.wait(10)
        supervisor.stop_all()
        release.set()
        assert late.result(timeout=10) == 'STOP_ALL'
    task = supervisor.store.get_task('TS-0001')
    assert task['state'] == 'CANCELLED' and task['retry_count'] == 0
    assert supervisor.run(fixture.ticket).state == 'CANCELLED'
    assert supervisor.store.list_executions('TS-0001') == []
    assert supervisor.store.list_reviews('TS-0001') == []
    assert any(e['event_type'] == 'late_transition_suppressed'
               for e in supervisor.store.list_events(task_id='TS-0001'))


def test_failure_still_retries_without_stop(tmp_path):
    fixture = create_demo_fixture(tmp_path)
    supervisor = fixture.supervisor(crash_after_state='RUNNING')
    with pytest.raises(SupervisorCrash):
        supervisor.run(fixture.ticket)
    assert supervisor._retry_or_block(fixture.ticket,
        evidence=[supervisor._commit_evidence('base', fixture.base_sha)], reason='provider_failure') == 'provider_failure'
    task = supervisor.store.get_task('TS-0001')
    assert task['state'] == 'RETRYABLE' and task['retry_count'] == 1


@pytest.mark.linux_only
@pytest.mark.parametrize('boundary', ['implement_success', 'review_success', 'review_approval'])
def test_stop_all_rejects_late_completion_authority(tmp_path, monkeypatch, boundary):
    fixture = create_demo_fixture(tmp_path)
    supervisor = fixture.supervisor()
    reached, release = threading.Event(), threading.Event()
    method = 'record_review' if boundary == 'review_approval' else 'record_execution'
    original = getattr(supervisor.store, method)

    def interleave(*args, **kwargs):
        matches = (method == 'record_review' or kwargs.get('status') == 'succeeded'
                   and kwargs.get('role') == ('implement' if boundary == 'implement_success' else 'review'))
        if matches:
            reached.set()
            assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(supervisor.store, method, interleave)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(supervisor.run, fixture.ticket)
        assert reached.wait(10)
        supervisor.stop_all()
        release.set()
        assert running.result(timeout=10).state == 'CANCELLED'
    executions = supervisor.store.list_executions('TS-0001')
    expected = {'implement_success': [], 'review_success': ['implement'], 'review_approval': ['implement', 'review']}
    assert [e['role'] for e in executions] == expected[boundary]
    assert supervisor.store.list_reviews('TS-0001') == []
    assert supervisor.store.get_integration_result('TS-0001') is None
    assert supervisor._active_tokens == {}
    assert supervisor._git(fixture.repo, 'rev-parse', 'refs/heads/main').strip() == fixture.base_sha
    assert supervisor.run(fixture.ticket).state == 'CANCELLED'
    assert supervisor.store.list_executions('TS-0001') == executions


def test_stop_all_interleaves_actual_verification_failure_handler(tmp_path, monkeypatch):
    from copy import deepcopy
    from supervisor.demo import UPDATED_TEST
    # A real failed mock-fixture command drives _verify -> _retry_or_block.
    fixture = create_demo_fixture(tmp_path)
    plan = deepcopy(fixture.worker_plan)
    plan['writes']['greeting.py'] = 'def greet(name):\n    return "incorrect"\n'
    plan['writes']['test_greeting.py'] = UPDATED_TEST
    plan['commands'][0]['allow_failure'] = True
    supervisor = fixture.supervisor(worker_plan=plan)
    reached, release = threading.Event(), threading.Event()
    transition = supervisor.store.transition_task
    def interleave(task_id, target, **kwargs):
        if str(getattr(target, 'value', target)) == 'RETRYABLE':
            reached.set()
            assert release.wait(10)
        return transition(task_id, target, **kwargs)
    monkeypatch.setattr(supervisor.store, 'transition_task', interleave)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(supervisor.run, fixture.ticket)
        assert reached.wait(10)
        supervisor.stop_all()
        release.set()
        assert running.result(timeout=10).state == 'CANCELLED'
    assert any(t['status'] == 'failed' for t in supervisor.store.list_test_results('TS-0001'))
    assert supervisor.store.get_task('TS-0001')['retry_count'] == 0
    assert supervisor.store.list_reviews('TS-0001') == []
    assert supervisor._active_tokens == {}


@pytest.mark.parametrize('role', ['implement', 'review'])
def test_stop_all_wins_configured_provider_failure_handler(tmp_path, monkeypatch, role):
    fixture = create_demo_fixture(tmp_path)
    plans = {'worker_plan' if role == 'implement' else 'review_plan': {'outcome': 'FAILED'}}
    supervisor = fixture.supervisor(**plans)
    reached, release = threading.Event(), threading.Event()
    transition = supervisor.store.transition_task
    def interleave(task_id, target, **kwargs):
        if str(getattr(target, 'value', target)) in {'BLOCKED', 'ESCALATED', 'PROVIDER_WAIT', 'RETRYABLE'}:
            reached.set()
            assert release.wait(10)
        return transition(task_id, target, **kwargs)
    monkeypatch.setattr(supervisor.store, 'transition_task', interleave)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(supervisor.run, fixture.ticket)
        assert reached.wait(10)
        supervisor.stop_all()
        release.set()
        assert running.result(timeout=10).state == 'CANCELLED'
    assert supervisor.store.get_task('TS-0001')['retry_count'] == 0
    assert supervisor.store.list_reviews('TS-0001') == []
    assert supervisor.store.get_integration_result('TS-0001') is None
    assert supervisor._active_tokens == {}
    before = supervisor.store.list_executions('TS-0001')
    assert before[-1]['role'] == role and before[-1]['status'] != 'succeeded'
    assert supervisor.run(fixture.ticket).state == 'CANCELLED'
    assert supervisor.store.list_executions('TS-0001') == before


def test_stop_all_rejects_late_contained_test_result(tmp_path, monkeypatch):
    from state import ClaimUnavailableError
    fixture=create_demo_fixture(tmp_path)
    supervisor=fixture.supervisor(crash_after_state='SELF_TEST')
    with pytest.raises(SupervisorCrash):supervisor.run(fixture.ticket)
    reached,release=threading.Event(),threading.Event()
    original=supervisor.store._write
    def interleave(operation):
        reached.set()
        assert release.wait(10)
        return original(operation)
    result={'id':'late-contained-result','task_id':'TS-0001','stage':'candidate',
        'candidate_sha':fixture.base_sha,'test_id':'late','command':['contained-check'],
        'status':'succeeded','exit_code':0,'duration_seconds':1,
        'stdout_path':'stdout','stderr_path':'stderr','stdout_sha256':'0'*64,'stderr_sha256':'0'*64}
    with ThreadPoolExecutor(max_workers=1) as pool:
        # Interleave immediately before the transaction which must recheck ownership.
        with monkeypatch.context() as patch:
            patch.setattr(supervisor.store,'_write',interleave)
            late=pool.submit(supervisor.store.record_test_result,result,require_active=True)
            assert reached.wait(10)
        supervisor.stop_all()
        release.set()
        with pytest.raises(ClaimUnavailableError):late.result(timeout=10)
    assert supervisor.store.get_task('TS-0001')['state']=='CANCELLED'
    assert supervisor.store.list_test_results('TS-0001',stage='candidate',candidate_sha=fixture.base_sha)==[]
