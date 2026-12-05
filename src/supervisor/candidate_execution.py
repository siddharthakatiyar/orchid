"""Opt-in local-mock candidate composition for the existing supervisor lifecycle."""
from dataclasses import replace
from pathlib import Path

from contracts import validate_worker_output
from execution.candidate import CandidateInputs, CandidateError, CandidateFile
from execution.candidate_checks import CandidateTestView, CheckObservation, python_check_command
from execution.candidate_completion import CandidateCompletionBridge
from execution.candidate_contained import QualifiedFixtureRunner
from execution.candidate_proposal import run_candidate_proposal
from execution.candidate_test_completion import load_stage, verify_contained_completion
from git.candidate import CandidateGit
from providers.codex_launch import qualified_offline_native, CURRENT_OFFLINE_QUALIFICATION


class OfflineCandidateExecution:
    """Explicit, one-commit route; never a fallback for ordinary mock execution.

    operation_factory prepares the deterministic mock adapter using the supplied
    persisted selection. All admission, Git, completion and test APIs are real.
    """
    def __init__(self, root, *, operation_factory, checks, read_scope):
        self.root = Path(root).resolve()
        self.operation_factory = operation_factory
        self.checks = tuple(checks)
        self.read_scope = tuple(read_scope)
        self.operations = {}

    def attach(self, supervisor):
        if self.root == supervisor.repo_path or supervisor.repo_path in self.root.parents:
            raise CandidateError('candidate_route_external_root_required')
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        supervisor.worktrees.worktree_root = self.root/'assigned'
        supervisor.verifier.contained_tests = self.run_tests
        supervisor.integrator.exact_candidate = True
        self.supervisor = supervisor

    def inputs(self, task, execution):
        authority = self.root/execution/'authority'
        authority.mkdir(mode=0o700, parents=True, exist_ok=True)
        return CandidateInputs(task=task, store=self.supervisor.store,
            git=CandidateGit(self.supervisor.repo_path, authority), authority=authority)

    def validate_selection(self, supervisor, task, prepared, worker):
        if prepared.snapshot.selection['provider_family'] != 'local_mock':
            raise CandidateError('candidate_route_requires_mock_provider')

    def validate_operation(self, operation):
        pass

    def bind(self, bridge, source, operation):
        bridge.bind(source, operation.prepared.snapshot)

    def prepare_source(self, inputs, execution):
        return inputs.prepare(operation_id=execution,
            directory=inputs.authority.parent/'editable', read_scope=self.read_scope)

    def prepare(self, supervisor, task, prepared, worker):
        self.validate_selection(supervisor, task, prepared, worker)
        if (worker.role != 'implement' or worker.attempt != 1
                or task['required_commit']['minimum_count'] != 1 or task['max_retries'] != 0
                or prepared.invocation_id != worker.execution_id):
            raise CandidateError('candidate_route_operation_unsupported')
        if any(tuple(t['command']) != python_check_command(c) or t['test_id'] != c.check_id
               or not t['required'] or t['timeout_seconds'] != 10
               for t,c in zip(task['required_tests'], self.checks)) or len(task['required_tests']) != len(self.checks):
            raise CandidateError('candidate_route_checks_mismatch')
        inputs = self.inputs(task, worker.execution_id)
        source = self.prepare_source(inputs, worker.execution_id)
        operation = self.operation_factory(inputs, source, prepared, supervisor.configured_execution)
        if (operation.prepared != prepared or operation.service is not supervisor.configured_execution
                or operation.request.inputs is not inputs):
            raise CandidateError('candidate_route_preparation_changed')
        self.validate_operation(operation)
        bridge = CandidateCompletionBridge(inputs, supervisor)
        self.bind(bridge, source, operation)
        inputs.persist(source.operation_id, 'supervisor-route', {
            'version': 1, 'snapshot_id': prepared.snapshot.snapshot_id,
            'execution_id': worker.execution_id, 'root': str(self.root)})
        self.operations[worker.execution_id] = operation

    def invoke(self, supervisor, task, prepared, worker, token):
        operation = self.operations[worker.execution_id]
        binary, _ = qualified_offline_native()
        result = run_candidate_proposal(operation, checks=self.checks,
            check_runner=QualifiedFixtureRunner(operation.request.inputs,
                qualification_path=CURRENT_OFFLINE_QUALIFICATION, binary=binary, launcher=binary),
            cancellation=token)
        if not result.get('candidate_accepted'):
            from execution.candidate_failure import retain_failure, recover_failure
            outcome = result.get('outcome')
            kind = ('terminal_blocked_proposal' if result['status'] == 'proposal_rejected'
                and outcome.proposal is not None and outcome.proposal.status == 'blocked'
                else 'candidate_admission_rejected' if result['status'] == 'admission_rejected' else None)
            if kind is not None:
                retain_failure(operation.request.inputs, worker.execution_id, kind)
                return recover_failure(operation.request.inputs, supervisor, worker.execution_id)
            raise CandidateError('candidate_route_candidate_rejected')
        bridge = CandidateCompletionBridge(operation.request.inputs, supervisor)
        bridge.complete(worker.execution_id, cancellation=token)
        return supervisor.store.get_artifact(f'execution-result-{prepared.invocation_id}')

    def recover(self, supervisor, task, execution):
        inputs = self.inputs(task, execution)
        if inputs.store.get_artifact(inputs._artifact_id(execution, 'test-disposition')) is None:
            from execution.candidate_failure import recover_failure
            return recover_failure(inputs, supervisor, execution)
        bridge = CandidateCompletionBridge(inputs, supervisor)
        if inputs.store.get_artifact(inputs._artifact_id(execution, 'handoff-receipt')) is None:
            bridge.complete(execution)
        bridge.verify_completion(execution)
        return inputs.store.get_artifact(f'execution-result-{execution}')

    def verify(self, task, *, inspect_blocked=False):
        execution = self.supervisor._latest_execution(str(task['task_id']), roles={'implement'})
        op = execution['metadata']['configuration_snapshot']['execution_id']
        if inspect_blocked and not (self.root/op/'authority'/'manifests').is_dir():
            raise CandidateError('review_continuation_original_authority_missing')
        inputs = self.inputs(task, op)
        inputs.verify_only = inspect_blocked
        normalized = CandidateCompletionBridge(inputs, self.supervisor).verify_completion(op, inspect_blocked=inspect_blocked)
        return inputs, op, normalized

    def review_evidence(self, task):
        supervisor=self.supervisor;store=supervisor.store
        implementation=supervisor._latest_execution(task['task_id'],roles={'implement'})
        candidate=implementation['output_sha']
        contributors=[supervisor.configured_execution.contributor_from_execution(e)
            for e in store.list_executions(task['task_id']) if e['role'] in {'implement','revise'}]
        reviews=store.list_reviews(task['task_id'])
        if len(reviews)!=1:
            raise CandidateError('candidate_route_review_count_invalid')
        review=reviews[0]
        executions=[e for e in store.list_executions(task['task_id']) if e['id']==review['execution_id']]
        if len(executions)!=1:
            raise CandidateError('candidate_route_review_execution_missing')
        execution=executions[0]
        identity=supervisor.configured_execution.contributor_from_execution(execution)
        snapshot=execution['metadata']['configuration_snapshot']
        snapshot_id=snapshot['snapshot_id']
        persisted=supervisor.configured_execution.load_verified_snapshot(snapshot_id)
        if (review['verdict']!='APPROVED' or review['candidate_sha']!=candidate
                or review['blocking_count']!=0 or execution['role']!='review'
                or execution['status']!='succeeded' or execution['input_sha']!=candidate
                or execution['output_sha']!=candidate or persisted.selection['provider_family']!='local_mock'
                or execution['provider_org']!=identity.independence_group
                or str(execution['provider_org']).strip().casefold()
                in {str(c.independence_group).strip().casefold() for c in contributors}):
            raise CandidateError('candidate_route_review_not_independent_or_current')
        artifact=store.get_artifact('execution-result-'+persisted.invocation_id)
        result=supervisor._read_json_hashed(Path(artifact['path']),artifact['sha256'])
        report=result['worker_report']
        output=validate_worker_output(supervisor._read_json_hashed(Path(report['path']),report['sha256']))
        if (output.task_id!=task['task_id'] or output.execution_id!=persisted.execution_id
                or output.role!='review' or output.status!='completed'
                or output.input_sha!=candidate or output.head_sha!=candidate
                or result['observed_head_sha']!=candidate or result['provider_org']!=execution['provider_org']):
            raise CandidateError('candidate_route_review_output_changed')
        findings=supervisor._validate_findings(task,persisted.execution_id,candidate,output.findings)
        artifact=store.get_artifact('review-'+persisted.execution_id)
        recorded=supervisor._read_json_hashed(Path(artifact['path']),artifact['sha256'])
        if (findings!=review['findings'] or any(f['blocking'] for f in findings)
                or recorded['review_id']!=review['id'] or recorded['candidate_sha']!=candidate
                or recorded['findings']!=findings or recorded['verdict']!='APPROVED'
                or recorded['provider_org']!=execution['provider_org']
                or not any(a['kind']=='APPROVE_INTEGRATION' and a['status']=='applied'
                    and a['candidate_sha']==candidate for a in store.list_actions(task['task_id']))):
            raise CandidateError('candidate_route_review_approval_changed')
        return {'candidate_sha':candidate,'review_id':review['id'],'review_sha256':artifact['sha256'],
            'review_snapshot_id':snapshot_id,'implementation_snapshot_id':implementation['metadata']['configuration_snapshot']['snapshot_id'],
            'reviewer_org':execution['provider_org'],'expected_default_sha':task['base_sha']}

    def authorize_integration(self, task):
        evidence=self.review_evidence(task)
        implementation=self.supervisor._latest_execution(task['task_id'],roles={'implement'})
        op=implementation['metadata']['configuration_snapshot']['execution_id']
        self.inputs(task,op).persist(op,'integration-authorization',evidence)

    def verify_integration_result(self, task, result):
        implementation=self.supervisor._latest_execution(task['task_id'],roles={'implement'})
        op=implementation['metadata']['configuration_snapshot']['execution_id']
        candidate=implementation['output_sha']
        rows=self.supervisor.store.list_test_results(task['task_id'],stage='integration',candidate_sha=candidate)
        if (result['candidate_sha']!=candidate or result['integrated_sha']!=candidate
                or result['previous_default_sha']!=task['base_sha']
                or result['rebase_status']!='exact_candidate'
                or set(result['details'].get('test_result_ids',[]))!={row['id'] for row in rows}):
            raise CandidateError('candidate_route_integration_result_changed')
        verify_lifecycle_tests(self,task,self.inputs(task,op),op,candidate)

    def run_tests(self, task, *, stage, candidate_sha, worktree, cancellation):
        inputs, op, normalized = self.verify(task)
        if normalized['observed_head_sha'] != candidate_sha:
            raise CandidateError('candidate_route_verification_sha_changed')
        expected_role='implement' if stage=='candidate' else 'integration'
        assignments=[row for row in inputs.store.list_worktrees(task['task_id']) if row['role']==expected_role]
        if (len(assignments)!=1 or Path(assignments[0]['path'])!=Path(worktree)
                or self.supervisor._git(Path(worktree),'rev-parse','HEAD').strip()!=candidate_sha):
            raise CandidateError('candidate_route_verification_worktree_changed')
        original = load_stage(inputs, op, 'test-view')
        view = CandidateTestView(**{**original, 'files':tuple(CandidateFile(**v) for v in original['files']),
            'read_scope':tuple(original['read_scope']), 'omissions':tuple(original['omissions'])})
        disposition = load_stage(inputs, op, 'test-disposition')
        observations = [CheckObservation(**o) for o in disposition['observations']]
        if stage == 'integration':
            # A fresh read-only projection of exact Git objects, never a worker copy.
            view = replace(view, operation_id=op+'-integration',
                directory=str(inputs.authority.parent/'integration-tests'))
            directory = Path(view.directory)
            if not directory.exists():
                directory.mkdir(mode=0o700)
                for item in view.files:
                    path=directory/item.path;path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                    path.write_bytes(inputs.git.read_object(item.object_id,'blob',limit=inputs.limits.max_file_bytes))
                    path.chmod(0o755 if item.mode=='100755' else 0o644)
            binary, _ = qualified_offline_native()
            runner = QualifiedFixtureRunner(inputs, qualification_path=CURRENT_OFFLINE_QUALIFICATION,
                binary=binary, launcher=binary)
            observations=[]
            for check in self.checks:
                if cancellation.cancelled: raise CandidateError('candidate_route_verification_cancelled')
                if inputs.store.get_artifact(inputs._artifact_id(view.operation_id,'check-'+check.check_id)):
                    observation=CheckObservation(**load_stage(inputs,view.operation_id,'check-'+check.check_id))
                    inputs.persist(op,'integration-reuse-'+check.check_id,{
                        'original_operation':view.operation_id,'candidate_sha':candidate_sha,
                        'command':list(python_check_command(check)),
                        'check_sha256':check.sha256,'completion_sha256':observation.completion_sha256})
                else:
                    observation=runner.run(view,check)
                    inputs.persist(view.operation_id,'check-'+check.check_id,observation)
                observations.append(observation)
        elif stage != 'candidate':
            raise CandidateError('candidate_route_verification_stage_unsupported')
        results=[]
        for test,check,observation in zip(task['required_tests'], self.checks, observations):
            if not verify_contained_completion(inputs,view,check,observation):
                raise CandidateError('candidate_route_contained_verification_rejected')
            receipt=load_stage(inputs,view.operation_id,'contained-result-'+check.check_id)
            process=receipt['process']
            evidence={'stage':stage,'candidate_sha':candidate_sha,'view_sha256':view.sha256,
                'check_sha256':check.sha256,'completion_sha256':observation.completion_sha256,
                'reused':stage=='candidate','original_operation':view.operation_id}
            inputs.persist(op,stage+'-verification-'+check.check_id,evidence)
            if cancellation.cancelled or inputs.store.get_task(task['task_id'])['state'] not in {'SELF_TEST','INTEGRATION'}:
                raise CandidateError('candidate_route_verification_cancelled')
            results.append(inputs.store.record_test_result({
                'id':f"test-{task['task_id']}-{stage}-{candidate_sha}-{check.check_id}",
                'task_id':task['task_id'],'stage':stage,'candidate_sha':candidate_sha,
                'test_id':check.check_id,'command':test['command'],'status':'succeeded',
                'exit_code':process['exit_code'],'duration_seconds':process['duration_seconds'],
                **{key:process[key] for key in ('stdout_path','stderr_path')},
                **{key:receipt[key] for key in ('stdout_sha256','stderr_sha256')}}, require_active=True))
        return results


def authorized_protected_state(inputs, operation, expected, *, inspect_blocked=False):
    """Allow only persisted supervisor-owned refs; retain every checkout boundary."""
    marker=load_stage(inputs,operation,'supervisor-route')
    assignment=load_stage(inputs,operation,'assignment')
    receipt=load_stage(inputs,operation,'receipt')
    candidate=receipt['commit_id'];task_id=inputs.task['task_id']
    if marker['execution_id']!=operation or marker['snapshot_id']!=assignment['snapshot_id']:
        raise CandidateError('candidate_lifecycle_assignment_changed')
    task=inputs.store.get_task(task_id)
    if task['state'] not in ({'RUNNING','SELF_TEST','REVIEW','INTEGRATION','DONE'} | ({'BLOCKED'} if inspect_blocked else set())):
        raise CandidateError('candidate_lifecycle_not_active')
    actions=inputs.store.list_actions(task_id)
    refs=[list(row) for row in expected['protected_refs']]
    for row in inputs.store.list_worktrees(task_id):
        if row['role'] not in {'review','integration'}:continue
        role=row['role'];execution=row['execution_id']
        branch=f'{role}/{task_id}/{execution}'
        action_kind='DISPATCH_REVIEWER' if role=='review' else 'INTEGRATE'
        detail='review_execution_id' if role=='review' else 'execution_id'
        if (row['base_sha']!=candidate or row['branch']!=branch
                or Path(row['path']).parent!=Path(marker['root'])/'assigned'
                or not any(a['kind']==action_kind and a['candidate_sha']==candidate
                    and a['details'].get(detail)==execution and a['status'] in {'planned','applied'} for a in actions)):
            raise CandidateError('candidate_lifecycle_worktree_unauthorized')
        refs.append(['refs/heads/'+branch,candidate,''])
    default='refs/heads/'+inputs.task['default_branch']
    current=inputs.git.text('rev-parse',default)
    if current!=receipt['base_sha']:
        reviews=inputs.store.list_reviews(task_id)
        authorization=load_stage(inputs,operation,'integration-authorization')
        if (authorization['candidate_sha']!=candidate or authorization['expected_default_sha']!=receipt['base_sha']
                or not any(r['id']==authorization['review_id'] and r['reviewer_org']==authorization['reviewer_org'] for r in reviews)
                or current!=candidate or task['state'] not in {'INTEGRATION','DONE'}
                or not any(a['kind']=='INTEGRATE' and a['candidate_sha']==candidate
                    and a['details'].get('previous_default_sha')==receipt['base_sha']
                    and a['status'] in {'planned','applied'} for a in actions)
                or not any(r['verdict']=='APPROVED' and r['candidate_sha']==candidate
                           and r['blocking_count']==0 for r in reviews)
                or len(inputs.store.list_test_results(task_id,stage='integration',candidate_sha=candidate))!=len(inputs.task['required_tests'])):
            raise CandidateError('candidate_lifecycle_main_transition_unauthorized')
        refs=[([name,candidate,symbolic] if name==default else [name,oid,symbolic]) for name,oid,symbolic in refs]
    return {**expected,'protected_refs':sorted(refs)}


def reopen_supervisor_candidate(supervisor, task):
    """Read and independently validate the completed lifecycle and its exact refs."""
    route=supervisor.offline_candidate
    inputs,op,normalized=route.verify(task)
    store=supervisor.store;task_id=task['task_id'];candidate=normalized['observed_head_sha']
    approval=route.review_evidence(task)
    if load_stage(inputs,op,'integration-authorization')!=approval:
        raise CandidateError('candidate_route_integration_authority_changed')
    integration=store.get_integration_result(task_id)
    actions=store.list_actions(task_id)
    if (store.get_task(task_id)['state']!='DONE' or integration is None
            or integration['candidate_sha']!=candidate or integration['integrated_sha']!=candidate
            or integration['previous_default_sha']!=task['base_sha']
            or not all(integration[k] for k in ('tests_passed','fast_forwarded','default_head_verified'))
            or len([a for a in actions if a['kind']=='MARK_DONE' and a['status']=='applied' and a['candidate_sha']==candidate])!=1):
        raise CandidateError('candidate_route_done_evidence_invalid')
    tests=verify_lifecycle_tests(route,task,inputs,op,candidate)
    executions=store.list_executions(task_id)
    invocations=[a for a in store.list_artifacts(task_id) if a['kind']=='provider_invocation']
    if len(executions)!=2 or len(invocations)!=2 or {e['role'] for e in executions}!={'implement','review'}:
        raise CandidateError('candidate_route_invocation_count_invalid')
    refs={line.split()[0]:line.split()[1] for line in inputs.git.text('for-each-ref','--format=%(refname) %(objectname)').splitlines()}
    if refs['refs/heads/'+task['default_branch']]!=candidate:
        raise CandidateError('candidate_route_main_ref_changed')
    return {'version':1,'task_id':task_id,'state':'DONE','implementation_sha':candidate,
        'reviewed_sha':approval['candidate_sha'],'integrated_sha':integration['integrated_sha'],
        'primary_head':inputs.git.text('rev-parse','HEAD'),'refs':refs,
        'assignment':load_stage(inputs,op,'assignment'),'worker_result':normalized,
        'approval':approval,'verification':tests,'integration':integration,
        'invocation_count':len(invocations),'execution_count':len(executions),
        'review_count':len(store.list_reviews(task_id)),
        'snapshots':[e['metadata']['configuration_snapshot']['snapshot_id'] for e in executions],
        'transitions':[{'from':e['from_state'],'to':e['to_state']} for e in store.list_events(task_id=task_id)
                       if e['from_state'] and e['to_state'] and e['from_state']!=e['to_state']],
        'generator':'deterministic mock','reviewer':'deterministic mock',
        'model_calls':0,'api_calls':0,'candidate_git_checks_and_state':'real'}


def verify_lifecycle_tests(route,task,inputs,op,candidate):
    store=inputs.store;task_id=task['task_id']
    original=load_stage(inputs,op,'test-view')
    view=CandidateTestView(**{**original,'files':tuple(CandidateFile(**v) for v in original['files']),
        'read_scope':tuple(original['read_scope']),'omissions':tuple(original['omissions'])})
    tests=[]
    for stage in ('candidate','integration'):
        selected=view if stage=='candidate' else replace(view,operation_id=op+'-integration',
            directory=str(inputs.authority.parent/'integration-tests'))
        rows=store.list_test_results(task_id,stage=stage,candidate_sha=candidate)
        if len(rows)!=len(route.checks):raise CandidateError('candidate_route_test_rows_changed')
        for check,test in zip(route.checks,task['required_tests']):
            observation=CheckObservation(**load_stage(inputs,selected.operation_id,'check-'+check.check_id))
            if not verify_contained_completion(inputs,selected,check,observation):
                raise CandidateError('candidate_route_retained_check_changed')
            receipt=load_stage(inputs,selected.operation_id,'contained-result-'+check.check_id)
            matches=[row for row in rows if row['test_id']==check.check_id]
            if len(matches)!=1:raise CandidateError('candidate_route_test_rows_changed')
            row=matches[0]
            if (row['command']!=test['command'] or row['status']!='succeeded' or row['exit_code']!=0
                    or any(row[k]!=receipt[k] for k in ('stdout_sha256','stderr_sha256'))
                    or any(row[k]!=receipt['process'][k] for k in ('stdout_path','stderr_path','duration_seconds'))):
                raise CandidateError('candidate_route_test_rows_changed')
            evidence=load_stage(inputs,op,stage+'-verification-'+check.check_id)
            if evidence!={'stage':stage,'candidate_sha':candidate,'view_sha256':selected.sha256,
                    'check_sha256':check.sha256,'completion_sha256':observation.completion_sha256,
                    'reused':stage=='candidate','original_operation':selected.operation_id}:
                raise CandidateError('candidate_route_verification_evidence_changed')
            tests.append(evidence)
    return tests
