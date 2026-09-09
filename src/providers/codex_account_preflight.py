"""Metadata-only account mapping diagnostic; never a generation qualification.

Persistent account roots are not invocation artifact trees. This module neither
opens account files nor launches Codex. A structurally acceptable root still
needs native attribution, isolated status evidence and separate qualification.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat


def _directory(path: Path) -> dict:
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('account_absolute_normal_path_required')
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for index, part in enumerate(path.parts[1:], start=1):
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            system_sticky_ancestor = (info.st_uid == 0 and info.st_mode & stat.S_ISVTX
                                      and index < len(path.parts) - 1)
            if info.st_uid not in (0, os.geteuid()) or (info.st_mode & 0o022 and not system_sticky_ancestor):
                raise ValueError('account_parent_ownership_or_mode')
        info = os.fstat(fd)
        if info.st_uid != os.geteuid():
            raise ValueError('account_root_owner')
        return {'path': str(path), 'device': info.st_dev, 'inode': info.st_ino,
                'uid': info.st_uid, 'gid': info.st_gid, 'mode': stat.S_IMODE(info.st_mode)}
    finally:
        os.close(fd)


def inspect_account_mapping(home: Path, codex_home: Path) -> dict:
    """Observe explicit roots and exact bootstrap paths, without listing children.

    There is deliberately no `ready` result: this diagnostic consumes neither
    account-local runtime qualification nor managed account-status evidence.
    """
    result = {'version': 'codex-account-mapping-diagnostic-v1',
              'parent_home': str(home), 'parent_codex_home': str(codex_home),
              'runtime_placement': 'CODEX_HOME/tmp/arg0',
              'auth_policy': 'subscription/local_account/no_api_credentials',
              'roots': {}, 'bootstrap': {}, 'blockers': [],
              'account_detection': 'status_unavailable',
              'generation_qualified': False}
    for name, path in (('home', home), ('codex_home', codex_home)):
        try:
            result['roots'][name] = _directory(Path(path))
        except (OSError, ValueError):
            result['blockers'].append(name + '_unsafe_or_unavailable')
    # Do not descend into a root that already failed structural validation.
    if 'codex_home' in result['roots']:
        root = Path(codex_home)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            bound = result['roots']['codex_home']
            if (info.st_dev, info.st_ino) != (bound['device'], bound['inode']):
                raise ValueError('account_root_changed')
            for name in ('.env', 'config.toml'):
                try:
                    os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    result['bootstrap'][name] = 'absent'
                else:
                    result['bootstrap'][name] = 'present_not_opened'
                    result['blockers'].append('account_dotenv_unsuppressed' if name == '.env'
                                              else 'status_user_config_not_isolated')
            for name in ('tmp', 'tmp/arg0'):
                path = root / name
                try:
                    result['roots'][name] = _directory(path)
                except FileNotFoundError:
                    result['roots'][name] = {'path': str(path), 'state': 'not_materialized'}
                except (OSError, ValueError):
                    result['blockers'].append('shared_runtime_parent_unsafe_or_unavailable')
        except (OSError, ValueError):
            result['blockers'].append('account_root_changed_or_unavailable')
        finally:
            os.close(fd)
    result['blockers'].append('account_runtime_attribution_unqualified')
    result['blockers'].append('managed_normalized_account_status_unproven')
    return result


def recheck_account_mapping(observation: dict) -> bool:
    """Structural equality only; never interprets it as account availability."""
    return observation == inspect_account_mapping(
        Path(observation['parent_home']), Path(observation['parent_codex_home']))
