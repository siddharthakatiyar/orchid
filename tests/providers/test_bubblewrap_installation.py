"""Temporary filesystem + fake parser/securityfs only. Never invoke host install."""
import json
import os
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace

import pytest

from tools import install_bubblewrap_012 as ins


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    old_umask = os.umask(0o077)
    # All installation inputs, parents, output paths and loaded state are redirected.
    top = tmp_path / 'opt/orchid'
    base = tmp_path / 'etc/apparmor.d'
    base.mkdir(parents=True)
    top.parent.mkdir()
    (base / 'local').mkdir()
    (base / 'tunables').mkdir()
    (base / 'abi').mkdir()
    (base / 'abi/5.0').write_bytes(b'fixture abi')
    source = tmp_path / 'source'
    source.write_bytes(b'x' * 97568)
    profile = tmp_path / 'profile'
    profile.write_bytes(b'fixture policy')
    parser = tmp_path / 'parser'
    parser.write_bytes(b'fake; never executed')
    parser.chmod(0o700)
    loaded = tmp_path / 'loaded'
    loaded.write_text('unrelated (enforce)\n')
    prefix = top / 'bubblewrap/0.12.0'
    overrides = dict(TOP=top, PREFIX=prefix, BINARY=prefix / 'bin/bwrap', BASE=base,
                     POLICY=base / 'orchid-bwrap-012', PARSER=parser, LOADED=loaded,
                     SOURCE=source, PROFILE_SOURCE=profile, BINARY_SHA=ins.sha(source.read_bytes()),
                     PROFILE_SHA=ins.sha(profile.read_bytes()), ABI_SHA=ins.sha(b'fixture abi'),
                     PREPROCESSED_SHA=ins.sha(b'fixture expansion'))
    for name, value in overrides.items():
        monkeypatch.setattr(ins, name, value)
    real_metadata = ins.metadata

    def fake_owner(s, path, directory=False):
        # Only fixture ownership is translated; all type and permission checks remain.
        if path == tmp_path or tmp_path in path.parents:
            s = SimpleNamespace(st_mode=s.st_mode, st_uid=0, st_gid=0)
        real_metadata(s, path, directory)

    monkeypatch.setattr(ins, 'metadata', fake_owner)
    # /tmp ancestor is deliberately world-writable; tests check fixture parents instead.
    def trusted(path, directory=True):
        assert path == tmp_path or tmp_path in path.parents
        for p in (path, *path.parents):
            if p == tmp_path.parent:
                break
            ins.metadata(p.lstat(), p, p != path or directory)

    monkeypatch.setattr(ins, 'trusted', trusted)
    monkeypatch.setattr(ins, 'require_root', lambda: None)
    calls = []
    def runner(argv, **kwargs):
        assert argv[0] == str(parser) and argv[-1] == str(ins.POLICY)
        assert kwargs['env'] == ins.ENV and kwargs['cwd'] == '/'
        assert '--skip-cache' in argv and '--replace' not in argv
        assert argv[argv.index('--config-file') + 1] == '/dev/null'
        assert stat.S_IMODE(top.stat().st_mode) == 0o700
        assert stat.S_IMODE(ins.BINARY.stat().st_mode) == 0o600
        assert ins.POLICY.read_bytes() == profile.read_bytes()
        calls.append(argv)
        output = b''
        if '--preprocess' in argv:
            output = b'fixture expansion'
        elif '--names' in argv:
            output = ('\n'.join(ins.NAMES) + '\n').encode()
        elif '--add' in argv:
            loaded.write_text('unrelated (enforce)\n' + '\n'.join(n + ' (enforce)' for n in ins.NAMES) + '\n')
        return subprocess.CompletedProcess(argv, 0, output, b'')
    monkeypatch.setattr(ins.subprocess, 'run', runner)
    yield SimpleNamespace(root=tmp_path, calls=calls, runner=runner, real_metadata=real_metadata)
    os.umask(old_umask)


def sealed():
    if ins.TOP.exists():
        assert stat.S_IMODE(ins.TOP.stat().st_mode) == 0o700
    if ins.BINARY.exists():
        assert stat.S_IMODE(ins.BINARY.stat().st_mode) == 0o600


@pytest.mark.linux_only
@pytest.mark.parametrize('which', ['SOURCE', 'PROFILE_SOURCE'])
def test_wrong_hash(sandbox, which):
    getattr(ins, which).write_bytes(b'wrong')
    with pytest.raises(ins.Refusal, match='hash mismatch'):
        ins.install()
    assert not ins.TOP.exists() and not sandbox.calls


@pytest.mark.linux_only
@pytest.mark.parametrize('which', ['SOURCE', 'PROFILE_SOURCE', 'TOP', 'POLICY'])
def test_symlink_refused(sandbox, which):
    p = getattr(ins, which)
    if p.exists():
        p.unlink()
    p.symlink_to(sandbox.root / 'missing')
    with pytest.raises((OSError, ins.Refusal)):
        ins.install()
    assert not sandbox.calls


@pytest.mark.linux_only
@pytest.mark.parametrize('which', ['TOP', 'POLICY'])
def test_existing_destination(sandbox, which):
    getattr(ins, which).mkdir()
    with pytest.raises(ins.Refusal, match='already exists'):
        ins.install()
    assert not sandbox.calls


@pytest.mark.linux_only
def test_unsafe_parent_mode(sandbox):
    ins.TOP.parent.chmod(0o777)
    with pytest.raises(ins.Refusal, match='unsafe ownership/mode'):
        ins.install()
    assert not ins.TOP.exists()


@pytest.mark.parametrize('uid,gid,mode', [(1000, 0, 0o755), (0, 1000, 0o755), (0, 0, 0o775)])
def test_parent_ownership_enforcement(sandbox, uid, gid, mode):
    with pytest.raises(ins.Refusal, match='unsafe ownership/mode'):
        sandbox.real_metadata(SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=stat.S_IFDIR | mode), Path('/fixture'), True)


@pytest.mark.linux_only
def test_copied_bytes_checked_before_parser(sandbox, monkeypatch):
    original = ins.read_file
    def corrupt(path, *args, **kw):
        if path == ins.BINARY:
            path.write_bytes(b'corrupted copy')
        return original(path, *args, **kw)
    monkeypatch.setattr(ins, 'read_file', corrupt)
    with pytest.raises(ins.Refusal, match='hash mismatch'):
        ins.install()
    sealed()
    assert not sandbox.calls


@pytest.mark.linux_only
@pytest.mark.parametrize('name', ins.NAMES)
def test_loaded_collision(sandbox, name):
    ins.LOADED.write_text(name + ' (enforce)\n')
    with pytest.raises(ins.Refusal, match='already loaded'):
        ins.install()
    assert not ins.TOP.exists()


@pytest.mark.linux_only
@pytest.mark.parametrize('failure', ['validation', 'load', 'incomplete', 'wrong_mode', 'includes'])
def test_policy_failure_leaves_private(sandbox, monkeypatch, failure, capsys):
    def runner(argv, **kw):
        result = sandbox.runner(argv, **kw)
        if failure == 'validation' and '--skip-kernel-load' in argv and '--names' not in argv and '--preprocess' not in argv:
            return subprocess.CompletedProcess(argv, 1, b'', b'feature failure')
        if '--add' in argv:
            if failure == 'load':
                return subprocess.CompletedProcess(argv, 1, b'', b'partial load failure')
            if failure == 'incomplete':
                ins.LOADED.write_text(ins.NAMES[0] + ' (enforce)\n')
            if failure == 'wrong_mode':
                ins.LOADED.write_text('\n'.join(n + ' (complain)' for n in ins.NAMES))
        if failure == 'includes' and '--preprocess' in argv:
            result.stdout = b'unreviewed override'
        return result
    monkeypatch.setattr(ins.subprocess, 'run', runner)
    with pytest.raises(ins.Refusal):
        ins.install()
    sealed()
    report = json.loads(capsys.readouterr().err)
    assert report['created']
    assert bool(report['definitions_may_have_loaded']) == (failure in {'load', 'incomplete', 'wrong_mode'})


@pytest.mark.linux_only
def test_optional_override_refused(sandbox):
    (ins.BASE / 'local/orchid-bwrap-012').write_text('unreviewed')
    with pytest.raises(ins.Refusal, match='already exists'):
        ins.install()
    assert not ins.TOP.exists()


@pytest.mark.linux_only
def test_success_then_second_run_refusal_and_no_unrelated_mutations(sandbox):
    sentinel = sandbox.root / 'active-pin-PATH-system-helper'
    sentinel.write_bytes(b'unchanged')
    before_env = dict(os.environ)
    ins.install()
    assert ins.BINARY.read_bytes() == ins.SOURCE.read_bytes()
    assert ins.POLICY.read_bytes() == ins.PROFILE_SOURCE.read_bytes()
    assert stat.S_IMODE(ins.TOP.stat().st_mode) == 0o755
    assert stat.S_IMODE(ins.BINARY.stat().st_mode) == 0o755
    assert stat.S_IMODE(ins.POLICY.stat().st_mode) == 0o644
    receipt = json.loads((ins.PREFIX / 'installation-receipt.json').read_text())
    assert 'qualified' not in receipt
    assert sentinel.read_bytes() == b'unchanged' and dict(os.environ) == before_env
    assert len(sandbox.calls) == 4
    with pytest.raises(ins.Refusal, match='already exists'):
        ins.install()
    assert stat.S_IMODE(ins.TOP.stat().st_mode) == 0o755  # not owned by second invocation
    assert len(sandbox.calls) == 4


@pytest.mark.linux_only
def test_setid_and_capabilities_refused(sandbox, monkeypatch):
    ins.SOURCE.chmod(0o4700)
    with pytest.raises(ins.Refusal, match='setid'):
        ins.install()
    ins.SOURCE.chmod(0o600)
    monkeypatch.setattr(ins.os, 'listxattr', lambda fd: ['security.capability'])
    with pytest.raises(ins.Refusal, match='capabilities'):
        ins.install()
    assert not ins.TOP.exists()


@pytest.mark.linux_only
def test_unreadable_loaded_state_refused(sandbox):
    ins.LOADED.unlink()
    with pytest.raises(OSError):
        ins.install()
    assert not ins.TOP.exists()


@pytest.mark.linux_only
def test_copied_identity_swap_refused(sandbox, monkeypatch):
    def runner(argv, **kw):
        result = sandbox.runner(argv, **kw)
        if '--add' in argv:
            ins.BINARY.rename(ins.BINARY.with_name('original'))
            ins.BINARY.write_bytes(ins.SOURCE.read_bytes())
        return result
    monkeypatch.setattr(ins.subprocess, 'run', runner)
    with pytest.raises(ins.Refusal, match='altered copied identity'):
        ins.install()
    sealed()


def test_fifo_source_refused_without_blocking(sandbox):
    ins.SOURCE.unlink()
    os.mkfifo(ins.SOURCE)
    with pytest.raises(ins.Refusal, match='regular file'):
        ins.install()
    assert not ins.TOP.exists()


def test_symlink_source_ancestor_refused(sandbox):
    target = sandbox.root / 'real'
    target.mkdir()
    ins.SOURCE.rename(target / 'source')
    (sandbox.root / 'link').symlink_to(target, target_is_directory=True)
    original = ins.SOURCE
    ins.SOURCE = sandbox.root / 'link/source'
    try:
        with pytest.raises(OSError):
            ins.install()
    finally:
        ins.SOURCE = original
    assert not ins.TOP.exists()


@pytest.mark.linux_only
def test_late_collision_stops_before_add(sandbox, monkeypatch):
    def runner(argv, **kw):
        result = sandbox.runner(argv, **kw)
        if '--names' in argv:
            ins.LOADED.write_text(ins.NAMES[1] + ' (enforce)\n')
        return result
    monkeypatch.setattr(ins.subprocess, 'run', runner)
    with pytest.raises(ins.Refusal, match='already loaded'):
        ins.install()
    assert not any('--add' in a for a in sandbox.calls)
    sealed()


def test_nonroot_requirement_without_host_install(monkeypatch):
    monkeypatch.setattr(ins.os, 'getuid', lambda: 1000)
    with pytest.raises(ins.Refusal, match='root administrator'):
        ins.require_root()
