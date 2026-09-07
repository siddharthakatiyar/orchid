from __future__ import annotations

import errno
import json
import stat
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from providers import codex_launch as launch
from providers.codex_cli import CodexEngineConfig, build_codex_parent_environment
from providers.codex_host_qualification import _python, _denied
from providers.codex_qualification import CodexContainmentQualification
from providers.codex_smoke import inventory_codex_runtime, scan_smoke_artifacts
from tests.providers.test_codex_containment_qualification import _evidence, _evaluate, _facts, RECORD_PATH


@pytest.fixture
def fake_bwrap(monkeypatch):
    data = b'fake-system-bubblewrap'
    monkeypatch.setattr(launch, 'APPROVED_BWRAP_SHA256', sha256(data).hexdigest())
    monkeypatch.setattr(Path, 'resolve', lambda self, **kw: Path('/usr/bin') if str(self) == '/bin' else self)
    monkeypatch.setattr(Path, 'is_symlink', lambda self: False)
    def metadata(path, **kwargs):
        return SimpleNamespace(st_uid=0, st_mode=(stat.S_IFREG | 0o755) if str(path) == '/usr/bin/bwrap' else (stat.S_IFDIR | 0o755))
    monkeypatch.setattr(Path, 'stat', metadata)
    monkeypatch.setattr(Path, 'read_bytes', lambda self: data)
    monkeypatch.setattr(launch.os, 'access', lambda *args: True)
    def no_capabilities(*args):
        raise OSError(errno.ENODATA, 'no capabilities')
    monkeypatch.setattr(launch.os, 'getxattr', no_capabilities)
    def which(name, *, path):
        assert name == 'bwrap' and path == '/usr/bin:/bin'
        return '/usr/bin/bwrap'
    monkeypatch.setattr(launch.shutil, 'which', which)
    def version(argv, **kwargs):
        assert argv == ['/usr/bin/bwrap', '--version']
        assert kwargs['env'] == {'PATH':'/usr/bin:/bin'}
        return SimpleNamespace(stdout='bubblewrap 0.11.1\n')
    monkeypatch.setattr(launch.subprocess, 'run', version)
    return metadata


def test_reviewed_parent_path_overrides_hostile_or_missing_environment(monkeypatch):
    engine = CodexEngineConfig(binary_path=Path('/pinned/codex'), version_constraint=None,
                               auth_kind='local_account',parent_home_path=Path('/account-home'))
    monkeypatch.delenv('PATH', raising=False)
    assert build_codex_parent_environment(engine,{}) == {'HOME':'/account-home','PATH':'/usr/bin:/bin'}
    monkeypatch.setenv('PATH','.:/worker/bin:/home/user/bin')
    child = {'PATH':'.:/worker/bin','HOME':'/worker','CODEX_HOME':'/worker',
             'OPENAI_API_KEY':'fake','SSH_AUTH_SOCK':'fake','ORCHID_SELECTED_SNAPSHOT_ID':'snapshot'}
    assert build_codex_parent_environment(engine,child) == {'HOME':'/account-home','PATH':'/usr/bin:/bin'}


def test_approved_resolution_ignores_ambient_path(fake_bwrap,monkeypatch):
    monkeypatch.setenv('PATH','/worker/bin:.')
    assert launch.observe_parent_launch()['bwrap_path'] == '/usr/bin/bwrap'


@pytest.mark.parametrize('path',['',':/usr/bin','/tmp:/usr/bin','/usr/bin:/bin:','/bin:/usr/bin'])
def test_unreviewed_parent_paths_rejected(path):
    with pytest.raises(ValueError): launch.observe_parent_launch(path)


@pytest.mark.parametrize('selected',[None,'/tmp/bwrap','/home/user/bin/bwrap'])
def test_missing_or_shadowed_helper_cannot_fall_back(fake_bwrap,monkeypatch,selected):
    monkeypatch.setattr(launch.shutil,'which',lambda *args,**kwargs:selected)
    with pytest.raises(ValueError): launch.observe_parent_launch()


def test_changed_binary_hash_rejected(fake_bwrap,monkeypatch):
    monkeypatch.setattr(Path,'read_bytes',lambda self:b'changed')
    with pytest.raises(ValueError,match='identity changed'): launch.observe_parent_launch()


def test_writable_search_directory_rejected(fake_bwrap,monkeypatch):
    monkeypatch.setattr(Path,'stat',lambda p,**kw: SimpleNamespace(st_uid=1000,st_mode=stat.S_IFDIR|0o777) if str(p)=='/usr/bin' else fake_bwrap(p))
    with pytest.raises(ValueError,match='search path'): launch.observe_parent_launch()


def test_file_capabilities_rejected(fake_bwrap,monkeypatch):
    monkeypatch.setattr(launch.os,'getxattr',lambda *args:b'capabilities')
    with pytest.raises(ValueError,match='capabilities'): launch.observe_parent_launch()


@pytest.mark.parametrize(('field','value'),[
    ('parent_path','/tmp'),('bwrap_path','/tmp/bwrap'),('bwrap_sha256','b'*64),
    ('bwrap_version','changed'),('codex_binary_path','/other/codex'),('codex_launcher_path','/other/launcher')])
def test_changed_launch_identity_invalidates_qualification(field,value):
    evidence = _evidence()
    facts = replace(_facts(evidence),launch_binding={**evidence.launch_binding,field:value})
    assert _evaluate(evidence,facts) == (False,'codex_qualification_launch_mismatch')


def test_historical_evidence_readable_but_cannot_authorize_current_route():
    historical = CodexContainmentQualification.load(RECORD_PATH)
    assert historical.launch_binding is None and historical.probes_consistent()
    assert _evaluate(historical,_facts(_evidence()))[0] is False
    spoofed = replace(historical,probe_suite_version=_facts(_evidence()).probe_suite_version)
    assert _evaluate(spoofed,_facts(_evidence())) == (False,'codex_qualification_launch_binding_missing')


def test_native_initialization_failure_blocks_read_authorization():
    evidence = _evidence()
    evidence = replace(evidence,probe_results={**evidence.probe_results,'review_native_initialization':False},
                       local_account_read_only_qualified=False)
    assert _evaluate(evidence,lifecycle_role='review',permission_profile='orchid_read_only_v1') == (False,'codex_read_only_unqualified')


@pytest.mark.parametrize(('code','stdout','expected'),[(1,'',-1),(77,'',-1),(0,'',-1),
    (77,'probe_started\nprobe_denied\n',77),(0,'probe_started\nprobe_passed\n',0)])
def test_host_probe_requires_reached_operation(tmp_path,monkeypatch,code,stdout,expected):
    out=tmp_path/'stdout';out.write_text(stdout)
    class Runner:
        def start(self,argv,**kwargs):
            assert argv[1]=='sandbox' and kwargs['inherit_ambient_environment'] is False
            return SimpleNamespace(pid=123,pgid=123)
        def wait(self,handle):return SimpleNamespace(exit_code=code,stdout_path=out)
    monkeypatch.setattr('providers.codex_smoke.live_process_group_members',lambda pgid:())
    profile=SimpleNamespace(worktree_path=tmp_path,config_overrides=(),name='orchid_read_only_v1')
    result=_python(Path('/fake/codex'),profile,'pass',environment={'PATH':'/usr/bin:/bin'},runner=Runner(),name='probe',observations={})
    assert result==expected
    assert _denied(result) is (expected==77)


def _runtime(tmp_path):
    binary=tmp_path/'codex';binary.write_bytes(b'fake-codex')
    root=tmp_path/'runtime';root.mkdir(mode=0o700)
    (root/'tmp').mkdir(mode=0o700)
    (root/'tmp/arg0').mkdir(mode=0o700)
    links=root/'tmp/arg0/codex-arg0ABC123';links.mkdir(mode=0o700)
    return binary,root,links,sha256(binary.read_bytes()).hexdigest()


def test_expected_runtime_reference_inventory_does_not_scan_target(tmp_path):
    binary,root,links,digest=_runtime(tmp_path)
    for name in ('apply_patch','applypatch','codex-execve-wrapper','codex-linux-sandbox'):
        (links/name).symlink_to(binary)
    inventory=inventory_codex_runtime(root,binary,digest)
    assert inventory['findings']==[] and len(inventory['validated_references'])==4
    assert all(v['target_recursively_scanned'] is False for v in inventory['validated_references'])
    scan=scan_smoke_artifacts(tmp_path,runtime_binary=binary,runtime_sha256=digest)
    assert scan['findings']==[] and len(scan['runtime_inventory']['validated_references'])==4


@pytest.mark.parametrize('kind',['wrong_target','wrong_location','unknown_name','dangling','authoritative','changed_binary'])
def test_unexpected_links_and_changed_target_fail(tmp_path,kind):
    binary,root,links,digest=_runtime(tmp_path)
    path=links/'apply_patch';target=binary
    if kind=='wrong_target': target=tmp_path/'different';target.write_text('different')
    if kind=='wrong_location':path=root/'apply_patch'
    if kind=='unknown_name':path=links/'unknown'
    if kind=='dangling':target=tmp_path/'absent'
    if kind=='authoritative':
        authority=tmp_path/'authority';authority.mkdir(mode=0o700);path=authority/'output-schema.json'
    path.symlink_to(target)
    if kind=='changed_binary':binary.write_text('changed')
    scan=scan_smoke_artifacts(tmp_path,runtime_binary=binary,runtime_sha256=digest)
    assert scan['findings']
