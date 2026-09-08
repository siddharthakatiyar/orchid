"""Trusted exec gate for the opt-in, non-production managed-job experiment.

Started with Python isolated mode and an empty environment. Never accepts shell text.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import sys
import time
import stat
from hashlib import sha256


def main() -> None:
    root = Path(sys.argv[1])
    spec = json.loads((root / 'launch.json').read_text())
    # No manager socket/activation descriptors survive exec. Logs are opened here.
    for name in os.listdir('/proc/self/fd'):
        fd = int(name)
        if fd > 2:
            try:
                os.close(fd)
            except OSError:
                pass
    # Launcher failures stay in the service journal; only the exec target owns
    # stdout/stderr logs. Open the finite input once and retain that exact inode.
    input_spec = spec.get('stdin')
    input_fd = os.open(input_spec['path'] if input_spec else '/dev/null',
                       os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if input_spec:
        info = os.fstat(input_fd)
        assert stat.S_ISREG(info.st_mode) and info.st_size <= 65536
        data = os.read(input_fd, 65537)
        actual = {'path': input_spec['path'], 'device': info.st_dev, 'inode': info.st_ino,
                  'size': len(data), 'sha256': sha256(data).hexdigest(),
                  'uid': info.st_uid, 'mode': stat.S_IMODE(info.st_mode)}
        assert actual == input_spec and not info.st_mode & 0o022
        os.lseek(input_fd, 0, os.SEEK_SET)
    output_fds = [os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                  for name in ('stdout.log', 'stderr.log')]
    ready = {'pid': os.getpid(), 'pgid': os.getpgrp(), 'cgroup': Path('/proc/self/cgroup').read_text(),
             'creation_mask': next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('Umask:')),
             'environment_keys': sorted(os.environ), 'fds': [0, 1, 2]}
    if input_spec:
        ready['stdin'] = actual
    ready['streams'] = {name: {'device': os.fstat(fd).st_dev, 'inode': os.fstat(fd).st_ino}
                        for name, fd in zip(('stdout.log', 'stderr.log'), output_fds)}
    fd = os.open(root / '.launcher-ready.tmp', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(ready, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.link(root / '.launcher-ready.tmp', root / 'launcher-ready.json')
    (root / '.launcher-ready.tmp').unlink()
    deadline = time.monotonic() + spec['runtime_seconds']
    while not (root / 'release').exists():
        if time.monotonic() >= deadline:
            sys.exit(124)
        time.sleep(0.01)
    os.chdir(spec['cwd'])
    diagnostic_fd = os.dup(2)  # CLOEXEC; target inherits only stdin/stdout/stderr.
    try:
        for target, opened in enumerate([input_fd, *output_fds]):
            os.dup2(opened, target)
            if opened != target:
                os.close(opened)
        os.execve(spec['command'][0], spec['command'], spec['environment'])
    except BaseException:
        os.dup2(diagnostic_fd, 2)
        raise
    finally:
        os.close(diagnostic_fd)


if __name__ == '__main__':
    main()
