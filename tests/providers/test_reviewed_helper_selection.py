"""Exact selection and offline scope tests. No native workload or root mutation."""
import errno
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tomllib
from types import SimpleNamespace

import pytest

from providers import codex_launch as launch
from providers.codex_cli import CodexEngineConfig, build_codex_parent_environment
from providers.codex_host_qualification import _sandbox_command, run_codex_host_qualification
from providers.codex_permissions import CodexInvocationScratch, build_permission_profile, MODEL_SHELL_PATH
from providers.codex_qualification import evaluate_qualification
from tests.providers.test_codex_containment_qualification import _evidence, _facts, _inside_window


@pytest.mark.linux_only
def test_only_typed_reviewed_candidate_is_accepted():
    for candidate in ('/usr/bin/bwrap', launch.REVIEWED_CANDIDATE.value, object(), {'sha256':launch.APPROVED_BWRAP_SHA256}):
        with pytest.raises(ValueError, match='unreviewed qualification candidate'):
            launch.observe_parent_launch(candidate=candidate)


@pytest.mark.parametrize('field', ['getuid','geteuid','getgid','getegid'])
def test_host_root_cannot_control_probes(monkeypatch, field):
    monkeypatch.setattr(launch.os, field, lambda:0)
    with pytest.raises(ValueError, match='ordinary Orchid'):
        launch.require_ordinary_controller()


@pytest.fixture
def approved_file(tmp_path, monkeypatch):
    p=tmp_path/'bwrap';p.write_bytes(b'fixture');p.chmod(0o755)
    original=launch.os.fstat
    def fstat(fd):
        s=original(fd);fields=list(s);fields[4]=fields[5]=0
        return os.stat_result(fields)
    monkeypatch.setattr(launch.os,'fstat',fstat)
    monkeypatch.setattr(launch,'_trusted_directory',lambda path:None)
    return p,sha256(b'fixture').hexdigest()


@pytest.mark.linux_only
def test_exact_bytes_are_checked(approved_file):
    p,digest=approved_file
    assert launch._exact_file(p,digest,7,0o755)==digest
    p.write_bytes(b'changed')
    with pytest.raises(ValueError,match='identity changed'):
        launch._exact_file(p,digest,7,0o755)


@pytest.mark.parametrize('kind', [
    'symlink', 'missing', 'mode', pytest.param('capability', marks=pytest.mark.linux_only), 'size',
])
def test_bad_private_helper_is_rejected(approved_file,monkeypatch,kind):
    p,digest=approved_file
    if kind=='symlink':
        target=p.with_name('actual');p.rename(target);p.symlink_to(target)
    elif kind=='missing':p.unlink()
    elif kind=='mode':p.chmod(0o6755)
    elif kind=='capability':monkeypatch.setattr(launch.os,'listxattr',lambda fd:['security.capability'])
    else:p.write_bytes(b'excess')
    with pytest.raises((OSError,ValueError)):
        launch._exact_file(p,digest,7,0o755)


@pytest.mark.linux_only
def test_missing_private_file_does_not_even_search_for_fallback(monkeypatch):
    monkeypatch.setattr(launch,'_trusted_directory',lambda p:None)
    def missing(*a):raise FileNotFoundError('private helper')
    monkeypatch.setattr(launch,'_exact_file',missing)
    def forbidden(*a,**kw):raise AssertionError('fallback search or executable invocation')
    monkeypatch.setattr(launch.shutil,'which',forbidden)
    monkeypatch.setattr(launch.subprocess,'run',forbidden)
    with pytest.raises(FileNotFoundError):launch.observe_parent_launch()


@pytest.mark.linux_only
def test_system_and_bundle_resolution_refused(monkeypatch):
    monkeypatch.setattr(launch,'_trusted_directory',lambda p:None)
    monkeypatch.setattr(launch,'_exact_file',lambda p,h,*args:h)
    for path in ['/usr/bin/bwrap','/proc/self/fd/3','/home/user/bwrap']:
        monkeypatch.setattr(launch.shutil,'which',lambda *a,**kw:path)
        with pytest.raises(ValueError,match='fallback prohibited'):launch.observe_parent_launch()


@pytest.mark.linux_only
def test_policy_mismatch_precedes_version_execution(monkeypatch):
    monkeypatch.setattr(launch,'_trusted_directory',lambda p:None)
    def file(p,h,*args):
        if p==launch.APPROVED_POLICY:raise ValueError('policy identity changed')
        return h
    monkeypatch.setattr(launch,'_exact_file',file)
    monkeypatch.setattr(launch.subprocess,'run',lambda *a,**kw:pytest.fail('executed before policy check'))
    with pytest.raises(ValueError,match='policy identity'):launch.observe_parent_launch()


def test_unsafe_parent_mode_or_owner(tmp_path,monkeypatch):
    # Exercise actual metadata enforcement, including symlink rejection.
    p=tmp_path/'search';p.mkdir(mode=0o777)
    with pytest.raises(ValueError,match='search path'):launch._trusted_directory(p)


def test_sandbox_builder_restores_worker_path_and_binds_only_exact_dependency(tmp_path,monkeypatch):
    work=tmp_path/'source';work.mkdir()
    scratch=CodexInvocationScratch.create(scratch_base=tmp_path/'scratch',invocation_id='one',worktree_path=work)
    native=tmp_path/'codex';native.write_bytes(b'fixture native')
    profile=build_permission_profile(lifecycle_role='review',worktree_path=work,scratch=scratch,trusted_runtime_paths=(native,))
    monkeypatch.setattr('providers.codex_host_qualification.observe_parent_launch',lambda:{})
    command=_sandbox_command(Path('/trusted/codex'),profile,('/usr/bin/python3','-I','-S','-c','pass'))
    assert profile.shell_environment['PATH']==MODEL_SHELL_PATH=='/usr/bin:/bin'
    assert command[-7:]==('/usr/bin/env','PATH=/usr/bin:/bin','/usr/bin/python3','-I','-S','-c','pass')
    assert tomllib.loads(command[-10])['shell_environment_policy']['set']['PATH']==launch.CODEX_PARENT_PATH
    assert profile.filesystem[launch.APPROVED_BWRAP]=='read'
    assert '/opt' not in profile.filesystem and '/home' not in profile.filesystem
    assert not any(x in command for x in ('--yolo','--dangerously-bypass-approvals-and-sandbox','danger-full-access'))


def test_development_bypass_environment_is_not_inherited(tmp_path,monkeypatch):
    monkeypatch.setenv('CODEX_FLAGS','--yolo')
    engine=CodexEngineConfig(binary_path=Path('/pinned/codex'),version_constraint=None,auth_kind='local_account',parent_home_path=tmp_path)
    env=build_codex_parent_environment(engine,{'CODEX_FLAGS':'--dangerously-bypass-approvals-and-sandbox','SANDBOX_MODE':'danger-full-access','PATH':'/usr/bin:/bin'})
    assert env=={'HOME':str(tmp_path),'PATH':launch.CODEX_PARENT_PATH}


def test_offline_qualification_never_authorizes_model_dispatch():
    evidence=replace(_evidence(),operation_scope='offline_contained_checks')
    facts=_facts(evidence)
    kw=dict(lifecycle_role='review',billing_mode='subscription',permission_profile='orchid_read_only_v1',now=_inside_window(evidence))
    assert evaluate_qualification(evidence,facts,**kw)==(False,'codex_qualification_offline_only')
    assert evaluate_qualification(evidence,facts,**kw,operation_scope='offline_contained_checks')==(True,None)
    with pytest.raises(TypeError):
        CodexEngineConfig(binary_path=Path('/pinned/codex'),candidate=launch.REVIEWED_CANDIDATE)


@pytest.mark.parametrize('field',['bwrap_policy_sha256','launch_policy_sha256','launch_implementation_sha256'])
def test_changed_binding_cannot_be_current_permission(field):
    launch_fields={'parent_path':launch.CODEX_PARENT_PATH,'bwrap_path':launch.APPROVED_BWRAP,'bwrap_version':launch.APPROVED_BWRAP_VERSION,'bwrap_sha256':launch.APPROVED_BWRAP_SHA256,'bwrap_policy_path':launch.APPROVED_POLICY,'bwrap_policy_sha256':launch.APPROVED_POLICY_SHA256,'launch_policy_sha256':'a'*64,'launch_implementation_sha256':'b'*64,'codex_binary_path':'/fake/codex','codex_launcher_path':'/fake/launcher'}
    evidence=replace(_evidence(),launch_binding=launch_fields)
    facts=replace(_facts(evidence),launch_binding={**launch_fields,field:'0'*64})
    assert evaluate_qualification(evidence,facts,lifecycle_role='review',billing_mode='subscription',permission_profile='orchid_read_only_v1',now=_inside_window(evidence))==(False,'codex_qualification_launch_mismatch')


def test_installed_candidate_without_current_evidence_cannot_launch(tmp_path,monkeypatch):
    from execution.candidate_contained import QualifiedFixtureRunner
    def forbidden(*args,**kwargs):raise AssertionError('workload launched without qualification')
    monkeypatch.setattr('execution.candidate_contained.subprocess.run',forbidden)
    inputs=SimpleNamespace(authority=tmp_path/'authority')
    view=SimpleNamespace(operation_id='fixed',candidate_sha='a'*40,sha256='b'*64)
    check=SimpleNamespace(check_id='unit',sha256='c'*64)
    runner=QualifiedFixtureRunner(inputs,qualification_path=tmp_path/'missing-qualification.json',binary=Path('/pinned/codex'),launcher=Path('/pinned/launcher'))
    result=runner.run(view,check)
    assert result.status=='not_run' and result.reason=='applicable_qualification_unavailable'


def test_v3_record_retains_original_probe_interpretation():
    from providers.codex_qualification import CodexContainmentQualification, CODEX_PROBE_SUITE_VERSION
    p=Path(__file__).resolve().parents[2]/'docs/phase2a3d_codex_containment_qualification.json'
    record=CodexContainmentQualification.load(p)
    assert record.probes_consistent()
    facts=replace(_facts(record),probe_suite_version=CODEX_PROBE_SUITE_VERSION)
    assert evaluate_qualification(record,facts,lifecycle_role='review',billing_mode='subscription',permission_profile='orchid_read_only_v1',now=_inside_window(record))==(False,'codex_qualification_probe_suite_mismatch')


@pytest.mark.linux_only
def test_failed_positive_startup_stops_matrix(tmp_path,monkeypatch):
    from providers import codex_host_qualification as host
    native=tmp_path/'native';native.write_bytes(b'fixture')
    monkeypatch.setattr(host,'reviewed_offline_identity',lambda candidate:(native,sha256(native.read_bytes()).hexdigest()))
    monkeypatch.setattr(host,'observe_parent_launch',lambda **kw:{'parent_path':launch.CODEX_PARENT_PATH})
    monkeypatch.setattr(host.subprocess,'check_output',lambda *a,**kw:'codex-cli fixture\n')
    calls=[]
    def failure(*args,**kwargs):
        calls.append(kwargs['name'])
        kwargs['observations'][kwargs['name']]={'started':False,'cleanup':True}
        return -1
    monkeypatch.setattr(host,'_python',failure)
    root=tmp_path/'qualification'
    with pytest.raises(ValueError,match='positive startup failed'):
        host.run_codex_host_qualification(codex_binary=native,codex_launcher=native,
            qualification_root=root,adapter_alias='fixture',codex_version='codex-cli fixture',candidate=launch.REVIEWED_OFFLINE_CANDIDATE)
    assert calls==['review_workspace_read_allowed']
    assert not (root/'authority/qualification.json').exists()
    assert json.loads((root/'authority/qualification-failure.json').read_text())['matrix_run'] is False
