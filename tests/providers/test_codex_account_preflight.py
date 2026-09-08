from pathlib import Path

import pytest

from providers.codex_account_preflight import inspect_account_mapping, recheck_account_mapping


def roots(tmp_path):
    home = tmp_path / 'home'
    account = home / '.codex'
    home.mkdir(mode=0o700)
    account.mkdir(mode=0o700)
    return home, account


def test_nonempty_account_is_not_opened_or_recursively_inventoried(tmp_path, monkeypatch):
    home, account = roots(tmp_path)
    (account / 'auth.json').write_text('generated account sentinel')
    (account / 'unrelated').mkdir()
    (account / 'unrelated' / 'secret').write_text('generated unrelated sentinel')
    def forbidden(*args, **kwargs):
        raise AssertionError('account contents must not be read or listed')
    monkeypatch.setattr(Path, 'read_bytes', forbidden)
    monkeypatch.setattr(Path, 'read_text', forbidden)
    monkeypatch.setattr(Path, 'iterdir', forbidden)
    monkeypatch.setattr('os.walk', forbidden)
    observed = inspect_account_mapping(home, account)
    assert observed['roots']['codex_home']['path'] == str(account)
    assert 'sentinel' not in str(observed) and 'auth.json' not in str(observed)
    assert recheck_account_mapping(observed)
    assert not observed['generation_qualified']


def test_empty_home_is_not_account_readiness(tmp_path):
    observed = inspect_account_mapping(*roots(tmp_path))
    assert observed['account_detection'] == 'status_unavailable'
    assert 'managed_normalized_account_status_unproven' in observed['blockers']
    assert 'account_runtime_attribution_unqualified' in observed['blockers']


@pytest.mark.parametrize('name,reason', [('.env', 'account_dotenv_unsuppressed'),
                                         ('config.toml', 'status_user_config_not_isolated')])
def test_bootstrap_presence_invalidates_observation_without_reading(tmp_path, name, reason):
    home, account = roots(tmp_path)
    observed = inspect_account_mapping(home, account)
    (account / name).symlink_to(account / 'unreadable-target')
    current = inspect_account_mapping(home, account)
    assert reason in current['blockers']
    assert not recheck_account_mapping(observed)


@pytest.mark.parametrize('subpath', ['.', 'tmp', 'tmp/arg0'])
def test_group_writable_account_or_runtime_parent_is_blocked(tmp_path, subpath):
    home, account = roots(tmp_path)
    (account / 'tmp').mkdir(mode=0o700)
    (account / 'tmp/arg0').mkdir(mode=0o700)
    (account / subpath).chmod(0o775)
    observed = inspect_account_mapping(home, account)
    assert any('unsafe' in reason for reason in observed['blockers'])


@pytest.mark.parametrize('subpath', ['.', 'tmp/arg0'])
def test_replaced_root_or_shared_parent_invalidates_binding(tmp_path, subpath):
    home, account = roots(tmp_path)
    (account / 'tmp').mkdir(mode=0o700)
    (account / 'tmp/arg0').mkdir(mode=0o700)
    observed = inspect_account_mapping(home, account)
    target = account / subpath
    target.rename(target.with_name(target.name + '-old'))
    target.mkdir(mode=0o700)
    assert not recheck_account_mapping(observed)


def test_linked_account_is_not_adopted(tmp_path):
    home, account = roots(tmp_path)
    link = home / 'linked'
    link.symlink_to(account, target_is_directory=True)
    assert 'codex_home_unsafe_or_unavailable' in inspect_account_mapping(home, link)['blockers']
