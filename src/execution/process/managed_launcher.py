"""Trusted exec gate for the opt-in, non-production managed-job experiment.

Started with Python isolated mode and an empty environment. Never accepts shell text.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import sys
import time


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
    for fd, name in ((0, '/dev/null'), (1, str(root / 'stdout.log')), (2, str(root / 'stderr.log'))):
        flags = os.O_RDONLY if fd == 0 else os.O_WRONLY | os.O_CREAT | os.O_EXCL
        opened = os.open(name, flags, 0o600)
        os.dup2(opened, fd)
        if opened != fd:
            os.close(opened)
    ready = {'pid': os.getpid(), 'pgid': os.getpgrp(), 'cgroup': Path('/proc/self/cgroup').read_text(),
             'creation_mask': next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('Umask:')),
             'environment_keys': sorted(os.environ), 'fds': [0, 1, 2]}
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
    os.execve(spec['command'][0], spec['command'], spec['environment'])


if __name__ == '__main__':
    main()
