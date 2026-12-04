"""Non-generating durable greeting experiment. Each command starts a new process.

The real reviewer adapter, grant reservation, parser and integration run with a
synthetic account and a local deterministic response. No live execution mode.
"""
import argparse
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import MethodType
from unittest.mock import patch
import uuid

from ruamel.yaml import YAML
from config import (AdapterCapabilityView, build_ready_availability_view,
                    build_resolved_control_plane_config, load_configuration)
from contracts import WorkerOutput
from execution.candidate import _directory_fd, read_trusted_file
from execution.candidate_layout import identity
from execution.candidate_test_completion import load_stage
from execution.process.managed import digest, read_record, validate_completion, write_record
from providers import opencode_review as adapter
from providers.codex_launch import qualified_offline_native
from providers.opencode_review_runtime import verify_qualification
from providers.opencode_review_transport import OneUseGate
from supervisor import opencode_review as native
from supervisor.review_continuation import authorize_review_continuation, verify_live_source
from tests.supervisor.test_opencode_offline_lifecycle import fake_stream
from tools.probe_supervisor_candidate import prepare
from tools.run_independent_review import CONFIG, compose

ACCOUNT = {'simulation': True, 'account': 'fixture-only'}
DEFAULT_ROOT = Path.home()/'.orchid43/v1'


def directory_identity(path):
    fd = _directory_fd(path)
    try:
        return identity(os.fstat(fd))
    finally:
        os.close(fd)


def check_root(base):
    filesystem = subprocess.check_output(
        ['findmnt', '-n', '-T', str(base), '-o', 'FSTYPE'], text=True).strip()
    if filesystem not in {'ext4', 'xfs', 'btrfs'}:
        raise ValueError('trial requires a verified persistent local filesystem')
    from providers.codex_account_preflight import _directory
    _directory(base)  # Reject writable ancestors before allocating any task.
    for folder in (base, base.parent):
        details = directory_identity(folder)
        if details['mode'] != 0o700 or details['uid'] != os.getuid():
            raise ValueError('trial requires private owner directories')
    return filesystem


def authority_paths(root):
    paths = (root, root/'fixture/product', root/'fixture/control', root/'fixture/control/orchid.db')
    return {str(p): identity(p.lstat()) for p in paths}


def original_source(root):
    record = read_record(root/'writer-dispatch.json')
    source = Path(record['source'])
    if directory_identity(source) != record['identity']:
        raise ValueError('original source identity changed')
    return source


def configure(stack, root, lineage, creating):
    base = root.parent
    if not creating:
        if read_record(root/'layout.json') != authority_paths(root):
            raise ValueError('original trial authority changed')
    task_id = 'D43-' + ('0011' if lineage == 'direct' else '0012')
    supervisor, task = prepare(root, base/'transport', reopen=not creating, task_id=task_id)
    assert task['task_id'] == task_id
    route = supervisor.offline_candidate
    yaml = YAML(typ='safe')
    config = root/'synthetic.yaml'
    if creating:
        write_record(root/'layout.json', authority_paths(root))
        document = yaml.load(root/'offline.yaml')
        approved = yaml.load(CONFIG)
        for section, key in [('roles','standard_reviewer'), ('engines','opencode'),
                             ('providers','deepseek_primary'), ('models','deepseek_general')]:
            document[section][key] = approved[section][key]
        document['projects']['entries'][task['project_id']]['provider_allowlist'].append('deepseek_primary')
        yaml.dump(document, config)
        write_record(root/'fake-owner.json', {'simulation':True, 'real_calls_authorized':0})
        write_record(root/'fake-account.json', {'account':ACCOUNT,'eligible':True,'model':'deepseek-flash',
            'generation_calls':0,'expires_at':(datetime.now(UTC)+timedelta(hours=24)).isoformat()})
        (root/'grants').mkdir(mode=0o700)
    service = supervisor.configured_execution
    service.resolved = build_resolved_control_plane_config(
        load_configuration(config, environment={}, runtime_override_path=None), reload_generation=0)
    service.adapter_capabilities = AdapterCapabilityView(frozenset({'codex_cli_v1','opencode_v1'}))
    service.availability = build_ready_availability_view(service.resolved.config, service.adapter_capabilities)
    service.composition = compose(service.resolved)
    original = route.operation_factory
    def writer(inputs, source, prepared, configured):
        write_record(root/'writer-dispatch.json', {'source':source.directory,
            'identity':directory_identity(Path(source.directory)), 'operation':source.operation_id})
        return original(inputs, source, prepared, configured)
    route.operation_factory = writer
    initial = 'review-'+task_id+'-1'
    grant = root/'grants'/initial
    route.review_root = root/'first'
    route.qualification = base/'q/qualification.json'
    route.account_status = root/'fake-account.json'
    route.owner_authority = root/'fake-owner.json'
    route.grant_parent = root/'grants'
    # The native adapter uses its ordinary controls. Replace only the legacy
    # one-trial coordinates, account observation, issuance and upstream exchange.
    rows = [] if creating else supervisor.store.list_executions(task_id)
    for module in (native, adapter):
        for name, value in [('TASK',task_id),('EXECUTION',initial),('GRANT_ROOT',grant)]:
            stack.enter_context(patch.object(module,name,value))
        stack.enter_context(patch.object(module,'account_identity',lambda:(ACCOUNT,'FAKE')))
        if rows:
            stack.enter_context(patch.object(module,'CANDIDATE',rows[0]['output_sha']))
    stack.enter_context(patch.object(http.client,'HTTPSConnection',side_effect=AssertionError('external request')))
    def synthetic_grant(binding):
        grant.mkdir(mode=0o700)
        write_record(grant/'authorization.json', {'binding':binding,'simulation':True,'real_calls_authorized':0})
    stack.enter_context(patch.object(native,'issue_review_authorization',synthetic_grant))
    response = {}
    class FakeGate(OneUseGate):
        def __init__(self,*args,**kwargs):
            def exchange(body,key,timeout):
                assert key == 'FAKE'
                output = response['output']
                write_record(root/('fake-call-'+output['execution_id']+'.json'), {'simulation':True})
                return 200,'text/event-stream',fake_stream(output)
            super().__init__(*args,**kwargs,exchange=exchange)
    stack.enter_context(patch.object(adapter,'OneUseGate',FakeGate))
    select_writer = route.validate_selection
    def selection(self,owner,ticket,prepared,worker):
        if worker.role != 'review':
            return select_writer(owner,ticket,prepared,worker)
        for module in (native, adapter):
            stack.enter_context(patch.object(module,'CANDIDATE',worker.candidate_sha))
        output = WorkerOutput(worker.execution_id,task_id,'review','completed','Synthetic durable review',
            input_sha=worker.candidate_sha,head_sha=worker.candidate_sha).to_dict()
        if lineage == 'recovery' and worker.execution_id == initial:
            output['changed_files'] = ['greeting.py']
        response['output'] = output
        return native.IndependentReviewContinuation.validate_selection(self,owner,ticket,prepared,worker)
    route.validate_selection = MethodType(selection,route)
    route.review_evidence = MethodType(native.IndependentReviewContinuation.review_evidence,route)
    if not creating:
        original_source(root)
    if not creating and supervisor.store.review_continuation(task_id):
        route.review_root = base/'r'
        route.owner_authority = root/'native-owner.json'
    return supervisor, task


def historical_review(root, row):
    grant = root/'grants'/row['external_id']
    files = [grant/name for name in ('authorization.json','reservation.json','disposition.json')]
    files.extend(root/'first'/name for name in ('binding.json','completion.json','managed/stdout.log'))
    return {'row': row, 'files':{str(p):sha256(p.read_bytes()).hexdigest() for p in files}}


def resume(root, supervisor, task):
    store = supervisor.store
    rows = store.list_executions(task['task_id'])
    assert len(rows)==2 and rows[1]['status']=='invalid_output'
    assert read_record(root/'prior-review.json') == historical_review(root,rows[1])
    contributor = supervisor.configured_execution.contributor_from_execution(rows[0])
    auth = {'mode':'review_only/v1','purpose':'operator_review_continuation','authorization_id':uuid.uuid4().hex,
        'reason':'synthetic durable restart','task_id':task['task_id'],'candidate_sha':rows[0]['output_sha'],
        'expected_version':store.get_task(task['task_id'])['version'],'failed_review_id':rows[1]['id'],
        'contributor_snapshot_id':contributor.snapshot_id,'contributor_group':contributor.independence_group,
        'provider':'deepseek_primary','model':'deepseek-flash','reviewer_group':'deepseek_primary_organization',
        'maximum_review_calls':1,'implementation_calls':0,'retries':0,'simulation':True,
        'expires_at':(datetime.now(UTC)+timedelta(hours=2)).isoformat()}
    owner = root/'operator.json'
    write_record(owner,auth)
    action = authorize_review_continuation(supervisor,task,authorization_path=owner)
    route = supervisor.offline_candidate
    route.review_root = root.parent/'r'
    route.owner_authority = root/'native-owner.json'
    write_record(route.owner_authority,dict(auth,purpose='native_review_grant',api_billing_approved=True,
        execution_id=action['details']['review_execution_id'],continuation_id=action['idempotency_key']))


def verify(supervisor, task, root, lineage):
    store, route = supervisor.store, supervisor.offline_candidate
    task_id = task['task_id']
    before = store.list_executions(task_id)
    assert [e['role'] for e in before] == ['implement','review'] + (['review'] if lineage=='recovery' else [])
    assert store.get_task(task_id)['state']=='DONE'
    from execution.candidate_completion import CandidateCompletionBridge
    op = before[0]['external_id']
    inputs = route.inputs(task,op)
    inputs.verify_only = True
    result = CandidateCompletionBridge(inputs,supervisor).verify_completion(op)
    verify_live_source(inputs,op)
    candidate = result['observed_head_sha']
    approval = route.review_evidence(task)
    assert load_stage(inputs,op,'integration-authorization') == approval
    integration = store.get_integration_result(task_id)
    route.verify_integration_result(task,integration)
    assert integration['tests_passed'] and integration['default_head_verified'] and integration['integrated_sha']==candidate
    assert inputs.git.text('rev-parse','refs/heads/'+task['default_branch']) == candidate
    snapshots = [supervisor.configured_execution.contributor_from_execution(e).snapshot_id for e in before]
    assert len(set(snapshots))==len(before)
    actions = store.list_actions(task_id)
    if lineage=='recovery':
        assert read_record(root/'prior-review.json') == historical_review(root,before[1])
        assert authorize_review_continuation(supervisor,task,authorization_path=root/'operator.json')['status']=='applied'
    calls = sorted(p.name for p in root.glob('fake-call-*.json'))
    assert len(calls)==len(before)-1
    assert supervisor.run(task).state=='DONE' and store.list_executions(task_id)==before
    assert calls == sorted(p.name for p in root.glob('fake-call-*.json'))
    return {'simulation':True,'state':'DONE','pid':os.getpid(),'task':task_id,'root':str(root),
        'layout':authority_paths(root),'source':read_record(root/'writer-dispatch.json'),'base':task['base_sha'],
        'candidate':candidate,'integrated':integration['integrated_sha'],'snapshots':snapshots,
        'executions':[e['external_id'] for e in before],'review':approval,
        'events':[e['to_state'] for e in store.list_events(task_id=task_id) if e['to_state']!=e['from_state'] and e['to_state']],
        'actions':[a['kind'] for a in actions],'writer_dispatches':1,'synthetic_review_calls':calls,'real_calls':0}


def preflight(base,root):
    """Inspect a completed synthetic lineage and proposed routes without issuing authority."""
    import sqlite3
    from config import resolve_execution_target
    from config.schema import (ContributorIdentity, ExecutionRoutingRequest, LifecycleRole,
                               LogicalRole, RetryContext, TaskRisk)
    if authority_paths(root) != read_record(root/'layout.json'):
        raise ValueError('original trial authority changed')
    task = read_record(root/'task.json')
    source = original_source(root)
    database = root/'fixture/control/orchid.db'
    conn = sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)
    try:
        [(candidate,)] = conn.execute("SELECT output_sha FROM executions WHERE task_id=? AND role='implement' AND status='succeeded'",(task['task_id'],))
        [(state,)] = conn.execute('SELECT state FROM tasks WHERE id=?',(task['task_id'],))
    finally:
        conn.close()
    repo = Path(task['repo_path'])
    assert state == 'DONE'
    assert subprocess.check_output(['git','-C',repo,'rev-parse','refs/heads/'+task['default_branch']],text=True).strip()==candidate
    names = {'greeting.py','test_greeting.py','README.md'}
    assert {entry.name for entry in source.iterdir()} == names
    for name in names:
        assert read_trusted_file(source/name,65536)==subprocess.check_output(['git','-C',repo,'show',candidate+':'+name])
    resolved = build_resolved_control_plane_config(load_configuration(CONFIG,environment={},runtime_override_path=None),reload_generation=0)
    caps = AdapterCapabilityView(frozenset({'codex_cli_v1','opencode_v1'}))
    availability = build_ready_availability_view(resolved.config,caps)
    routes = {}
    contributors = ()
    for lifecycle,role in [(LifecycleRole.IMPLEMENT,LogicalRole.IMPLEMENTATION_WORKER),
                           (LifecycleRole.REVIEW,LogicalRole.STANDARD_REVIEWER)]:
        request = ExecutionRoutingRequest(1,'prospective-'+lifecycle.value,task['project_id'],role,
            lifecycle,TaskRisk.ORDINARY,frozenset(),contributors,(),False,RetryContext({},0,0))
        target = resolve_execution_target(resolved.config,request,availability,caps)
        policy = resolved.config.roles[role]
        assert policy.retries.max_total_invocations==1 and policy.retries.max_candidate_switches==0
        assert not policy.selection.fallback_on and not policy.retries.retryable_failure_kinds
        routes[lifecycle.value] = [target.provider_alias,target.native_model_id,target.adapter_alias,
                                   target.billing_mode.value,target.independence_group]
        contributors = (ContributorIdentity.from_selected_target('prospective-identity-only',target),)
    assert routes['implement']==['openai_primary','gpt-5.6-luna','codex_cli_v1','subscription','openai_primary_organization']
    assert routes['review']==['deepseek_primary','deepseek-flash','opencode_v1','api','deepseek_primary_organization']
    qualifications = {}
    for key,observe in [('helper',lambda:qualified_offline_native()[1]),
                        ('reviewer',lambda:verify_qualification(base/'q/qualification.json'))]:
        try:
            qualifications[key] = {'status':'current','sha256':observe()}
        except (OSError, ValueError) as error:
            qualifications[key] = {'status':'unavailable','reason':str(error)}
    return {'mode':'dry_run','durable_fixture_source_verified':str(source),'synthetic_candidate':candidate,
            'routes':routes,'qualifications':qualifications,
            'account_eligibility':{'writer':'unverified','reviewer':'unverified'},'provider_calls':0,
            'live_grants_issued':0,'ready_for_live_candidate':False,'ready_for_live_integration':False,
            'limits':{'implementation':1,'review_after_accepted_candidate':1,'retries':0,'fallbacks':0,'revisions':0,'deployments':0},
            'requires':['fresh durable task, source, snapshots and invocations','fresh applicable qualifications and account eligibility',
                'fresh one-use owner authorizations and task-scoped native adapters for both live routes',
                'trusted acceptance before reviewer grant','independent approved review and verified integration checks']}


def qualify_layout(base):
    """Create fresh evidence at its final path. Never relocate an earlier qualification."""
    from tools.qualify_opencode_review import qualify
    from tools.probe_managed_transport import run
    qualified_offline_native()
    transport = base/'transport'
    transport.mkdir(mode=0o700)
    qualify(base/'q')
    verify_qualification(base/'q/qualification.json')
    for folder, native_probe, case in (
        ('transport-good-final',False,'good'), ('native-good-final',True,'good'),
        ('transport-child',False,'child'), ('transport-cancel',False,'cancel'),
        ('transport-timeout',False,'timeout'),
    ):
        run(transport/folder,native=native_probe,case=case)


def main():
    if not __debug__:
        raise RuntimeError('verification requires Python assertions enabled')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase',choices=('qualify','create','continue','verify','clear-scratch','preflight'),nargs='?',default='preflight')
    parser.add_argument('--base',type=Path,default=DEFAULT_ROOT)
    parser.add_argument('--lineage',choices=('direct','recovery'),default='direct')
    args=parser.parse_args()
    os.umask(0o077)
    base=args.base
    check_root(base)
    root=base/('d' if args.lineage=='direct' else 'b')
    if args.phase=='qualify':
        qualify_layout(base)
        return
    if args.phase=='preflight':
        print(json.dumps(preflight(base,root),indent=2))
        return
    with ExitStack() as stack:
        supervisor,task=configure(stack,root,args.lineage,args.phase=='create')
        if args.phase=='create':
            expected='DONE' if args.lineage=='direct' else 'BLOCKED'
            assert supervisor.run(task).state==expected
            if expected=='BLOCKED':
                rows=supervisor.store.list_executions(task['task_id'])
                write_record(root/'prior-review.json',historical_review(root,rows[1]))
        elif args.phase=='continue':
            assert args.lineage=='recovery'
            resume(root,supervisor,task)
            assert supervisor.run(task).state=='DONE'
        elif args.phase=='clear-scratch':
            verify(supervisor,task,root,args.lineage)
            # These OpenCode HOME/scratch directories are per invocation. Only
            # remove a known child after reopening the job's terminal receipt.
            for folder in [root/'first',supervisor.offline_candidate.review_root]:
                scratch=folder/'scratch'
                if scratch.exists():
                    binding=read_record(folder/'binding.json')
                    receipt=read_record(folder/'managed/completion.json')
                    validate_completion(folder/'managed',operation_id=binding['execution_id'],
                        snapshot_id=binding['snapshot_id'],source_manifest_sha256=digest(binding['view']),
                        receipt_sha256=digest(receipt),require_success=False)
                    shutil.rmtree(scratch)
        else:
            print(json.dumps(verify(supervisor,task,root,args.lineage),indent=2))


if __name__=='__main__':
    main()
