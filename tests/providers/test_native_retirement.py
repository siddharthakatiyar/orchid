"""Generated lifecycle regressions; manager/native qualification explicitly simulated."""
from pathlib import Path
import sqlite3

import pytest

from execution.process.managed import digest,write_record
from providers import codex_account_runtime as runtime
from providers import codex_runtime_retirement as retirement
from tests.providers.test_codex_account_runtime import owned

pytestmark = pytest.mark.linux_only


def fixture(tmp_path,monkeypatch):
    monkeypatch.setattr(retirement,'qualify',lambda *a,**k:{'policy':retirement.POLICY,'simulated':True})
    monkeypatch.setattr(retirement,'validate_policy',lambda *a,**k:None)
    monkeypatch.setattr(retirement,'native_terminal',lambda *a,**k:{'simulated_native_terminal':True})
    values=owned(tmp_path,monkeypatch,retirement=True)
    inputs,source,binding,helper,lock,job,observer=values
    root=inputs.authority/'job';root.mkdir(mode=0o700)
    job.root=root
    receipt={'outcome':'succeeded','intent_sha256':digest(job.intent),'identity_sha256':digest(job.identity),'identity':job.identity}
    write_record(root/'intent.json',job.intent)
    monkeypatch.setattr(runtime,'validate_completion',lambda *a,**k:receipt)
    inputs.persist(source.operation_id,'managed-job-intent',{'root':str(root),'intent_sha256':digest(job.intent)})
    inputs.persist(source.operation_id,'managed-job-completion',{'receipt_sha256':digest(receipt)})
    return (*values,root,receipt)


def remove_generated(helper):
    for path in helper.iterdir():path.unlink()
    helper.rmdir()


@pytest.mark.parametrize('retained',[False,True])
def test_explicit_retirement_and_retention_have_different_evidence(tmp_path,monkeypatch,retained):
    inputs,source,binding,helper,lock,job,observer,root,receipt=fixture(tmp_path,monkeypatch)
    try:
        observer(job,{},1)
        lock.close()
        if not retained:remove_generated(helper) # Regression simulation, not native qualification.
        result=observer.finalize(receipt,root)
        assert result['version']==2
        assert result['terminal_helpers'][0]['disposition']==('retained' if retained else 'retired')
        assert runtime.verify_historical(inputs,source,binding)==result
        if retained:remove_generated(helper)
        assert runtime.verify_historical(inputs,source,binding)==result
    finally:lock.close()


@pytest.mark.parametrize('case',['no-observation','missing-observation','altered-observation','wrong-binding','wrong-lock',
    'invalid-inventory','partial-inventory','native-terminal-missing','early-disappearance','timeout','cancelled',
    'observed-failure','helper-substitution','root-substitution','missing-policy','borrowed-invocation'])
def test_retirement_never_turns_missing_or_invalid_evidence_into_success(tmp_path,monkeypatch,case):
    inputs,source,binding,helper,lock,job,observer,root,receipt=fixture(tmp_path,monkeypatch)
    try:
        if case!='no-observation':observer(job,{},1)
        if case=='early-disappearance':
            remove_generated(helper)
            def absent(*a,**k):raise ValueError('retirement_native_terminal_missing')
            monkeypatch.setattr(retirement,'native_terminal',absent)
            observer(job,{},1)
            assert observer.failure is not None
            monkeypatch.setattr(retirement,'native_terminal',lambda *a,**k:{'late_simulated_success':True})
        elif case in ('missing-observation','altered-observation'):
            a=inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-observation-0'))
            if case=='missing-observation':Path(a['path']).unlink()
            else:Path(a['path']).write_text('{}')
        elif case=='wrong-binding':observer.observed[str(helper)]['binding_sha256']='0'*64
        elif case=='borrowed-invocation':receipt['intent_sha256']='0'*64
        elif case=='wrong-lock':(helper/'.lock').unlink();(helper/'.lock').touch(mode=0o600)
        elif case=='invalid-inventory':(helper/'unexpected').write_text('generated')
        elif case=='partial-inventory':(helper/'apply_patch').unlink()
        elif case=='native-terminal-missing':
            def absent(*a,**k):raise ValueError('retirement_native_terminal_missing')
            monkeypatch.setattr(retirement,'native_terminal',absent)
        elif case in ('timeout','cancelled'):receipt['outcome']='timed_out' if case=='timeout' else 'cancelled'
        elif case=='observed-failure':observer.failure='runtime_attribution_unavailable'
        elif case=='helper-substitution':helper.rename(helper.with_name('codex-arg0ORIGINAL'));helper.mkdir(mode=0o700)
        elif case=='root-substitution':
            helper.parent.rename(helper.parent.with_name('original'));helper.parent.mkdir(mode=0o700)
        elif case=='missing-policy':
            def reject(*a,**k):raise ValueError('retirement_evidence_changed')
            monkeypatch.setattr(retirement,'validate_policy',reject)
        lock.close()
        if case in ('no-observation','missing-observation','altered-observation','wrong-binding','native-terminal-missing','timeout','cancelled','observed-failure','missing-policy','borrowed-invocation'):
            remove_generated(helper)
        if case in ('timeout','cancelled'):assert observer.finalize(receipt,root) is None
        else:
            with pytest.raises((ValueError,OSError)):observer.finalize(receipt,root)
        assert inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-receipt')) is None
        with pytest.raises(ValueError):runtime.verify_historical(inputs,source,binding)
    finally:lock.close()


@pytest.mark.parametrize('case',['missing','altered','downgraded'])
def test_retirement_receipt_loss_or_downgrade_cannot_use_legacy(tmp_path,monkeypatch,case):
    inputs,source,binding,helper,lock,job,observer,root,receipt=fixture(tmp_path,monkeypatch)
    try:
        observer(job,{},1);lock.close();remove_generated(helper);observer.finalize(receipt,root)
        a=inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-receipt'))
        if case=='missing':Path(a['path']).unlink()
        else:
            value=dict(a['payload']);value['version']=1 if case=='downgraded' else 999
            Path(a['path']).write_text(__import__('json').dumps(value))
        with pytest.raises((ValueError,OSError)):runtime.verify_historical(inputs,source,binding)
    finally:lock.close()


def test_diagnostics_are_safe_and_identify_final_inventory_boundary(tmp_path,monkeypatch):
    from tests.providers.test_codex_account_runtime import complete_simulated
    inputs,source,binding,helper,lock,job,observer=owned(tmp_path,monkeypatch)
    observer(job,{},1);lock.close();remove_generated(helper)
    with pytest.raises(FileNotFoundError):complete_simulated(inputs,source,binding,job,observer,monkeypatch)
    d=inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-disposition'))['payload']['diagnostic']
    assert d['stage']=='final_helper_inventory' and d['exception_type']=='FileNotFoundError' and d['errno']==2
    assert d['relative_helper']=='tmp/arg0/codex-arg0OWNED'
    assert d['managed_completion_verified'] and d['managed_outcome']=='succeeded'
    assert d['native_turn_verified'] is False
    assert str(tmp_path) not in __import__('json').dumps(d)
