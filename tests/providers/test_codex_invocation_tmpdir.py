"""Deterministic preparation/render/projection checks; not native evidence."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import pytest
from providers.codex_permissions import (
    CodexInvocationScratch, CodexPermissionError, build_permission_profile,
    validate_temp_profile, temp_mapping_record,
)
from providers.codex_proposal import build_candidate_profile
from tools.probe_native_filesystem import context
from providers.codex_host_qualification import _sandbox_command


@pytest.fixture
def prepared(tmp_path):
    source = tmp_path/'source'; source.mkdir()
    (source/'owned').write_text('generated')
    runtime = tmp_path/'native'; runtime.write_text('fake')
    parent = tmp_path/'parent'; parent.mkdir(mode=0o700)
    authority = tmp_path/'authority'; authority.mkdir(mode=0o700)
    scratch = CodexInvocationScratch.create(scratch_base=tmp_path/'scratch',invocation_id='one',
        worktree_path=source,parent_tmp=parent,protected_roots=(authority,runtime))
    return source,runtime,scratch


def profile(prepared, role='review'):
    source,runtime,scratch=prepared
    return build_permission_profile(lifecycle_role=role,worktree_path=source,scratch=scratch,
        trusted_runtime_paths=(runtime,),authorized_write_paths=(source/'owned',) if role=='implement' else ())


@pytest.mark.parametrize('role',['review','implement','candidate'])
def test_concrete_mapping_and_source_policy(prepared,role,monkeypatch):
    monkeypatch.setenv('TMPDIR','/ambient-unapproved')
    if role=='candidate':
        source,runtime,scratch=prepared
        p=build_candidate_profile(source=SimpleNamespace(directory=str(source)),scratch=scratch,runtime_paths=(runtime,))
    else:p=profile(prepared,role)
    validate_temp_profile(p)
    assert p.shell_environment['TMPDIR']==str(p.scratch.tmp)
    assert p.filesystem[str(p.scratch.tmp)]=='write'
    assert p.filesystem[str(p.scratch.parent_tmp)]=='deny'
    assert p.filesystem[':root']==p.filesystem[':slash_tmp']=='deny'
    assert ':tmpdir' not in p.filesystem and p.extends is None
    assert 'TMP' not in p.shell_environment and 'TEMP' not in p.shell_environment
    rules=p.filesystem[':workspace_roots']
    assert rules['.']==('write' if role=='candidate' else 'read')
    if role=='implement': assert rules['owned']=='write'
    monkeypatch.setattr('providers.codex_host_qualification.observe_parent_launch',lambda:None)
    argv=_sandbox_command(prepared[1],p,('/usr/bin/true',))
    assert str(p.scratch.tmp) in ' '.join(argv)
    assert '/usr/bin/env' in argv and 'PATH=/usr/bin:/bin' in argv
    if role=='candidate':
        entries=context(p)['permissions']['file_system']['entries']
        assert {'path':{'type':'path','path':p.scratch.tmp.as_uri()},'access':'write'} in entries
    assert temp_mapping_record(p)['worker_tmp']==str(p.scratch.tmp)


@pytest.mark.parametrize('change',['missing','outside','link','substitute','mode','parent'])
def test_directory_identity_rejects(prepared,change):
    p=profile(prepared);s=p.scratch
    if change=='missing':s.tmp.rmdir()
    elif change=='outside':p=replace(p,scratch=replace(s,tmp=s.parent_tmp))
    elif change=='link':s.tmp.rmdir();s.tmp.symlink_to(s.parent_tmp,target_is_directory=True)
    elif change=='substitute':s.tmp.rename(s.root/'old');s.tmp.mkdir(mode=0o700)
    elif change=='mode':s.tmp.chmod(0o755)
    else:s.parent_tmp.rename(s.parent_tmp.with_name('old-parent'));s.parent_tmp.mkdir(mode=0o700)
    with pytest.raises(CodexPermissionError):validate_temp_profile(p)


@pytest.mark.parametrize('change',['environment','alias','inheritance','policy','canonical','overrides','removed_mapping','binding'])
def test_public_projections_reject_tampering(prepared,change,monkeypatch):
    source,runtime,s=prepared
    p=build_candidate_profile(source=SimpleNamespace(directory=str(source)),scratch=s,runtime_paths=(runtime,))
    if change=='environment':p=replace(p,shell_environment={**p.shell_environment,'TMPDIR':'/ambient'})
    elif change=='alias':p=replace(p,filesystem={**p.filesystem,':tmpdir':'deny'})
    elif change=='inheritance':p=replace(p,extends=':workspace')
    elif change=='policy':p=replace(p,policy_sha256='0'*64)
    elif change=='canonical':p=replace(p,canonical_config=p.canonical_config+'x')
    elif change=='overrides':p=replace(p,config_overrides=(*p.config_overrides,'permissions.other.extends=":workspace"'))
    elif change=='removed_mapping':p=replace(p,scratch=replace(s,parent_tmp=None))
    else:p=replace(p,temp_binding_sha256=None)
    monkeypatch.setattr('providers.codex_host_qualification.observe_parent_launch',lambda:None)
    for project in (context,lambda p:_sandbox_command(runtime,p,('/usr/bin/true',))):
        with pytest.raises(CodexPermissionError):project(p)


def test_overlap_and_noncanonical_preparation_reject(prepared,tmp_path):
    source,runtime,s=prepared
    for parent in (tmp_path/'scratch',source/'..'/'parent'):
        with pytest.raises(CodexPermissionError):
            CodexInvocationScratch.create(scratch_base=tmp_path/'scratch',invocation_id='bad-'+str(len(list((tmp_path/'scratch').iterdir()))),worktree_path=source,parent_tmp=parent)


def test_unbound_profiles_keep_alias(prepared):
    source,runtime,s=prepared
    legacy=replace(s,parent_tmp=None,directory_identities=())
    p=build_permission_profile(lifecycle_role='review',worktree_path=source,scratch=legacy,trusted_runtime_paths=(runtime,))
    assert p.filesystem[':tmpdir']=='deny'


@pytest.mark.parametrize('key',['direct_read_write','nested_directory','rename_remove','explicit_tempfile','fresh_default_tempfile','mode','denials'])
def test_required_temp_failure_cannot_pass(prepared,key):
    from tools.probe_invocation_tmpdir import require_temp_checks
    s=prepared[2]
    checks={'assigned':str(s.tmp),'fresh_default_tempfile':str(s.tmp),
        'direct_read_write':True,'nested_directory':True,'rename_remove':True,'explicit_tempfile':True,
        'mode':'0o700','changed_tmpdir_errno':13,'denials':[{'errno':13}]*7}
    require_temp_checks({'temp_checks':checks},s)
    checks[key]=[] if key=='denials' else False
    with pytest.raises(AssertionError):require_temp_checks({'temp_checks':checks},s)


def test_protected_home_projects_only_exact_native_file(tmp_path):
    source=tmp_path/'source';source.mkdir()
    home=tmp_path/'home';home.mkdir()
    account=home/'.codex';account.mkdir()
    native=home/'native';native.write_text('generated executable')
    parent=tmp_path/'parent';parent.mkdir(mode=0o700)
    authority=home/'authority';authority.mkdir()
    scratch=CodexInvocationScratch.create(scratch_base=tmp_path/'scratch',invocation_id='one',
        worktree_path=source,parent_tmp=parent,protected_roots=(home,account,authority))
    p=build_permission_profile(lifecycle_role='review',worktree_path=source,scratch=scratch,
        trusted_runtime_paths=(native,))
    validate_temp_profile(p)
    assert p.filesystem[':root']=='deny'
    assert str(home) not in p.filesystem  # HOME is not mounted or readable.
    assert p.filesystem[str(native)]=='read'
    assert p.filesystem[str(account)]==p.filesystem[str(authority)]=='deny'
    assert home in p.scratch.protected_roots  # Topology restrictions remain bound.
    assert p.shell_environment['HOME']==str(scratch.home)
    for paths,git in (((native,home),()),((native,), (home/'authority',))):
        with pytest.raises(CodexPermissionError):
            build_permission_profile(lifecycle_role='review',worktree_path=source,scratch=scratch,
                trusted_runtime_paths=paths,git_read_paths=git)


def test_redundant_child_masks_keep_the_parent_denial(tmp_path):
    source=tmp_path/'source';source.mkdir()
    home=tmp_path/'home';home.mkdir()
    account=home/'.codex';account.mkdir()
    native=tmp_path/'native';native.write_text('generated')
    parent=tmp_path/'parent';parent.mkdir(mode=0o700)
    scratch=CodexInvocationScratch.create(scratch_base=tmp_path/'scratch',invocation_id='one',
        worktree_path=source,parent_tmp=parent,protected_roots=(home,account))
    p=build_permission_profile(lifecycle_role='review',worktree_path=source,scratch=scratch,
        trusted_runtime_paths=(native,))
    assert p.filesystem[str(home)]=='deny'
    assert str(account) not in p.filesystem
    assert home in p.scratch.protected_roots and account in p.scratch.protected_roots


def test_projection_rejects_directory_and_system_runtime_exceptions(tmp_path):
    source=tmp_path/'source';source.mkdir()
    home=tmp_path/'home';home.mkdir()
    native=home/'runtime-directory';native.mkdir()
    parent=tmp_path/'parent';parent.mkdir(mode=0o700)
    scratch=CodexInvocationScratch.create(scratch_base=tmp_path/'scratch',invocation_id='one',
        worktree_path=source,parent_tmp=parent,protected_roots=(home,))
    with pytest.raises(CodexPermissionError,match='protected_runtime_overlap'):
        build_permission_profile(lifecycle_role='review',worktree_path=source,scratch=scratch,
            trusted_runtime_paths=(native,))
    system_scratch=replace(scratch,protected_roots=(source,Path('/usr')))
    with pytest.raises(CodexPermissionError,match='protected_runtime_overlap'):
        build_permission_profile(lifecycle_role='review',worktree_path=source,scratch=system_scratch,
            trusted_runtime_paths=(Path('/usr/bin/env'),))
