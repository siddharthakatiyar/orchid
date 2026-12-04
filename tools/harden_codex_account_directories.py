"""One-time B4.1 owner-authorized correction; never called by preflight.

Only the two literal deployment paths below can be changed. Historical metadata
is supplied for identity verification; no account contents are read or enumerated.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import pwd

from execution.candidate import _directory_fd
from execution.process.managed import write_record

_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
AUTHORIZED_TARGETS = (str(_HOME / '.codex'),
                      str(_HOME / '.codex/tmp'))


def _metadata(path, descriptor):
    info = os.fstat(descriptor)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or os.geteuid() == 0:
        raise ValueError('authorized_directory_owner_or_type_mismatch')
    return {'path': path, 'device': info.st_dev, 'inode': info.st_ino,
            'uid': info.st_uid, 'gid': info.st_gid, 'mode': stat.S_IMODE(info.st_mode)}


def correct_authorized_directories(expected: dict, evidence: Path) -> dict:
    """Check both targets before changing either; retain partial results on error.

    `expected` must bind path/device/inode/uid/gid from the prior diagnostic.
    Existing modes are recorded afresh; no-op modes are never broadened.
    """
    if set(expected) != set(AUTHORIZED_TARGETS):
        raise ValueError('only_two_authorized_directory_targets')
    evidence.mkdir(mode=0o700)
    descriptors = {}
    result = {'authorization': 'B4.1 exact two directories; remove only 0022',
              'before': [], 'after': [], 'outcome': 'not_applied'}
    try:
        for path in AUTHORIZED_TARGETS:
            fd = _directory_fd(Path(path))
            descriptors[path] = fd
            row = _metadata(path, fd)
            if any(row[k] != expected[path][k] for k in ('path', 'device', 'inode', 'uid', 'gid')):
                raise ValueError('authorized_directory_identity_mismatch')
            result['before'].append(row)
        write_record(evidence / 'checked-before.json', result)
        for row in result['before']:
            path = row['path']
            # Verify the named path still reaches the held directory, without
            # following any substituted component. fchmod uses the original fd.
            check = _directory_fd(Path(path))
            try:
                if _metadata(path, check) != row or _metadata(path, descriptors[path]) != row:
                    raise ValueError('authorized_directory_changed_before_correction')
            finally:
                os.close(check)
            wanted = row['mode'] & ~0o022
            if wanted != row['mode']:
                os.fchmod(descriptors[path], wanted)
            after = _metadata(path, descriptors[path])
            if after != {**row, 'mode': wanted}:
                raise ValueError('authorized_directory_correction_mismatch')
            result['after'].append({**after, 'action': 'changed' if wanted != row['mode'] else 'no_op'})
            write_record(evidence / f'correction-{len(result["after"])}.json', result['after'][-1])
        for after in result['after']:
            check = _directory_fd(Path(after['path']))
            try:
                if _metadata(after['path'], check) != {k: v for k, v in after.items() if k != 'action'}:
                    raise ValueError('authorized_directory_changed_after_correction')
            finally:
                os.close(check)
        result['outcome'] = 'completed'
        return result
    except (OSError, ValueError, KeyError):
        result['outcome'] = 'partial_or_rejected'
        raise ValueError('authorized_directory_correction_incomplete') from None
    finally:
        for fd in descriptors.values():
            os.close(fd)
        write_record(evidence / 'result.json', result)
