"""Real offline candidate lifecycle, interrupted only at durable boundaries."""
import os
from pathlib import Path
import tempfile

import pytest

from execution.candidate_completion import CandidateCompletionBridge, HandoffInterrupted
from supervisor.supervisor import SupervisorCrash
from tools.probe_supervisor_candidate import prepare, run

pytestmark = pytest.mark.linux_only

TRANSPORT = Path(os.environ.get('ORCHID_TRANSPORT_EVIDENCE_ROOT',
    str(Path.home()/'.orchid-combined-20260923/final/ordinary/transport')))


def test_supervisor_candidate_restart_boundaries(monkeypatch):
    parent=Path(tempfile.mkdtemp(prefix='supervisor-candidate-',
        dir=os.environ.get('ORCHID_NATIVE_TEST_ROOT',str(Path.home()))))
    root=parent/'proof'
    supervisor,task=prepare(root,TRANSPORT,crash_after_state='RUNNING')
    with pytest.raises(SupervisorCrash):supervisor.run(task)
    assert supervisor.store.list_executions(task['task_id'])==[]
    supervisor,task=prepare(root,TRANSPORT,reopen=True)
    complete=CandidateCompletionBridge.complete
    with monkeypatch.context() as patch:
        def interrupt(bridge,operation_id,**kwargs):
            return complete(bridge,operation_id,**kwargs,interrupt_after='report')
        patch.setattr(CandidateCompletionBridge,'complete',interrupt)
        with pytest.raises(HandoffInterrupted):supervisor.run(task)
    assert supervisor.store.list_executions(task['task_id'])==[]
    supervisor,task=prepare(root,TRANSPORT,reopen=True)
    with monkeypatch.context() as patch:
        def interrupt_completion(bridge,operation_id,**kwargs):
            return complete(bridge,operation_id,**kwargs,interrupt_after='completion')
        patch.setattr(CandidateCompletionBridge,'complete',interrupt_completion)
        with pytest.raises(HandoffInterrupted):supervisor.run(task)
    assert len(supervisor.store.list_executions(task['task_id']))==1
    for state in ('SELF_TEST','REVIEW'):
        supervisor,task=prepare(root,TRANSPORT,reopen=True,crash_after_state=state)
        with pytest.raises(SupervisorCrash):supervisor.run(task)
        assert len(supervisor.store.list_executions(task['task_id']))==1
    supervisor,task=prepare(root,TRANSPORT,reopen=True)
    record=supervisor.store.record_review
    with monkeypatch.context() as patch:
        def interrupt_review(*args,**kwargs):
            record(*args,**kwargs)
            raise SupervisorCrash('review persisted')
        patch.setattr(supervisor.store,'record_review',interrupt_review)
        with pytest.raises(SupervisorCrash):supervisor.run(task)
    assert len(supervisor.store.list_reviews(task['task_id']))==1
    supervisor,task=prepare(root,TRANSPORT,reopen=True,crash_after_state='INTEGRATION')
    with pytest.raises(SupervisorCrash):supervisor.run(task)
    supervisor,task=prepare(root,TRANSPORT,reopen=True)
    record=supervisor.integrator._record
    with monkeypatch.context() as patch:
        def interrupt_integration(*args,**kwargs):
            if args[7]:raise SupervisorCrash('main published before integration receipt')
            return record(*args,**kwargs)
        patch.setattr(supervisor.integrator,'_record',interrupt_integration)
        with pytest.raises(SupervisorCrash):supervisor.run(task)
    assert supervisor.store.get_integration_result(task['task_id']) is None
    proof=run(root,TRANSPORT,reopen=True)
    assert proof['invocation_count']==2 and proof['review_count']==1
    assert proof['implementation_sha']==proof['reviewed_sha']==proof['integrated_sha']
    supervisor,task=prepare(root,TRANSPORT,reopen=True)
    before=supervisor.store.list_events(task_id=task['task_id'])
    assert supervisor.run(task).state=='DONE'
    assert supervisor.store.list_events(task_id=task['task_id'])==before

    # Adversarial reopening uses only this newly owned disposable fixture.
    from execution.candidate import CandidateError
    from execution.candidate_test_completion import load_stage
    from supervisor.candidate_execution import reopen_supervisor_candidate
    inputs,op,_=supervisor.offline_candidate.verify(task)
    assignment=load_stage(inputs,op,'assignment')
    report=Path(assignment['worktree_record']['path'])/'.orchid/worker-output.json'
    for artifact in ('assignment','test-disposition','contained-result-independent-acceptance'):
        path=Path(inputs.store.get_artifact(inputs._artifact_id(op,artifact))['path'])
        original=path.read_bytes()
        try:
            path.write_bytes(original+b' ')
            with pytest.raises(CandidateError):supervisor.offline_candidate.verify(task)
        finally:path.write_bytes(original)
    original=report.read_bytes()
    try:
        report.write_bytes(original+b' ')
        with pytest.raises(CandidateError):supervisor.offline_candidate.verify(task)
    finally:report.write_bytes(original)
    reviews=supervisor.store.list_reviews(task['task_id'])
    for change in ({'candidate_sha':task['base_sha']},{'blocking_count':1}):
        with monkeypatch.context() as patch:
            patch.setattr(supervisor.store,'list_reviews',lambda _: [{**reviews[0],**change}])
            with pytest.raises(CandidateError):supervisor.offline_candidate.review_evidence(task)
    executions=supervisor.store.list_executions(task['task_id'])
    group=next(e['provider_org'] for e in executions if e['role']=='implement')
    with monkeypatch.context() as patch:
        patch.setattr(supervisor.store,'list_executions',lambda _: [
            {**e,'provider_org':group} if e['role']=='review' else e for e in executions])
        with pytest.raises(CandidateError):supervisor.offline_candidate.review_evidence(task)
    branch=assignment['branch']
    inputs.git.run('update-ref',branch,task['base_sha'],proof['implementation_sha'])
    try:
        with pytest.raises(CandidateError):supervisor.offline_candidate.verify(task)
    finally:inputs.git.run('update-ref',branch,proof['implementation_sha'],task['base_sha'])
    assert reopen_supervisor_candidate(supervisor,task)==proof


def test_uncertain_candidate_invocation_is_not_redispatched(monkeypatch):
    parent=Path(tempfile.mkdtemp(prefix='supervisor-uncertain-',
        dir=os.environ.get('ORCHID_NATIVE_TEST_ROOT',str(Path.home()))))
    root=parent/'proof'
    supervisor,task=prepare(root,TRANSPORT)
    calls=[]
    def uncertain(*args,**kwargs):
        calls.append('invocation entered')
        raise SupervisorCrash('invocation outcome uncertain')
    monkeypatch.setattr(supervisor.offline_candidate,'invoke',uncertain)
    with pytest.raises(SupervisorCrash):supervisor.run(task)
    supervisor,task=prepare(root,TRANSPORT,reopen=True)
    monkeypatch.setattr(supervisor.offline_candidate,'invoke',uncertain)
    outcome=supervisor.run(task)
    assert outcome.state=='ESCALATED'
    assert calls==['invocation entered']
    executions=supervisor.store.list_executions(task['task_id'])
    assert not any(e['status']=='succeeded' for e in executions)
    assert len([a for a in supervisor.store.list_artifacts(task['task_id'])
                if a['kind']=='provider_invocation'])==1
    assert supervisor.store.list_reviews(task['task_id'])==[]


@pytest.mark.parametrize('boundary',['verification','main_ref'])
def test_rejected_candidate_cannot_advance(monkeypatch,boundary):
    from execution.candidate import CandidateError
    parent=Path(tempfile.mkdtemp(prefix='supervisor-rejected-',
        dir=os.environ.get('ORCHID_NATIVE_TEST_ROOT',str(Path.home()))))
    root=parent/'proof'
    state='SELF_TEST' if boundary=='verification' else 'INTEGRATION'
    supervisor,task=prepare(root,TRANSPORT,crash_after_state=state)
    with pytest.raises(SupervisorCrash):supervisor.run(task)
    inputs,op,_=supervisor.offline_candidate.verify(task)
    if boundary=='verification':
        artifact=inputs.store.get_artifact(inputs._artifact_id(op,'contained-result-independent-acceptance'))
        path=Path(artifact['path']);path.write_bytes(path.read_bytes()+b' ')
    else:
        # A controller-created conflicting main commit is never model provenance.
        tree=inputs.git.text('rev-parse',task['base_sha']+'^{tree}')
        import subprocess
        conflict=subprocess.run(['/usr/bin/git','-C',str(inputs.git.repository),'commit-tree',tree,'-p',task['base_sha']],
            input='External main movement\n',text=True,capture_output=True,check=True).stdout.strip()
        inputs.git.run('update-ref','refs/heads/'+task['default_branch'],conflict,task['base_sha'])
    outcome=supervisor.run(task)
    assert outcome.state=='BLOCKED'
    assert supervisor.store.get_integration_result(task['task_id']) is None
    assert not any(a['kind']=='MARK_DONE' for a in supervisor.store.list_actions(task['task_id']))
    if boundary=='verification':assert supervisor.store.list_reviews(task['task_id'])==[]
    supervisor.stop_all()
    with pytest.raises(CandidateError):CandidateCompletionBridge(inputs,supervisor).complete(op)
    assert supervisor.store.get_task(task['task_id'])['state']=='CANCELLED'
