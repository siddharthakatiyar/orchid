"""Generated controller/proof records; intercepted native dispatch, never a model.

The production qualifier, historical receipt verifier, gateway, adapter, manifest
and exclusive reservation code execute. Only host/status observations and the
process creation boundary are simulated. No qualify_proposal success patch.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import threading

import pytest

from contracts import CancellationToken
from execution.candidate_demo import prepare_candidate_fixture
from execution.process import ProcessExecutionError
from execution.process.managed import digest, read_record
from providers import codex_account_runtime as runtime
from providers import codex_trial_authorization as trial
from providers.codex_launch import CODEX_PARENT_PATH
from providers.codex_qualification import evaluate_account_trial_prerequisites
from providers.proposal import verify_proposal_link
from tests.execution.test_managed_jobs import evidence as job_evidence
from tests.providers.test_codex_account_status import account
from tests.providers.test_managed_proposal_qualification import fixture

pytestmark = pytest.mark.linux_only


def historical(root, operation_id, template):
    """Closed simulated runtime receipt, validated by the real historical APIs."""
    inputs, source = prepare_candidate_fixture(root, operation_id=operation_id)
    binding = deepcopy(template)
    binding.update(operation_id=operation_id, snapshot_id='simulated-' + operation_id,
                   source_sha256=source.sha256,
                   topology={'source': source.directory, 'scratch': str(root/'scratch'),
                             'authority': str(inputs.authority)})
    inputs.persist(operation_id, 'native-runtime-binding', binding)
    jobroot = inputs.authority/'job'
    intent, identity, initial, completion = job_evidence(jobroot, operation=operation_id,
        command=[binding['pinned_binary']], snapshot=binding['snapshot_id'], source=source.sha256)
    intent['launch'].update(cwd=source.directory, creation_mask='0077',
        environment={'HOME':binding['home'],'CODEX_HOME':binding['root'],'PATH':CODEX_PARENT_PATH})
    intent['launch_sha256'] = digest(intent['launch'])
    initial['UMask'] = completion['terminal']['UMask'] = '0077'
    completion.update(intent_sha256=digest(intent), initial_sha256=digest(initial))
    for name, value in (('intent', intent), ('initial', initial), ('completion', completion)):
        (jobroot/(name+'.json')).write_text(json.dumps(value))
    inputs.persist(operation_id, 'managed-job-intent', {'root':str(jobroot),'intent_sha256':digest(intent)})
    inputs.persist(operation_id, 'managed-job-completion', {'receipt_sha256':digest(completion)})
    inventory = {'helper':{'path':binding['root']+'/tmp/arg0/codex-arg0'+operation_id}, 'findings':[]}
    observation = {'binding_sha256':digest(binding),'managed_intent_sha256':digest(intent),
        'managed_identity_sha256':digest(identity),'cgroup':identity['cgroup'],'inventory':inventory}
    inputs.persist(operation_id, 'account-runtime-observation-0', observation)
    receipt = {'version':1,'mode':runtime.ACCOUNT_MODE,'binding_sha256':digest(binding),
        'operation_id':operation_id,'snapshot_id':binding['snapshot_id'],'source_sha256':source.sha256,
        'disposition':'complete','findings':[],'managed_root':str(jobroot),
        'completion_sha256':digest(completion),'observations':[observation],'inventories':[inventory],
        'terminal_requirement':'exact_helper_present_and_unchanged_after_whole_job_completion'}
    inputs.persist(operation_id, 'account-runtime-receipt', receipt)
    assert runtime.verify_historical(inputs,source,binding) == receipt
    return inputs,source,binding


def native_fixture(tmp_path, monkeypatch, *, issue=True):
    monkeypatch.setattr(trial, 'CONTROLLER_ROOT', tmp_path/'controller'/'fixed-approval')
    home, root = account(tmp_path)
    binary = tmp_path/'native-fixture'
    observed_at = datetime.now(UTC).isoformat()
    def status(*a, **k):
        return {'native_binary':str(binary),'native_sha256':sha256(binary.read_bytes()).hexdigest(),
                'authority':str(tmp_path/'status'),
                'normalized':{'status':'local_account_label_observed','observed_at':observed_at,
                              'remote_credentials_verified':False,'generation_qualified':False}}
    monkeypatch.setattr(runtime, 'validate_status', status)
    operation, profile, evidence = fixture(tmp_path,monkeypatch,account_runtime=(home,root,tmp_path/'status'))
    adapter = operation.adapter
    adapter.engine_config = replace(adapter.engine_config,binary_path=binary)
    adapter.capabilities = replace(adapter.capabilities,binary_path=binary)
    evidence['scope'] = 'account_restricted_trial_prerequisites'
    evidence.pop('fixture_executable')
    adapter.engine_config.qualification_path.write_text(json.dumps(evidence))
    adapter.engine_config.qualification_path.chmod(0o600)
    selected = adapter.process_runner.runtime_binding
    generated = deepcopy(selected)
    generated.update(home=str(tmp_path/'generated-home'),root=str(tmp_path/'generated-home/.codex'))
    proofs = [historical(tmp_path/'proof-one','one',generated),
              historical(tmp_path/'proof-two','two',generated),
              historical(tmp_path/'proof-selected','selected',selected)]
    decision = evaluate_account_trial_prerequisites(adapter,operation.request,profile,account_proofs=proofs)
    assert decision['status']=='eligible_for_separately_authorized_restricted_trial',decision
    if issue:
        operation = trial.provision_restricted_trial(operation,profile,account_proofs=proofs)
    return operation,profile,evidence,proofs


def invoke(operation, token=None):
    return operation.gateway.invoke_proposal(operation.request,token,
        selected_target=operation.prepared.selected_target,
        child_environment=operation.prepared.child_environment)


def intercept(monkeypatch, operation, profile, *, cancel=None, gate=None, gate_timeout=10):
    calls = []
    scope = trial.controller_root(operation.request.authorization)
    runner = operation.adapter.process_runner
    def start(command, **kwargs):
        calls.append(tuple(command))
        assert command[0] == str(operation.adapter.engine_config.binary_path)
        assert (scope/'reservation.json').is_file()
        reservation = read_record(scope/'reservation.json')
        root = Path(reservation['managed_root'])
        root.mkdir(mode=0o700)
        managed = {'operation_id':operation.request.source.operation_id,
            'snapshot_id':operation.request.snapshot.snapshot_id,'unit':'simulated-unit',
            'source_manifest_sha256':operation.request.source.sha256,
            'launch':{'creation_mask':'0077','cwd':operation.request.source.directory,
                'environment':{'HOME':str(operation.adapter.engine_config.parent_home_path),
                    'CODEX_HOME':str(operation.adapter.engine_config.parent_codex_home_path),'PATH':CODEX_PARENT_PATH}}}
        runner.on_intent(managed,root)
        for _ in range(3):
            assert operation.adapter.qualify_proposal(operation.request,profile).status=='ready'
        if gate:
            gate[0].set(); assert gate[1].wait(gate_timeout)
        if cancel:
            cancel.cancel()
            with pytest.raises(ProcessExecutionError, match='proposal_cancelled_before_release'):
                runner.before_release()
            assert not (scope/'release-authorized.json').exists()
        else:
            runner.before_release()
            assert (scope/'release-authorized.json').is_file()
        raise ProcessExecutionError('simulated_native_boundary_no_process_created')
    monkeypatch.setattr(runner,'start',start)
    return calls


def test_qualified_native_path_reaches_managed_boundary_without_model(tmp_path,monkeypatch):
    from execution.candidate_proposal import dry_run_candidate_proposal
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    for _ in range(3):
        assert operation.adapter.qualify_proposal(operation.request,profile).status=='ready'
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()
    assert dry_run_candidate_proposal(operation).status=='ready'
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()
    calls=intercept(monkeypatch,operation,profile)
    result=invoke(operation)
    assert result.raw.safe_error_code=='proposal_managed_transport_failed'
    assert len(calls)==1 and result.proposal is None
    disposition=read_record(trial.CONTROLLER_ROOT/'disposition.json')
    assert disposition['actual_dispatch_count']==0 and not disposition['allowance_reusable']
    assert invoke(operation).raw.safe_error_code=='proposal_invocation_already_attempted'
    assert len(calls)==1
    assert not operation.request.inputs.git.text('for-each-ref','--format=%(refname)','refs/orchid/candidates/')


@pytest.mark.parametrize('mutation',['absent','hash-only','caller-object','caller-json','wrong-task','wrong-source',
    'wrong-snapshot','model','billing','account','path','limits','qualification-missing',
    'qualification-stale','qualification-tampered','proof-missing','proof-tampered',
    'link-removed','link-altered','grant-altered','grant-removed','fixture-evidence','stop-all'])
def test_native_authorization_negative_public_gate(tmp_path,monkeypatch,mutation):
    operation,profile,evidence,proofs=native_fixture(tmp_path,monkeypatch)
    request=operation.request;adapter=operation.adapter;inputs=request.inputs;source=request.source
    if mutation=='absent': request=replace(request,authorization=None)
    elif mutation=='hash-only': request=replace(request,authorization=trial.OWNER_APPROVAL_REFERENCE)
    elif mutation=='caller-object':
        request=replace(request,authorization=trial.RestrictedTrialAuthorization(request.authorization.record_sha256))
    elif mutation=='caller-json':
        arbitrary=tmp_path/'caller-authorization.json'
        arbitrary.write_text(json.dumps({'owner_approval_reference':trial.OWNER_APPROVAL_REFERENCE,'allow':True}))
        request=replace(request,authorization={'path':str(arbitrary),'sha256':sha256(arbitrary.read_bytes()).hexdigest()})
    elif mutation=='wrong-task': request=replace(request,source=replace(source,task_id='other'))
    elif mutation=='wrong-source': request=replace(request,source=replace(source,directory=str(tmp_path/'different-source')))
    elif mutation=='wrong-snapshot': request=replace(request,snapshot=replace(request.snapshot,snapshot_id='cfgsnap-v1-'+'0'*64))
    elif mutation=='model': adapter.selected_target=replace(adapter.selected_target,native_model_id='wrong')
    elif mutation=='billing': adapter.selected_target=replace(adapter.selected_target,billing_mode='api')
    elif mutation=='account': adapter.engine_config=replace(adapter.engine_config,parent_codex_home_path=tmp_path/'other-account')
    elif mutation=='path': adapter.engine_config=replace(adapter.engine_config,binary_path=tmp_path/'other-native')
    elif mutation=='limits': adapter.engine_config=replace(adapter.engine_config,max_total_output_bytes=1234)
    elif mutation=='qualification-missing': adapter.engine_config.qualification_path.unlink()
    elif mutation in ('qualification-stale','qualification-tampered','fixture-evidence'):
        if mutation=='qualification-stale': evidence['expires_at']='2000-01-01T00:00:00Z'
        elif mutation=='qualification-tampered': evidence['creation_mask']='0022'
        else: evidence.update(scope='deterministic_fixture_only',fixture_executable=evidence['native_binary'])
        adapter.engine_config.qualification_path.write_text(json.dumps(evidence))
    elif mutation.startswith('proof-'):
        p=proofs[0][0].authority/'manifests'/f'candidate-v1-one-account-runtime-receipt.json'
        if mutation=='proof-missing': p.unlink()
        else: p.write_text('{}')
    elif mutation.startswith('link-'):
        p=inputs.authority/'manifests'/f'candidate-v1-{source.operation_id}-restricted-trial-authorization.json'
        if mutation=='link-removed': p.unlink()
        else: p.write_text('{}')
    elif mutation=='grant-altered': (trial.CONTROLLER_ROOT/'authorization.json').write_text('{}')
    elif mutation=='grant-removed': (trial.CONTROLLER_ROOT/'authorization.json').unlink()
    else: inputs.store.set_control_mode('STOPPED')
    decision=adapter.qualify_proposal(request,profile)
    assert decision.status=='misconfigured',(mutation,decision)
    monkeypatch.setattr(adapter.process_runner,'start',lambda *a,**k:pytest.fail('unexpected native launch'))
    outcome=invoke(replace(operation,request=request))
    assert outcome.proposal is None
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


def test_approval_cannot_be_reissued_or_attached_to_new_fixture(tmp_path,monkeypatch):
    operation,profile,_,proofs=native_fixture(tmp_path,monkeypatch)
    with pytest.raises(FileExistsError): trial.provision_restricted_trial(operation,profile,account_proofs=proofs)
    other=replace(operation,request=replace(operation.request,source=replace(operation.request.source,directory=str(tmp_path/'different-source'))))
    with pytest.raises(ValueError,match='wrong_invocation'):
        trial.attach_restricted_trial(other,trial.load_restricted_trial_authorization())


def test_concurrent_public_callers_only_one_reaches_dispatch_boundary(tmp_path,monkeypatch):
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    gate=(threading.Event(),threading.Event())
    calls=intercept(monkeypatch,operation,profile,gate=gate)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(invoke,operation)
        assert gate[0].wait(10)
        second=pool.submit(invoke,operation).result(timeout=10)
        gate[1].set()
        first.result(timeout=10)
    assert second.raw.safe_error_code=='proposal_invocation_already_attempted'
    assert len(calls)==1


def test_cancellation_before_release_never_executes_target(tmp_path,monkeypatch):
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    token=CancellationToken();calls=intercept(monkeypatch,operation,profile,cancel=token)
    result=invoke(operation,token)
    assert result.proposal is None and len(calls)==1
    assert read_record(trial.CONTROLLER_ROOT/'disposition.json')['actual_dispatch_count']==0


def test_restart_after_reservation_never_redispatches(tmp_path,monkeypatch):
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    calls=intercept(monkeypatch,operation,profile)
    invoke(operation)
    # Simulated crash snapshot: durable reservation, no terminal observation.
    (trial.CONTROLLER_ROOT/'disposition.json').unlink()
    restarted=trial.attach_restricted_trial(operation,trial.load_restricted_trial_authorization())
    assert invoke(restarted).raw.safe_error_code=='proposal_invocation_already_attempted'
    assert len(calls)==1


def test_pre_cancel_does_not_reserve(tmp_path,monkeypatch):
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    token=CancellationToken();token.cancel()
    assert invoke(operation,token).raw.adapter_status.value=='cancelled'
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


def test_same_approval_rejects_another_genuinely_prepared_root(tmp_path,monkeypatch):
    from tests.providers.test_candidate_proposal import prepared
    operation,_,_,_=native_fixture(tmp_path,monkeypatch)
    other_root=tmp_path/'other';other_root.mkdir(mode=0o700)
    engine=operation.adapter.engine_config
    other=prepared(other_root,monkeypatch,qualify=False,managed=True,native_binary=engine.binary_path,
        account_runtime=(engine.parent_home_path,engine.parent_codex_home_path,tmp_path/'status'))
    with pytest.raises(ValueError,match='wrong_invocation'):
        trial.attach_restricted_trial(other,trial.load_restricted_trial_authorization())
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


def test_authorization_expiry_is_independent_of_valid_prerequisites(tmp_path,monkeypatch):
    from datetime import timedelta
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    class Later(datetime):
        @classmethod
        def now(cls,tz=None): return datetime.now(tz)+timedelta(hours=3)
    monkeypatch.setattr(trial,'datetime',Later)
    assert operation.adapter.qualify_proposal(operation.request,profile).status=='misconfigured'
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


@pytest.mark.parametrize('mutation',['link','reservation','managed-link','stop'])
def test_pre_release_revalidates_authority_and_control(tmp_path,monkeypatch,mutation):
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    runner=operation.adapter.process_runner
    original=runner.on_intent
    def alter(intent,root):
        original(intent,root)
        if mutation=='link':
            p=operation.request.inputs.authority/'manifests'/'candidate-v1-proposal-test-restricted-trial-authorization.json'
            p.unlink()
        elif mutation=='reservation':
            (trial.CONTROLLER_ROOT/'reservation.json').write_text('{}')
        elif mutation=='managed-link':
            (trial.CONTROLLER_ROOT/'managed-reservation.json').write_text('{}')
        else: operation.request.inputs.store.set_control_mode('STOPPED')
    monkeypatch.setattr(runner,'on_intent',alter)
    calls=[]
    def boundary(command,**kwargs):
        calls.append(command)
        reservation=read_record(trial.CONTROLLER_ROOT/'reservation.json')
        root=Path(reservation['managed_root']);root.mkdir(mode=0o700)
        binding=runner.runtime_binding
        intent={'operation_id':operation.request.source.operation_id,'snapshot_id':operation.request.snapshot.snapshot_id,
            'source_manifest_sha256':operation.request.source.sha256,'unit':'simulated',
            'launch':{'cwd':operation.request.source.directory,'creation_mask':'0077',
                'environment':{'HOME':binding['home'],'CODEX_HOME':binding['root'],'PATH':CODEX_PARENT_PATH}}}
        runner.on_intent(intent,root)
        with pytest.raises((ValueError,KeyError,OSError)):
            runner.before_release()
        assert not (trial.CONTROLLER_ROOT/'release-authorized.json').exists()
        raise ProcessExecutionError('simulated_pre_release_rejection')
    monkeypatch.setattr(runner,'start',boundary)
    result=invoke(operation)
    assert len(calls)==1 and result.proposal is None


def test_transport_and_disposition_do_not_preapprove_capture(tmp_path,monkeypatch):
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    intercept(monkeypatch,operation,profile)
    invoke(operation)
    with pytest.raises((ValueError,OSError)):
        verify_proposal_link(operation.request.inputs,operation.request.source)


def test_simultaneous_atomic_reservation_has_one_winner(tmp_path,monkeypatch):
    from execution.candidate import CandidateError
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    reserve=trial.reserve_restricted_trial
    captured=[]
    def stop_at_reservation(*args):
        captured.append(args)
        raise CandidateError('simulated_stop_before_reservation')
    monkeypatch.setattr(trial,'reserve_restricted_trial',stop_at_reservation)
    assert invoke(operation).proposal is None
    assert len(captured)==1 and not (trial.CONTROLLER_ROOT/'reservation.json').exists()
    monkeypatch.setattr(trial,'reserve_restricted_trial',reserve)
    barrier=threading.Barrier(2)
    def contender():
        barrier.wait(timeout=10)
        try:
            reserve(*captured[0])
            return True
        except (OSError,ValueError):
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:contender(),range(2)))
    assert sorted(results)==[False,True]
    assert (trial.CONTROLLER_ROOT/'reservation.json').is_file()
    assert not (trial.CONTROLLER_ROOT/'managed-reservation.json').exists()


def test_prepared_diagnostic_does_not_consume_authorization(tmp_path,monkeypatch):
    from tools.evaluate_account_trial import diagnose_prepared_trial
    operation,profile,_,proofs=native_fixture(tmp_path,monkeypatch,issue=False)
    before=diagnose_prepared_trial(operation,account_proofs=proofs)
    assert before['prepared_gate']['status']=='misconfigured'
    operation=trial.provision_restricted_trial(operation,profile,account_proofs=proofs)
    after=diagnose_prepared_trial(operation,account_proofs=proofs)
    assert after['prepared_gate']['status']=='ready'
    assert after['provider_dispatch_count']==0 and not after['reservation_created']
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()


def test_trial_driver_preserves_intercepted_outcome_and_commit_barrier(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from tools import run_restricted_candidate as driver
    from providers.codex_qualification import managed_proposal_code_binding
    operation,profile,_,_=native_fixture(tmp_path,monkeypatch)
    monkeypatch.setattr(driver,'CONTROLLER_ROOT',trial.CONTROLLER_ROOT)
    calls=intercept(monkeypatch,operation,profile)
    checks=SimpleNamespace(qualification_path=tmp_path/'simulated-check-qualification')
    readiness={'simulated_contained_readiness':True}
    record={'code_binding':managed_proposal_code_binding(),'contained_readiness':readiness}
    monkeypatch.setattr(driver,'contained_readiness',lambda *a:(readiness,checks))
    def git(argv,**kwargs):
        if 'rev-parse' in argv:return 'a'*40
        if 'branch' in argv:return 'integration/mvp-foundation'
        return ''
    monkeypatch.setattr(driver.subprocess,'check_output',git)
    with pytest.raises(ValueError,match='implementation_commit'):
        driver.execute(operation,checks,record,'b'*40)
    assert not (trial.CONTROLLER_ROOT/'reservation.json').exists()
    summary=driver.execute(operation,checks,record,'a'*40)
    assert summary['status']=='proposal_rejected' and len(calls)==1
    assert summary['usage'] is None and summary['dispatch']['actual_dispatch_count']==0
    assert summary['charge_usd']=='unknown'
