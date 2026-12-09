"""FAKE account/qualification/grants only; no executable native model transport.

The generated pinned-native file contains inert text, not an executable program.
Dispatch is additionally intercepted before process creation. These tests exercise
real gate/resolver/adapter code, and are not live generation or review evidence.
"""
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from config.schema import BillingMode, EngineKind, ProviderFamily
from contracts import CancellationToken
from execution.candidate import CandidateError
from providers import codex_trial_authorization as trial
from supervisor.restricted_candidate import RestrictedCandidateExecution, real_reviewer_readiness
from tests.providers.test_restricted_trial_authorization import native_fixture, intercept, invoke

pytestmark = pytest.mark.linux_only


def route(tmp_path, operation, *, implementation_only=True):
    return RestrictedCandidateExecution(tmp_path/'route', operation_factory=lambda *args: operation,
        checks=(), read_scope=(), authorization=operation.request.authorization,
        implementation_only=implementation_only)


def selection(operation):
    return (SimpleNamespace(configured_execution=operation.service), operation.request.inputs.task,
            operation.prepared, SimpleNamespace(role='implement'))


def test_selected_native_preparation_and_both_dispatch_gates(tmp_path, monkeypatch):
    operation, profile, _, _ = native_fixture(tmp_path, monkeypatch)
    selected = route(tmp_path, operation)
    selected.validate_selection(*selection(operation))
    selected.validate_operation(operation)
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()
    calls = intercept(monkeypatch, operation, profile)
    result = invoke(operation)
    assert result.proposal is None and len(calls) == 1
    with pytest.raises(CandidateError, match='attempt_closed'):
        selected.validate_selection(*selection(operation))
    assert invoke(operation).raw.safe_error_code == 'proposal_invocation_already_attempted'
    assert len(calls) == 1
    assert operation.request.inputs.store.list_reviews(operation.request.source.task_id) == []


@pytest.mark.parametrize('change', ['mock', 'adapter', 'billing', 'credentials', 'deadline', 'engine', 'review'])
def test_unsupported_selection_never_reaches_factory(tmp_path, monkeypatch, change):
    operation, _, _, _ = native_fixture(tmp_path, monkeypatch)
    target = operation.prepared.selected_target
    changes = {'mock':dict(provider_family=ProviderFamily.LOCAL_MOCK),
        'adapter':dict(adapter_alias='other'), 'billing':dict(billing_mode=BillingMode.API),
        'credentials':dict(credential_env_refs=('SECRET',)), 'deadline':dict(timeout_seconds=181),
        'engine':dict(engine_kind=EngineKind.MOCK)}
    args = list(selection(operation))
    if change == 'review': args[-1] = SimpleNamespace(role='review')
    else: args[2] = replace(args[2], selected_target=replace(target, **changes[change]))
    with pytest.raises(CandidateError, match='selection_unsupported'):
        route(tmp_path, operation).validate_selection(*args)
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


@pytest.mark.parametrize('change', ['missing', 'wrong-task', 'wrong-model', 'expired', 'reserved'])
def test_preparation_authority_rejected_without_account_access(tmp_path, monkeypatch, change):
    operation, _, _, _ = native_fixture(tmp_path, monkeypatch)
    selected = route(tmp_path, operation)
    args = list(selection(operation))
    if change == 'missing':
        selected.authorization = None
        with pytest.raises(CandidateError):
            selected.validate_operation(replace(operation,request=replace(operation.request,authorization=None)))
        return
    elif change == 'wrong-task': args[1] = {**args[1], 'task_id':'wrong-task'}
    elif change == 'wrong-model':
        snap = replace(args[2].snapshot, selection={**args[2].snapshot.selection, 'native_model_id':'wrong'})
        args[2] = replace(args[2], snapshot=snap)
    elif change == 'reserved': (trial.CONTROLLER_ROOT/'reservation.json').write_text('{}')
    else:
        from datetime import datetime, timedelta
        class Later(datetime):
            @classmethod
            def now(cls, tz=None): return datetime.now(tz)+timedelta(days=1)
        monkeypatch.setattr(trial, 'datetime', Later)
    from providers import codex_account_runtime
    monkeypatch.setattr(codex_account_runtime, 'validate_live', lambda *a: pytest.fail('account accessed'))
    with pytest.raises(CandidateError): selected.validate_selection(*args)


@pytest.mark.parametrize('change', ['offline', 'expired', 'missing', 'binary', 'policy'])
def test_generation_qualification_is_required(tmp_path, monkeypatch, change):
    operation, _, evidence, _ = native_fixture(tmp_path, monkeypatch)
    import json
    path = operation.adapter.engine_config.qualification_path
    if change == 'missing': path.unlink()
    else:
        if change == 'offline': evidence['scope'] = 'offline_contained_checks'
        elif change == 'expired': evidence['expires_at'] = '2000-01-01T00:00:00Z'
        elif change == 'binary': evidence['native_binary']['sha256'] = '0'*64
        else: evidence['permission_policy_sha256'] = '0'*64
        path.write_text(json.dumps(evidence))
    with pytest.raises(CandidateError): route(tmp_path, operation).validate_operation(operation)
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


def test_unavailable_real_review_blocks_before_writer(tmp_path, monkeypatch):
    operation, _, _, _ = native_fixture(tmp_path, monkeypatch)
    readiness = real_reviewer_readiness(operation.service, operation.request.inputs.task, operation.request.snapshot)
    assert readiness == {'status':'BLOCKED', 'reason':'independent_real_reviewer_unavailable'}
    with pytest.raises(CandidateError, match='independent_real_reviewer_unavailable'):
        route(tmp_path, operation, implementation_only=False).validate_selection(*selection(operation))
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


def test_cancelled_route_does_not_dispatch(tmp_path, monkeypatch):
    operation, _, _, _ = native_fixture(tmp_path, monkeypatch)
    selected = route(tmp_path, operation)
    token = CancellationToken(); token.cancel()
    with pytest.raises(CandidateError, match='cancelled'):
        selected.invoke(*selection(operation), token)
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


def reviewer_config(operation, *, same_group=False, incapable=False):
    from config import AdapterCapabilityView, build_ready_availability_view
    from config.schema import LogicalRole
    service=operation.service;config=service.resolved.config
    role=config.roles[LogicalRole.STANDARD_REVIEWER]
    roles={**config.roles, LogicalRole.STANDARD_REVIEWER:replace(role, enabled=True)}
    project=config.projects.entries[operation.request.source.project_id]
    projects=replace(config.projects, entries={**config.projects.entries,
        operation.request.source.project_id:replace(project, provider_allowlist=frozenset({'openai_primary','mock_c_provider'}))})
    providers=dict(config.providers)
    if same_group:
        providers['mock_c_provider']=replace(providers['mock_c_provider'],
            independence_group=operation.request.snapshot.selection['independence_group'])
    models=dict(config.models)
    if incapable:
        for key, model in models.items():
            if model.provider=='mock_c_provider': models[key]=replace(model, capabilities=frozenset())
    config=replace(config, roles=roles, projects=projects, providers=providers, models=models)
    service.resolved=replace(service.resolved, config=config)
    service.adapter_capabilities=AdapterCapabilityView(frozenset({'codex_cli_v1','deterministic_mock_v1'}))
    service.availability=build_ready_availability_view(config,service.adapter_capabilities)


@pytest.mark.parametrize('case', ['mock-substitute','same-group','incapable'])
def test_reviewer_resolver_uses_real_contributor_identity(tmp_path,monkeypatch,case):
    operation, _, _, _=native_fixture(tmp_path,monkeypatch)
    reviewer_config(operation,same_group=case=='same-group',incapable=case=='incapable')
    result=real_reviewer_readiness(operation.service,operation.request.inputs.task,operation.request.snapshot)
    assert result=={'status':'BLOCKED','reason':('real_review_mock_substitution_forbidden'
        if case=='mock-substitute' else 'independent_real_reviewer_unavailable')}
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


def test_real_selected_snapshot_binds_prospective_assignment(tmp_path, monkeypatch):
    from execution.candidate_demo import prepare_candidate_fixture
    from execution.candidate_completion import CandidateCompletionBridge
    from execution.candidate_proposal import prepare_candidate_proposal
    from providers import build_mock_composition
    from supervisor.supervisor import TruthSliceSupervisor
    from tests.providers import test_managed_proposal_qualification as fixture_module
    original=fixture_module.prepared
    execution='exec-TS-0001-1'
    supervisors=[]
    def claim(inputs):
        supervisor=TruthSliceSupervisor(inputs.store,inputs.git.repository,inputs.authority/'supervisor',implementation_plan={})
        supervisor.worktrees.worktree_root=tmp_path/'assigned'
        supervisor._accept(inputs.task)
        supervisor._dispatch_implementation(inputs.task,inputs.store.get_task(inputs.task['task_id']))
        supervisors.append(supervisor)
    def prepare_assigned(root, patch, **kwargs):
        fixture=prepare_candidate_fixture(root/'run',operation_id=execution,before_source=claim)
        return original(root,patch,fixture=fixture,execution_id=execution,**kwargs)
    monkeypatch.setattr(fixture_module,'prepared',prepare_assigned)
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    inputs=operation.request.inputs;source=operation.request.source
    supervisor=supervisors[0];supervisor.configured_execution=operation.service
    bridge=CandidateCompletionBridge(inputs,supervisor)
    with pytest.raises(CandidateError): bridge.bind(source,operation.request.snapshot)
    assignment=bridge.bind(source,operation.request.snapshot,authorization=operation.request.authorization)
    assert assignment['mode']=='restricted_native'
    assert assignment['snapshot_id']==operation.prepared.snapshot.snapshot_id
    assert assignment['restricted_trial_authorization']==trial.authorization_reference(operation.request.authorization)
    assert bridge._assignment(source,None)[0]==assignment
    # Exercise the production preparation entry point with this exact selected
    # real snapshot. No runtime/account preparation is requested in this check.
    service=operation.service
    service.composition=build_mock_composition(service.resolved,adapter_factories={},mock_plans={})
    linked=prepare_candidate_proposal(inputs=inputs,source=source,resolved=service.resolved,
        engine_config=operation.adapter.engine_config,capabilities=operation.adapter.capabilities,
        selected_operation=operation.prepared,configured_service=service)
    assert linked.prepared is operation.prepared and linked.service is service
    assert linked.request.snapshot.snapshot_id==assignment['snapshot_id']
    assert linked.adapter.selected_target.provider_family is ProviderFamily.OPENAI
    calls=intercept(monkeypatch,operation,profile)
    assert invoke(operation).proposal is None and len(calls)==1
    with pytest.raises(ValueError, match='account_runtime_evidence_missing'): bridge.complete(execution)
    assert inputs.store.list_executions(source.task_id)==[]
    assert inputs.store.list_reviews(source.task_id)==[]
    assert inputs.git.text('rev-parse',assignment['branch'])==source.base_sha


def test_FAKE_native_candidate_to_worker_completion(tmp_path, monkeypatch):
    from execution.candidate_demo import prepare_candidate_fixture, EDITABLE_UNIT, INDEPENDENT_GREETING
    from execution.candidate_completion import CandidateCompletionBridge
    from supervisor.supervisor import TruthSliceSupervisor
    from tests.providers import test_managed_proposal_qualification as fixture_module
    from tests.supervisor.fake_restricted_transport import install
    from providers.codex_launch import qualified_offline_native
    qualified_offline_native()
    original=fixture_module.prepared
    execution='exec-TS-0001-1'
    supervisors=[]
    def claim(inputs):
        supervisor=TruthSliceSupervisor(inputs.store,inputs.git.repository,inputs.authority/'supervisor',implementation_plan={})
        supervisor.worktrees.worktree_root=tmp_path/'assigned'
        supervisor._accept(inputs.task)
        supervisor._dispatch_implementation(inputs.task,inputs.store.get_task(inputs.task['task_id']))
        supervisors.append(supervisor)
    def prepare_assigned(root, patch, **kwargs):
        fixture=prepare_candidate_fixture(root/execution,operation_id=execution,before_source=claim)
        return original(root,patch,fixture=fixture,execution_id=execution,**kwargs)
    monkeypatch.setattr(fixture_module,'prepared',prepare_assigned)
    operation,_,_,_=native_fixture(tmp_path,monkeypatch)
    inputs=operation.request.inputs;source=operation.request.source;task=inputs.task
    supervisor=supervisors[0];supervisor.configured_execution=operation.service
    selected=RestrictedCandidateExecution(tmp_path,operation_factory=lambda *a:operation,
        checks=(EDITABLE_UNIT,INDEPENDENT_GREETING),read_scope=('greeting.py','test_greeting.py','README.md'),
        authorization=operation.request.authorization,implementation_only=True)
    supervisor.offline_candidate=selected;selected.attach(supervisor)
    selected.validate_selection(supervisor,task,operation.prepared,SimpleNamespace(role='implement'))
    selected.validate_operation(operation)
    bridge=CandidateCompletionBridge(inputs,supervisor)
    assignment=bridge.bind(source,operation.request.snapshot,authorization=operation.request.authorization)
    inputs.persist(execution,'supervisor-route',{'version':1,'snapshot_id':assignment['snapshot_id'],
        'execution_id':execution,'root':str(tmp_path)})
    selected.operations[execution]=operation
    calls=install(monkeypatch,operation)
    artifact=selected.invoke(supervisor,task,operation.prepared,SimpleNamespace(execution_id=execution),CancellationToken())
    assert artifact['id']=='execution-result-'+execution
    result=bridge.verify_completion(execution)
    assert result['status']=='succeeded'
    assert result['provider']=='openai_primary' and result['provider_org']==operation.prepared.selected_target.independence_group
    assert bridge._load(execution,'proposal-transport')['native_session_id']=='FAKE-restricted-proposal'
    assert bridge.complete(execution)==result
    assert selected.recover(supervisor,task,execution)==artifact
    assert len(calls)==1
    contributor=operation.service.contributor_from_execution(inputs.store.list_executions(task['task_id'])[0])
    assert contributor.independence_group==operation.prepared.selected_target.independence_group
    assert inputs.store.get_task(task['task_id'])['state']=='RUNNING'
    assert len(calls)==1 and len(inputs.store.list_executions(task['task_id']))==1
    assert inputs.store.list_reviews(task['task_id'])==[]
    assert inputs.store.get_integration_result(task['task_id']) is None
    assert not any(a['kind']=='MARK_DONE' for a in inputs.store.list_actions(task['task_id']))
    assert inputs.git.text('rev-parse','refs/heads/main')==source.base_sha


def test_FAKE_supervisor_owns_native_dispatch_completion_and_restart(tmp_path,monkeypatch):
    from execution.candidate_demo import EDITABLE_UNIT, INDEPENDENT_GREETING
    from execution.candidate_checks import python_check_command
    from execution.candidate_completion import CandidateCompletionBridge
    from providers import build_mock_composition
    from state import StateStore
    from supervisor.candidate_execution import OfflineCandidateExecution
    from supervisor.demo import create_demo_fixture
    from supervisor.supervisor import TruthSliceSupervisor, SupervisorCrash
    from tests.providers.test_candidate_proposal import prepared as prepare_template
    from tests.providers import test_managed_proposal_qualification as fixture_module
    from tests.supervisor.fake_restricted_transport import install
    seed=tmp_path/'configuration-template';seed.mkdir(mode=0o700)
    template=prepare_template(seed,monkeypatch,qualify=False)
    service=template.service
    fixture=create_demo_fixture(tmp_path/'actual')
    task=fixture.ticket
    checks=(EDITABLE_UNIT,INDEPENDENT_GREETING)
    task['required_tests']=[{'test_id':c.check_id,'command':list(python_check_command(c)),
        'timeout_seconds':10,'required':True} for c in checks]
    task['required_commit']['minimum_count']=1;task['max_retries']=0
    store=StateStore(fixture.database)
    service.store=store;service._invocation_id_generator=lambda execution:execution
    service.composition=build_mock_composition(service.resolved,adapter_factories={},mock_plans={})
    calls=[];operations=[]
    def factory(inputs,source,prepared,configured):
        assert configured is service
        fake_root=tmp_path/'FAKE-native-authority';fake_root.mkdir(mode=0o700)
        def selected_prepare(root,patch,**kwargs):
            return prepare_template(root,patch,fixture=(inputs,source),execution_id=source.operation_id,
                selected_operation=prepared,configured_service=configured,**kwargs)
        monkeypatch.setattr(fixture_module,'prepared',selected_prepare)
        operation,_,_,_=native_fixture(fake_root,monkeypatch)
        calls.append(install(monkeypatch,operation))
        operations.append(operation)
        return operation
    def route_for_factory(factory):
        selected=RestrictedCandidateExecution(tmp_path/'candidate',operation_factory=factory,checks=checks,
            read_scope=('greeting.py','test_greeting.py','README.md'),implementation_only=True)
        # This synthetic original-trial grant exercises the original edits-only
        # source layout. Current-native scaffold/retirement policies are covered
        # by their existing real non-generating qualification and trial tests.
        monkeypatch.setattr(selected,'prepare_source',lambda inputs,execution:
            OfflineCandidateExecution.prepare_source(selected,inputs,execution))
        return selected
    selected=route_for_factory(factory)
    supervisor=TruthSliceSupervisor(store,fixture.repo,tmp_path/'supervisor',configured_execution=service,
        offline_candidate=selected,crash_after_state='SELF_TEST')
    with pytest.raises(SupervisorCrash):supervisor.run(task)
    assert len(operations)==1 and len(calls)==1 and len(calls[0])==1
    operation=operations[0];execution=operation.request.source.operation_id
    bridge=CandidateCompletionBridge(operation.request.inputs,supervisor)
    result=bridge.verify_completion(execution)
    assert result['status']=='succeeded' and result['provider']=='openai_primary'
    assert bridge._load(execution,'proposal-transport')['native_session_id']=='FAKE-restricted-proposal'
    assert bridge._load(execution,'assignment')['snapshot_id']==operation.prepared.snapshot.snapshot_id
    contributor=service.contributor_from_execution(store.list_executions(task['task_id'])[0])
    assert contributor.independence_group==operation.prepared.selected_target.independence_group
    # Completion has already released the worker claim and entered SELF_TEST.
    # Reopening evidence is allowed; publishing again requires an active claim.
    with pytest.raises(CandidateError,match='handoff_assignment_not_owned'):
        bridge.complete(execution)
    def no_redispatch(*args):pytest.fail('completed writer dispatched again')
    restarted=TruthSliceSupervisor(store,fixture.repo,tmp_path/'supervisor',configured_execution=service,
        offline_candidate=route_for_factory(no_redispatch))
    assert restarted.run(task).state=='BLOCKED'
    assert restarted.run(task).state=='BLOCKED'
    assert len(calls[0])==1 and len(store.list_executions(task['task_id']))==1
    assert len([a for a in store.list_artifacts(task['task_id']) if a['kind']=='provider_invocation'])==1
    assert store.list_reviews(task['task_id'])==[] and store.get_integration_result(task['task_id']) is None
    assert not any(a['kind']=='MARK_DONE' for a in store.list_actions(task['task_id']))
    assert operation.request.inputs.git.text('rev-parse','refs/heads/main')==task['base_sha']


@pytest.mark.parametrize('mode', ['blocked','admission','incomplete','uncertain','upgrade'])
def test_FAKE_terminal_failure_retains_provenance_without_redispatch(tmp_path, monkeypatch, mode):
    from execution.candidate_demo import prepare_candidate_fixture, EDITABLE_UNIT, INDEPENDENT_GREETING
    from execution.candidate_completion import CandidateCompletionBridge
    from supervisor.supervisor import TruthSliceSupervisor
    from tests.providers import test_managed_proposal_qualification as fixture_module
    from tests.supervisor.fake_restricted_transport import install
    from providers.codex_launch import qualified_offline_native
    qualified_offline_native()
    original=fixture_module.prepared
    execution='exec-TS-0001-1'
    supervisors=[]
    def claim(inputs):
        supervisor=TruthSliceSupervisor(inputs.store,inputs.git.repository,inputs.authority/'supervisor',implementation_plan={})
        supervisor.worktrees.worktree_root=tmp_path/'assigned'
        supervisor._accept(inputs.task)
        supervisor._dispatch_implementation(inputs.task,inputs.store.get_task(inputs.task['task_id']))
        supervisors.append(supervisor)
    def prepare_assigned(root, patch, **kwargs):
        fixture=prepare_candidate_fixture(root/execution,operation_id=execution,before_source=claim)
        return original(root,patch,fixture=fixture,execution_id=execution,**kwargs)
    monkeypatch.setattr(fixture_module,'prepared',prepare_assigned)
    operation,_,_,_=native_fixture(tmp_path,monkeypatch)
    inputs=operation.request.inputs;source=operation.request.source;task=inputs.task
    supervisor=supervisors[0];supervisor.configured_execution=operation.service
    selected=RestrictedCandidateExecution(tmp_path,operation_factory=lambda *a:operation,
        checks=(EDITABLE_UNIT,INDEPENDENT_GREETING),read_scope=('greeting.py','test_greeting.py','README.md'),
        authorization=operation.request.authorization,implementation_only=True)
    supervisor.offline_candidate=selected;selected.attach(supervisor)
    selected.validate_selection(supervisor,task,operation.prepared,SimpleNamespace(role='implement'))
    selected.validate_operation(operation)
    bridge=CandidateCompletionBridge(inputs,supervisor)
    assignment=bridge.bind(source,operation.request.snapshot,authorization=operation.request.authorization)
    inputs.persist(execution,'supervisor-route',{'version':1,'snapshot_id':assignment['snapshot_id'],
        'execution_id':execution,'root':str(tmp_path)})
    selected.operations[execution]=operation
    from tests.supervisor import fake_restricted_transport as fake
    program = fake.PROGRAM
    if mode in ('blocked','admission','upgrade'):
        program = '\n'.join(line for line in program.splitlines()
            if not line.startswith("Path('greeting.py').write_text") and not line.startswith("Path('test_greeting.py').write_text"))
        program = program.replace("'files_changed':['greeting.py','test_greeting.py']", "'files_changed':[]")
    if mode in ('blocked','upgrade'):
        program = program.replace("'status':'proposed'", "'status':'blocked'").replace("'blocking_reason':None", "'blocking_reason':'FAKE terminal blocked'")
    if mode == 'incomplete':
        program = '\n'.join(line for line in program.splitlines() if "'type':'turn.completed'" not in line)
    if mode == 'uncertain':
        from execution.process import ProcessExecutionError
        def unavailable(*args, **kwargs): raise ProcessExecutionError('FAKE unknown transport')
        monkeypatch.setattr(operation.adapter.process_runner, 'start', unavailable)
        calls = []
    else:
        monkeypatch.setattr(fake,'PROGRAM',program)
        calls=install(monkeypatch,operation)
    if mode in ('incomplete','uncertain'):
        with pytest.raises(CandidateError):
            selected.invoke(supervisor,task,operation.prepared,SimpleNamespace(execution_id=execution),CancellationToken())
        assert selected.recover(supervisor,task,execution) is None
        assert inputs.store.list_executions(task['task_id']) == []
        return
    if mode == 'upgrade':
        # An earlier Orchid wrote the terminal-failure execution result, then died before recording it in the database.
        # Recovery under this version rebuilds the result: the immutable writer requires the very same bytes.
        crashed = []
        announce = supervisor._announce_cost
        def crash_once(*args, **kwargs):
            if not crashed:
                crashed.append(True)
                raise RuntimeError('FAKE crash before the result is recorded')
            return announce(*args, **kwargs)
        monkeypatch.setattr(supervisor, '_announce_cost', crash_once)
        with pytest.raises(RuntimeError, match='FAKE crash'):
            selected.invoke(supervisor,task,operation.prepared,SimpleNamespace(execution_id=execution),CancellationToken())
        written = list(supervisor._task_artifacts(task['task_id']).rglob('*-execution-result.json'))
        assert len(written) == 1 and inputs.store.list_executions(task['task_id']) == []
        legacy = json.loads(written[0].read_text())
        legacy.pop('failure_reason', None); legacy.pop('failure_detail', None)  # the fields older versions never wrote
        written[0].write_bytes(json.dumps(legacy, indent=2, sort_keys=True).encode('utf-8') + b'\n')
        before = written[0].read_bytes()
        selected.operations.clear()
        artifact = selected.recover(supervisor,task,execution)
        assert artifact is not None and written[0].read_bytes() == before
        result = supervisor._read_json_hashed(__import__('pathlib').Path(artifact['path']),artifact['sha256'])
        assert result['failure_kind'] == 'worker_blocked' and 'failure_reason' not in result
        assert len(calls) == 1 and len(inputs.store.list_executions(task['task_id'])) == 1
        return
    artifact=selected.invoke(supervisor,task,operation.prepared,SimpleNamespace(execution_id=execution),CancellationToken())
    result=supervisor._read_json_hashed(__import__('pathlib').Path(artifact['path']),artifact['sha256'])
    assert result['status']=='provider_failed' and not result['worker_report']['schema_valid']
    assert result['failure_kind']==('worker_blocked' if mode=='blocked' else 'worker_failed')
    # Only adapters that opt in surface a failure code: this record keeps the exact shape earlier versions wrote.
    assert 'failure_reason' not in result and 'failure_detail' not in result
    failure=bridge._load(execution,'terminal-failure')
    assert failure['kind']==('terminal_blocked_proposal' if mode=='blocked' else 'candidate_admission_rejected')
    from providers.proposal import verify_proposal_link
    if mode=='blocked':
        with pytest.raises(CandidateError,match='proposal_operation_rejected'):verify_proposal_link(inputs,source)
    # Clear all in-memory prepared operations: restart may only reopen evidence.
    selected.operations.clear()
    assert selected.recover(supervisor,task,execution)==artifact
    assert selected.recover(supervisor,task,execution)==artifact
    assert len(calls)==1 and len(inputs.store.list_executions(task['task_id']))==1
    assert inputs.git.text('rev-parse',assignment['branch'])==source.base_sha
    assert inputs.store.list_reviews(task['task_id'])==[]
    assert inputs.store.get_integration_result(task['task_id']) is None
    from execution.process.managed import read_record
    disposition=read_record(trial.controller_root(operation.request.authorization)/'disposition.json')
    assert disposition['actual_dispatch_count']==1 and disposition['allowance_reusable'] is False
