"""Faults at the durable fixture boundary, with no real account or model."""

import pytest

from execution.process.managed import ManagedJob, read_record, write_record
from providers.codex_permissions import CodexInvocationScratch, CodexPermissionError
from tools.probe_durable_lifecycle import directory_identity, original_source


@pytest.mark.parametrize('replacement', ['absent','directory','symlink'])
def test_original_source_cannot_be_reconstructed(tmp_path, replacement):
    source = tmp_path/'source'
    source.mkdir(mode=0o700)
    write_record(tmp_path/'writer-dispatch.json', {'source':str(source),'identity':directory_identity(source)})
    original = source.rename(tmp_path/'original')
    if replacement == 'directory':
        source.mkdir(mode=0o700)
    elif replacement == 'symlink':
        source.symlink_to(original, target_is_directory=True)
    with pytest.raises((ValueError,OSError)):
        original_source(tmp_path)


@pytest.mark.linux_only
def test_active_managed_launch_with_unavailable_scratch_retains_reservation(tmp_path):
    worktree = tmp_path/'source'
    worktree.mkdir()
    parent = tmp_path/'parent'
    parent.mkdir(mode=0o700)
    scratch = CodexInvocationScratch.create(scratch_base=tmp_path/'scratch',invocation_id='missing-scratch',
        worktree_path=worktree,parent_tmp=parent,protected_roots=())
    job = ManagedJob(tmp_path/'managed')
    marker = tmp_path/'must-not-execute'
    def unavailable_before_release():
        assert (job.root/'identity.json').exists()
        scratch.tmp.rename(scratch.root/'withheld')
        scratch.validate_temp_mapping()
    kwargs = dict(operation_id='missing-scratch',cwd=worktree,environment={'PATH':'/usr/bin:/bin'},
                  creation_mask='0077',before_release=unavailable_before_release)
    with pytest.raises(CodexPermissionError):
        job.start(['/usr/bin/touch',str(marker)],**kwargs)
    assert not marker.exists() and not (job.root/'release').exists()
    assert read_record(job.root/'completion.json')['outcome']=='uncertain'
    with pytest.raises(FileExistsError):
        ManagedJob(job.root).start(['/usr/bin/touch',str(marker)],**kwargs)


def test_expired_reviewer_qualification_blocks_even_with_matching_runtime(tmp_path, monkeypatch):
    from providers import opencode_review_runtime as runtime
    record = {'version':'opencode-review-offline-v1','identity':{'test':True},
              'real_generation_calls':0,'checks':{'native_json':True},'expires_at':'2000-01-01T00:00:00+00:00'}
    path = tmp_path/'qualification.json'
    write_record(path,record)
    monkeypatch.setattr(runtime,'runtime_identity',lambda:record['identity'])
    with pytest.raises(ValueError,match='opencode_review_qualification_invalid'):
        runtime.verify_qualification(path)


def test_reopening_rejects_changed_git_object_bytes(tmp_path):
    import subprocess
    from git.candidate import CandidateGit, CandidateGitError
    repo = tmp_path/'repo'
    subprocess.run(['git','init','-q',repo],check=True)
    authority = tmp_path/'authority'
    authority.mkdir(mode=0o700)
    git = CandidateGit(repo,authority)
    def store(data):
        return subprocess.check_output(['git','-C',repo,'hash-object','-w','--stdin'],input=data).decode().strip()
    original = store(b'original')
    foreign = store(b'altered!')
    objects = repo/'.git/objects'
    original_path = objects/original[:2]/original[2:]
    original_path.unlink()
    original_path.write_bytes((objects/foreign[:2]/foreign[2:]).read_bytes())
    with pytest.raises(CandidateGitError):
        git.read_object(original,'blob',limit=64)
