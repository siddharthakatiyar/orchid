"""Fixed D3.3 bootstrap gates; intercepted native transport, no real generation."""
from dataclasses import replace
import pytest
from execution.candidate import CandidateError
from execution.candidate_proposal import dry_run_candidate_proposal
from execution.process.managed import read_record
from providers import codex_trial_authorization as trial
from tests.providers.test_third_writer_trial import third_fixture, fake_host_launch_observation
from tests.providers.test_restricted_trial_authorization import intercept, invoke

pytestmark = pytest.mark.linux_only


def pair_fixture(tmp_path, monkeypatch):
    *_, op, profile, proofs, baseline = third_fixture(tmp_path, monkeypatch, issue=False)
    monkeypatch.setattr(trial, 'RUNTIME_PAIR_ROOT', tmp_path/'controller'/'first-contact')
    # Select the generated executable only inside this intercepted test fixture.
    binary = op.adapter.engine_config.binary_path
    monkeypatch.setattr('providers.codex_launch.qualified_offline_native', lambda: (binary, 'simulated'))
    return op, profile, proofs, baseline


def test_unknown_requires_explicit_fixed_grant_and_failed_contact_cannot_retry(tmp_path, monkeypatch):
    op, profile, proofs, baseline = pair_fixture(tmp_path, monkeypatch)
    assert dry_run_candidate_proposal(op).reason_code == 'codex_candidate_restricted_trial_authorization_required'
    status = dict(op.adapter.process_runner.runtime_binding['status']['normalized'])
    assert status['generation_qualified'] is False and status['remote_credentials_verified'] is False
    op = trial.provision_runtime_pair_trial(op, profile, account_proofs=proofs)
    assert dry_run_candidate_proposal(op).status == 'ready'
    grant = read_record(trial.RUNTIME_PAIR_ROOT/'authorization.json')
    decision = grant['binding']['first_contact']
    assert decision['remote_account_model_eligibility'] == 'UNKNOWN'
    assert decision['bootstrap_admission'] == 'ALLOWED'
    assert decision['generation_qualified'] is False
    assert op.adapter.process_runner.runtime_binding['status']['normalized'] == status
    reference = trial.authorization_reference(op.request.authorization)
    assert trial._authorization_from_reference(reference) == op.request.authorization
    assert trial.controller_root() != trial.RUNTIME_PAIR_ROOT
    calls = intercept(monkeypatch, op, profile)
    assert invoke(op).proposal is None and len(calls) == 1
    assert not read_record(trial.RUNTIME_PAIR_ROOT/'disposition.json')['allowance_reusable']
    assert invoke(op).proposal is None and len(calls) == 1
    loaded = trial.load_restricted_trial_authorization(runtime_pair=True)
    assert invoke(replace(op, request=replace(op.request, authorization=loaded))).proposal is None
    assert len(calls) == 1
    # Simulate interruption after release: absence of a terminal disposition
    # cannot refund the durable reservation or permit another dispatch.
    (trial.RUNTIME_PAIR_ROOT/'disposition.json').unlink()
    assert invoke(replace(op, request=replace(op.request, authorization=loaded))).proposal is None
    assert len(calls) == 1
    with pytest.raises(CandidateError, match='scope_already_used'):
        trial.provision_runtime_pair_trial(op, profile, account_proofs=proofs)
    for path, data in baseline.items():
        from pathlib import Path
        assert Path(path).read_bytes() == data


@pytest.mark.parametrize('mutation', ['offline', 'binary', 'account', 'model', 'provider', 'billing',
    'source', 'snapshot', 'review', 'revise', 'integration', 'status-promotion', 'signed-out', 'capability'])
def test_bootstrap_preserves_local_and_exact_request_gates(tmp_path, monkeypatch, mutation):
    op, profile, proofs, _ = pair_fixture(tmp_path, monkeypatch)
    if mutation == 'offline':
        monkeypatch.setattr('providers.codex_launch.qualified_offline_native', lambda: (_ for _ in ()).throw(ValueError('missing qualification')))
    elif mutation == 'binary':
        op.adapter.engine_config = replace(op.adapter.engine_config, binary_path=tmp_path/'wrong')
    elif mutation == 'account':
        op.adapter.process_runner.runtime_binding['root'] = str(tmp_path/'wrong-account')
    elif mutation in ('model', 'provider', 'billing'):
        from config.schema import ProviderFamily, BillingMode
        field, value = {'model':('native_model_id','wrong'), 'provider':('provider_family',ProviderFamily.LOCAL_MOCK),
            'billing':('billing_mode',BillingMode.API)}[mutation]
        op.adapter.selected_target = replace(op.adapter.selected_target, **{field:value})
    elif mutation == 'source':
        op = replace(op, request=replace(op.request, source=replace(op.request.source, task_id='wrong')))
    elif mutation == 'snapshot':
        op = replace(op, request=replace(op.request, snapshot=replace(op.request.snapshot, snapshot_id='wrong')))
    elif mutation in ('review','revise','integration'):
        op = replace(op, request=replace(op.request, snapshot=replace(op.request.snapshot, lifecycle_role=mutation)))
    elif mutation in ('status-promotion','signed-out'):
        status = op.adapter.process_runner.runtime_binding['status']['normalized']
        status['generation_qualified' if mutation=='status-promotion' else 'status'] = True if mutation=='status-promotion' else 'not_logged_in'
    elif mutation == 'capability':
        op.adapter.capabilities = replace(op.adapter.capabilities, available_model_ids=('different-model',))
    with pytest.raises((ValueError, OSError, RuntimeError)):
        trial.provision_runtime_pair_trial(op, profile, account_proofs=proofs)
    assert not trial.RUNTIME_PAIR_ROOT.exists()


def test_expired_grant_and_conflicting_or_unissued_scope_reject(tmp_path, monkeypatch):
    op, profile, proofs, _ = pair_fixture(tmp_path, monkeypatch)
    op = trial.provision_runtime_pair_trial(op, profile, account_proofs=proofs)
    with pytest.raises(CandidateError):
        trial.controller_root(replace(op.request.authorization, third_trial=True))
    with pytest.raises(CandidateError):
        trial.controller_root(trial.RestrictedTrialAuthorization(op.request.authorization.record_sha256, runtime_pair=True))
    from datetime import datetime, UTC, timedelta
    class Future(datetime):
        @classmethod
        def now(cls, tz=None): return datetime.now(UTC)+timedelta(days=3)
    monkeypatch.setattr(trial,'datetime',Future)
    assert dry_run_candidate_proposal(op).status != 'ready'
    assert not (trial.RUNTIME_PAIR_ROOT/'reservation.json').exists()
