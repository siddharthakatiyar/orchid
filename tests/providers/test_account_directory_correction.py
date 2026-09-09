import importlib.util
import os
from pathlib import Path

import pytest

from providers.codex_account_preflight import inspect_account_mapping

spec = importlib.util.spec_from_file_location('directory_correction',
    Path(__file__).resolve().parents[2] / 'tools/harden_codex_account_directories.py')
correction = importlib.util.module_from_spec(spec)
spec.loader.exec_module(correction)


def fixture(tmp_path, monkeypatch, modes=(0o775, 0o775)):
    targets = [tmp_path / 'account', tmp_path / 'account/tmp']
    for path, mode in zip(targets, modes):
        path.mkdir()
        path.chmod(mode)
    mapping = dict(zip(correction.AUTHORIZED_TARGETS, targets))
    original = correction._directory_fd
    monkeypatch.setattr(correction, '_directory_fd', lambda p: original(mapping[str(p)]))
    expected = {}
    for name, path in mapping.items():
        fd = original(path)
        try: expected[name] = correction._metadata(name, fd)
        finally: os.close(fd)
    return targets, expected


def test_only_two_targets_and_no_recursive_changes(tmp_path, monkeypatch):
    targets, expected = fixture(tmp_path, monkeypatch)
    child = targets[1] / 'unrelated'; child.write_text('generated sentinel'); child.chmod(0o664)
    before = child.stat()
    result = correction.correct_authorized_directories(expected, tmp_path / 'evidence')
    assert result['outcome'] == 'completed'
    assert [r['mode'] for r in result['after']] == [0o755, 0o755]
    assert child.stat() == before
    with pytest.raises(ValueError, match='only_two'):
        correction.correct_authorized_directories({**expected, '/another': {}}, tmp_path / 'another')


def test_correct_modes_are_not_broadened(tmp_path, monkeypatch):
    _, expected = fixture(tmp_path, monkeypatch, (0o700, 0o750))
    result = correction.correct_authorized_directories(expected, tmp_path / 'evidence')
    assert [r['mode'] for r in result['after']] == [0o700, 0o750]
    assert all(r['action'] == 'no_op' for r in result['after'])


@pytest.mark.parametrize('mismatch', ['inode', 'uid', 'link'])
def test_both_checked_before_either_change(tmp_path, monkeypatch, mismatch):
    targets, expected = fixture(tmp_path, monkeypatch)
    if mismatch == 'link':
        targets[1].rename(targets[1].with_name('original'))
        targets[1].symlink_to(targets[1].with_name('original'), target_is_directory=True)
    else:
        expected[correction.AUTHORIZED_TARGETS[1]][mismatch] += 1
    with pytest.raises(ValueError, match='incomplete'):
        correction.correct_authorized_directories(expected, tmp_path / 'evidence')
    assert targets[0].stat().st_mode & 0o777 == 0o775


def test_partial_change_not_reverted_or_reported_complete(tmp_path, monkeypatch):
    targets, expected = fixture(tmp_path, monkeypatch)
    original = os.fchmod
    count = 0
    def fail_second(fd, mode):
        nonlocal count
        count += 1
        if count == 2: raise PermissionError('generated failure')
        original(fd, mode)
    monkeypatch.setattr(os, 'fchmod', fail_second)
    with pytest.raises(ValueError, match='incomplete'):
        correction.correct_authorized_directories(expected, tmp_path / 'evidence')
    assert [p.stat().st_mode & 0o777 for p in targets] == [0o755, 0o775]
    import json
    retained = json.loads((tmp_path / 'evidence/result.json').read_text())
    assert retained['outcome'] == 'partial_or_rejected' and len(retained['after']) == 1


def test_production_preflight_never_repairs(tmp_path, monkeypatch):
    home = tmp_path / 'home'; home.mkdir(mode=0o700)
    account = home / '.codex'; account.mkdir(); account.chmod(0o775)
    def forbidden(*a, **kw): raise AssertionError('preflight must not chmod')
    monkeypatch.setattr(os, 'chmod', forbidden)
    monkeypatch.setattr(os, 'fchmod', forbidden)
    assert 'codex_home_unsafe_or_unavailable' in inspect_account_mapping(home, account)['blockers']
