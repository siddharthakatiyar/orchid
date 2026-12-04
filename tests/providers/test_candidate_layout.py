"""Prospective layouts through real capture/admission; generator is simulated."""
import os
from pathlib import Path
import sqlite3

import pytest

from execution.candidate import CandidateError, _inventory
from execution.candidate_demo import prepare_candidate_fixture
from execution.candidate_layout import PATHS, load
from execution.candidate_proposal import run_candidate_proposal
from tests.providers.test_candidate_proposal import prepared, CHECKS
from tests.execution.test_candidate_checks import SimulatedRunner


@pytest.mark.linux_only
def test_layout_is_not_source_or_git_output(tmp_path, monkeypatch):
    operation = prepared(tmp_path, monkeypatch, mount_scaffolds=True)
    inputs, source = operation.request.inputs, operation.request.source
    layout = load(inputs,source,required=True)
    assert inputs.source_inventory(source)[0] == source.files
    with pytest.raises(ValueError): _inventory(Path(source.directory),inputs.limits,inputs.git.object_format)
    result = run_candidate_proposal(operation,checks=CHECKS,check_runner=SimulatedRunner())
    assert result['status']=='candidate_produced'
    assert result['verification'].verified
    assert not result['candidate_accepted']  # checks here are explicitly simulated
    assert result['capture'].directories == ()
    assert result['admission'].changed_paths == ('greeting.py','test_greeting.py')
    assert not set(PATHS) & {f.path for f in inputs.revision_files(result['receipt'].commit_id)}
    assert load(inputs,source)==layout


@pytest.mark.parametrize('case',['unbound','replacement','nonempty','link','file','missing','nested','extra-control','mode','extra-file','layout-file-lost','layout-row-lost'])
def test_complete_inventory_never_hides_untrusted_paths(tmp_path,monkeypatch,case):
    op=prepared(tmp_path,monkeypatch,mount_scaffolds=case!='unbound')
    inputs,source=op.request.inputs,op.request.source
    root=Path(source.directory);p=root/'.git'
    if case=='unbound':p.mkdir()
    elif case=='replacement':
        p.rename(root/'saved');p.mkdir(mode=0o700)
    elif case=='nonempty':(p/'config').write_text('generated')
    elif case=='link':p.rmdir();p.symlink_to(inputs.authority,target_is_directory=True)
    elif case=='file':p.rmdir();p.write_text('generated')
    elif case=='missing':p.rmdir()
    elif case=='nested':(root/'nested').mkdir();(root/'nested/.git').mkdir()
    elif case=='extra-control':(root/'.ssh').mkdir()
    elif case=='mode':(root/'greeting.py').chmod(0o600)
    elif case=='extra-file':(root/'unowned.py').write_text('generated')
    else:
        a=inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'source-layout'))
        if case=='layout-file-lost':Path(a['path']).unlink()
        else:
            with sqlite3.connect(inputs.store.database_path) as db:db.execute('DELETE FROM supervisor_artifacts WHERE id=?',(a['id'],))
    result=run_candidate_proposal(op,checks=CHECKS,check_runner=SimulatedRunner())
    assert result['status']=='proposal_rejected'
    assert not inputs.git.text('for-each-ref','--format=%(refname)','refs/orchid/candidates/')


@pytest.mark.linux_only
def test_lost_layout_after_capture_cannot_reopen_legacy(tmp_path,monkeypatch):
    op=prepared(tmp_path,monkeypatch,mount_scaffolds=True)
    result=run_candidate_proposal(op,checks=CHECKS,check_runner=SimulatedRunner())
    inputs,source=op.request.inputs,op.request.source
    record=inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'source-layout'))
    Path(record['path']).unlink()
    with sqlite3.connect(inputs.store.database_path) as db:db.execute('DELETE FROM supervisor_artifacts WHERE id=?',(record['id'],))
    with pytest.raises(CandidateError,match='layout_missing'):
        inputs.verify_capture(source,result['capture'])


@pytest.mark.linux_only
@pytest.mark.parametrize('case',['populate','transient','replace','link','nested','addition','mode'])
def test_postspawn_mutations_reach_real_capture_and_admission(tmp_path,monkeypatch,case):
    op=prepared(tmp_path,monkeypatch,mode='layout-'+case,mount_scaffolds=True)
    if case in ('addition','mode','nested'):
        result=run_candidate_proposal(op,checks=CHECKS,check_runner=SimulatedRunner())
        assert result['status']=='admission_rejected'
        assert result['admission'].violations
    else:
        with pytest.raises((ValueError,OSError)):
            run_candidate_proposal(op,checks=CHECKS,check_runner=SimulatedRunner())
    assert not op.request.inputs.git.text('for-each-ref','--format=%(refname)','refs/orchid/candidates/')


@pytest.mark.linux_only
def test_capture_projection_is_required_and_complete(tmp_path,monkeypatch):
    op=prepared(tmp_path,monkeypatch,mount_scaffolds=True)
    result=run_candidate_proposal(op,checks=CHECKS,check_runner=SimulatedRunner())
    inputs,source=op.request.inputs,op.request.source
    a=inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'source-projection'))
    value=a['payload']
    assert set(value['raw_entries']) == set(PATHS)|{'greeting.py','test_greeting.py','README.md'}
    assert value['excluded_scaffolds']==list(PATHS)
    Path(a['path']).unlink()
    with pytest.raises((ValueError,OSError)):inputs.verify_capture(source,result['capture'])


@pytest.mark.parametrize('name',PATHS)
def test_exclusive_preparation_does_not_adopt_preexisting_empty_name(tmp_path,name):
    from execution.candidate_layout import create
    inputs,source=prepare_candidate_fixture(tmp_path/'fixture',operation_id='exclusive')
    p=Path(source.directory)/name;p.mkdir(mode=0o700)
    before=p.stat().st_ino
    with pytest.raises(FileExistsError):create(inputs,source)
    assert p.stat().st_ino==before and list(p.iterdir())==[]
    assert inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'source-layout')) is None


def test_source_root_substitution_cannot_borrow_layout(tmp_path):
    inputs,source=prepare_candidate_fixture(tmp_path/'fixture',operation_id='root-bound',mount_scaffolds=True)
    p=Path(source.directory);p.rename(p.with_name('original'));p.mkdir(mode=0o700)
    for name in PATHS:(p/name).mkdir(mode=0o700)
    with pytest.raises(CandidateError,match='root_changed'):inputs.source_inventory(source)
