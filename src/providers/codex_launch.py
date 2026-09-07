"""Reviewed Codex parent executable search policy for the qualified Linux route."""
from __future__ import annotations

import hashlib
import errno
import os
import shutil
import stat
import subprocess
from pathlib import Path

CODEX_PARENT_PATH = '/usr/bin:/bin'
APPROVED_BWRAP = '/usr/bin/bwrap'
APPROVED_BWRAP_SHA256 = '0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0'
APPROVED_BWRAP_VERSION = 'bubblewrap 0.11.1'


def observe_parent_launch(parent_path: str = CODEX_PARENT_PATH) -> dict[str, str]:
    """Non-privileged, fail-closed observation; never fall back to bundled Bubblewrap."""
    if parent_path != CODEX_PARENT_PATH:
        raise ValueError('unreviewed Codex parent PATH')
    for location in parent_path.split(':'):
        original = Path(location)
        if original.is_symlink() and original.lstat().st_uid != 0:
            raise ValueError('untrusted search path link')
        resolved = original.resolve(strict=True)
        for directory in (resolved, *resolved.parents):
            metadata = directory.stat()
            if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_mode & 0o022:
                raise ValueError('writable executable search path')
    selected = shutil.which('bwrap', path=parent_path)
    if selected is None or str(Path(selected).resolve(strict=True)) != APPROVED_BWRAP:
        raise ValueError('approved Bubblewrap unavailable')
    path = Path(selected)
    metadata = path.stat()
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0
            or metadata.st_mode & 0o6022 or not os.access(path, os.X_OK)):
        raise ValueError('unsafe Bubblewrap executable')
    try:
        capabilities = os.getxattr(path, 'security.capability')
    except OSError as error:
        if error.errno not in {errno.ENODATA, errno.ENOTSUP}:
            raise ValueError('Bubblewrap capabilities unavailable') from error
    else:
        if capabilities:
            raise ValueError('Bubblewrap file capabilities are unreviewed')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != APPROVED_BWRAP_SHA256:
        raise ValueError('Bubblewrap identity changed')
    try:
        completed = subprocess.run([str(path), '--version'], env={'PATH': parent_path},
                                   capture_output=True, text=True, timeout=5, check=True)
    except subprocess.SubprocessError as error:
        raise ValueError('Bubblewrap version unavailable') from error
    version = completed.stdout.strip()
    if version != APPROVED_BWRAP_VERSION:
        raise ValueError('Bubblewrap version changed')
    return {'parent_path': parent_path, 'bwrap_path': APPROVED_BWRAP,
            'bwrap_sha256': digest, 'bwrap_version': version}
