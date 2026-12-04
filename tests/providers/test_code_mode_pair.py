"""Pair-selection negative controls; never mutate reviewed native artifacts."""
from pathlib import Path
from types import SimpleNamespace
import os
import pytest
from providers import codex_launch as launch


@pytest.mark.linux_only
@pytest.mark.parametrize('fault', ['missing','hash','wrong-file','mode','owner','capability'])
def test_pair_refuses_host_fault_before_qualification(monkeypatch, fault):
    host = launch.REVIEWED_CODE_MODE_HOST
    if fault == 'missing':monkeypatch.setattr(launch,'REVIEWED_CODE_MODE_HOST',host.with_name('missing-host-negative-control'))
    elif fault == 'hash':monkeypatch.setattr(launch,'REVIEWED_CODE_MODE_HOST_SHA256','0'*64)
    elif fault == 'wrong-file':monkeypatch.setattr(launch,'REVIEWED_CODE_MODE_HOST',launch.REVIEWED_CODEX)
    elif fault in ('mode','owner'):
        original = os.fstat
        def changed(fd):
            info = original(fd)
            if os.readlink('/proc/self/fd/'+str(fd)) != str(host):return info
            values={n:getattr(info,n) for n in dir(info) if n.startswith('st_')}
            values['st_mode' if fault=='mode' else 'st_uid'] = 0o100600 if fault=='mode' else 12345
            return SimpleNamespace(**values)
        monkeypatch.setattr(launch.os,'fstat',changed)
    else:
        original=os.listxattr
        monkeypatch.setattr(launch.os,'listxattr',lambda fd:['security.capability'] if os.readlink('/proc/self/fd/'+str(fd))==str(host) else original(fd))
    with pytest.raises((OSError,ValueError)):launch.reviewed_offline_identity()


def test_pair_policy_binds_host_and_manifests(monkeypatch):
    before=launch.launch_policy_sha256()
    for field in ('REVIEWED_CODE_MODE_HOST_SHA256','REVIEWED_HOST_BUILD_SHA256','REVIEWED_BUILD_SHA256'):
        with monkeypatch.context() as scoped:
            scoped.setattr(launch,field,'0'*64)
            assert launch.launch_policy_sha256()!=before


@pytest.mark.linux_only
def test_cli_only_history_is_not_pair_qualification(monkeypatch):
    import platform
    from providers.codex_qualification import CodexContainmentQualification
    historical=Path(__file__).resolve().parents[2]/'docs/phase2d3_2_installed_helper_qualification.json'
    evidence = CodexContainmentQualification.load(historical)
    assert evidence.probes_consistent()
    if platform.release() != evidence.kernel:
        with pytest.raises(ValueError, match='kernel_mismatch'):
            launch.qualified_offline_native(historical)
    # Even on its original kernel, CLI-only evidence cannot qualify the pair.
    monkeypatch.setattr(platform, 'release', lambda: evidence.kernel)
    with pytest.raises(ValueError,match='probe_suite_mismatch'):
        launch.qualified_offline_native(historical)

@pytest.mark.parametrize('behavior',['exit','wrong-version','oversized','not-executable'])
def test_host_startup_and_protocol_failures_are_not_qualified(tmp_path,monkeypatch,behavior):
    import json,struct
    from providers import codex_code_mode_probe as probe
    host=tmp_path/'fake-host'
    payload=(struct.pack('<I',1024*1024+1) if behavior=='oversized' else
        (lambda b:struct.pack('<I',len(b))+b)(json.dumps({'type':'connection/ready','selectedVersion':99,'capabilities':[]}).encode()))
    host.write_text('#!/usr/bin/python3\nimport sys\n'+('raise SystemExit(7)\n' if behavior=='exit' else f'sys.stdout.buffer.write({payload!r});sys.stdout.buffer.flush()\n'))
    host.chmod(0o600 if behavior=='not-executable' else 0o700)
    monkeypatch.setattr(probe,'REVIEWED_CODE_MODE_HOST',host)
    monkeypatch.setattr(probe,'reviewed_offline_identity',lambda:None)
    with pytest.raises((OSError,ValueError,AssertionError)):
        probe.probe_host(root=tmp_path,binary=Path('/must-not-run'),profile=SimpleNamespace(worktree_path=tmp_path),
            environment={'PATH':'/usr/bin:/bin'},runner=None,source='raise AssertionError')
