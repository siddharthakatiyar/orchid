#!/usr/bin/python3
"""Owner-run, exact-artifact installation. No arguments or repository imports."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]   # the checkout sits directly in the staging account's home
SOURCE = REPO.parent / '.orchid-bwrap-preparation-20260921/prepared-2/stage/bwrap'
PROFILE_SOURCE = REPO / 'docs/phase2c2_orchid_bwrap_012.apparmor'
BINARY_SHA = '4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0'
PROFILE_SHA = 'c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4'
PREPROCESSED_SHA = '4bd8d990ec73b934b6240c943ae013b946533f05a1ed684ff7fc0807030710f0'
ABI_SHA = '6939ba05dd5b8e4934fc8d912d22ad13f4f77710b097287a2d2d37be6cabe775'
TOP = Path('/opt/orchid')
PREFIX = TOP / 'bubblewrap/0.12.0'
BINARY = PREFIX / 'bin/bwrap'
BASE = Path('/etc/apparmor.d')
POLICY = BASE / 'orchid-bwrap-012'
PARSER = Path('/usr/sbin/apparmor_parser')
LOADED = Path('/sys/kernel/security/apparmor/profiles')
NAMES = ('orchid_bwrap_012', 'orchid_unpriv_bwrap_012')
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'HOME': '/root', 'LC_ALL': 'C', 'TZ': 'UTC'}


class Refusal(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise Refusal(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def identity(s):
    return (s.st_dev, s.st_ino)


def metadata(s, path, directory=False):
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(kind(s.st_mode), f'wrong type: {path}')
    require(s.st_uid == 0 and s.st_gid == 0 and not s.st_mode & 0o7022,
            f'unsafe ownership/mode: {path}')


def trusted(path, directory=True):
    for p in reversed((path, *path.parents)):
        metadata(p.lstat(), p, directory=(p != path or directory))


def absent(path):
    require(not os.path.lexists(path), f'already exists: {path}')


def read_file(path, limit, expected=None, owned=False):
    # Walk with directory descriptors: no symlink in any source path component.
    parent = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = nxt
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1,
                f'not single-link regular file: {path}')
        require(not before.st_mode & 0o6000, f'setid file: {path}')
        require('security.capability' not in os.listxattr(fd), f'capabilities: {path}')
        require(before.st_size <= limit, f'oversized: {path}')
        if owned:
            metadata(before, path)
        with os.fdopen(os.dup(fd), 'rb') as stream:
            data = stream.read(limit + 1)
        after = os.fstat(fd)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns',
                  'st_mode', 'st_uid', 'st_gid', 'st_nlink')
        require(all(getattr(before, k) == getattr(after, k) for k in fields)
                and len(data) == before.st_size, f'changed while reading: {path}')
        require(identity(path.lstat()) == identity(before), f'changed identity: {path}')
        require(expected is None or sha(data) == expected, f'hash mismatch: {path}')
        return data
    finally:
        os.close(fd)


def includes_safe():
    trusted(BASE)
    for local in ('local/orchid-bwrap-012', 'local/orchid_unpriv_bwrap_012'):
        trusted((BASE / local).parent)
        absent(BASE / local)
    trusted(BASE / 'abi')
    read_file(BASE / 'abi/5.0', 65536, ABI_SHA, owned=True)
    # Includes are root-managed; reject symlinks and unsafe directory/file modes.
    trusted(BASE / 'tunables')
    count = 0
    for parent, dirs, files in os.walk(BASE / 'tunables', followlinks=False):
        for name in dirs + files:
            count += 1
            require(count <= 256, 'unexpectedly large tunables tree')
            p = Path(parent) / name
            metadata(p.lstat(), p, directory=name in dirs)


def profiles():
    # securityfs files have size zero: use a bounded read, not regular-file size.
    with LOADED.open('rb') as stream:
        data = stream.read(4 * 1024 * 1024 + 1)
    require(len(data) <= 4 * 1024 * 1024, 'loaded profile list too large')
    lines = data.decode('utf-8').splitlines()
    require(all(re.fullmatch(r'.+ \([a-z]+\)', x) for x in lines), 'unrecognized loaded state')
    return lines


def no_collision(lines):
    require(not any(n in line for n in NAMES for line in lines), 'dedicated profile name already loaded')


def loaded_ok(lines):
    for name in NAMES:
        require(lines.count(name + ' (enforce)') == 1, f'missing/wrong loaded mode: {name}')
    require(not any(any(n in line for n in NAMES) and line not in
                    [n + ' (enforce)' for n in NAMES] for line in lines),
            'unexpected stacked/namespaced dedicated definition')


def parser(*options):
    result = subprocess.run([str(PARSER), '--config-file', '/dev/null', '--skip-cache',
                             '--jobs', '1', '--max-jobs', '1', '--base', str(BASE),
                             *options, str(POLICY)], cwd='/', env=ENV, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    require(result.returncode == 0, f'parser failed {options}: {result.stderr.decode(errors="replace")}')
    return result.stdout


def require_root():
    require(os.getuid() == os.geteuid() == os.getgid() == os.getegid() == 0,
            'requires an ordinary root administrator session')


def install():
    require_root()
    os.umask(0o077)
    created = []
    held = {}
    load_attempted = False

    def remember(path, fd):
        held[path] = fd
        created.append({'path': str(path), 'dev': os.fstat(fd).st_dev, 'ino': os.fstat(fd).st_ino})

    def create_file(path, data):
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        remember(path, fd)
        with os.fdopen(os.dup(fd), 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    def check(path, digest, limit):
        require(identity(path.lstat()) == identity(os.fstat(held[path])), f'altered copied identity: {path}')
        read_file(path, limit, digest, owned=True)

    try:
        binary = read_file(SOURCE, 97568, BINARY_SHA)
        require(len(binary) == 97568, 'wrong executable size')
        policy = read_file(PROFILE_SOURCE, 65536, PROFILE_SHA)
        for p in (TOP.parent, BASE):
            trusted(p)
        trusted(PARSER, directory=False)
        require(os.access(PARSER, os.X_OK), 'parser not executable')
        includes_safe()
        absent(TOP)
        absent(POLICY)
        no_collision(profiles())  # Unreadable state fails before filesystem mutation.
        for p in (TOP, TOP / 'bubblewrap', PREFIX, PREFIX / 'bin'):
            p.mkdir(mode=0o700)
            remember(p, os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
            metadata(os.fstat(held[p]), p, directory=True)
        create_file(BINARY, binary)
        create_file(POLICY, policy)
        check(BINARY, BINARY_SHA, 97568)
        check(POLICY, PROFILE_SHA, 65536)
        require(sha(parser('--skip-kernel-load', '--preprocess')) == PREPROCESSED_SHA,
                'resolved includes differ from reviewed expansion')
        require(parser('--skip-kernel-load', '--names').decode().splitlines() == list(NAMES),
                'unexpected policy definitions')
        parser('--skip-kernel-load')  # Full syntax/feature compilation, no cache writes.
        includes_safe()
        check(POLICY, PROFILE_SHA, 65536)
        no_collision(profiles())
        load_attempted = True
        parser('--add')
        observed = profiles()
        loaded_ok(observed)
        check(BINARY, BINARY_SHA, 97568)
        check(POLICY, PROFILE_SHA, 65536)
        # Root-only TOP remains the access gate throughout final permission checks.
        os.fchmod(held[BINARY], 0o755)
        os.fchmod(held[POLICY], 0o644)
        for p in (PREFIX / 'bin', PREFIX, TOP / 'bubblewrap'):
            os.fchmod(held[p], 0o755)
        facts = []
        for p, fd in held.items():
            s = os.fstat(fd)
            require(identity(p.lstat()) == identity(s), f'changed final identity: {p}')
            metadata(s, p, directory=stat.S_ISDIR(s.st_mode))
            expected_mode = 0o700 if p == TOP else 0o644 if p == POLICY else 0o755
            require(stat.S_IMODE(s.st_mode) == expected_mode, f'wrong final mode: {p}')
            facts.append({'path': str(p), 'uid': s.st_uid, 'gid': s.st_gid,
                          'mode': oct(0o755 if p == TOP else expected_mode),
                          'dev': s.st_dev, 'ino': s.st_ino})
        check(BINARY, BINARY_SHA, 97568)
        check(POLICY, PROFILE_SHA, 65536)
        loaded_ok(profiles())
        receipt = {'status': 'installation_checks_passed', 'binary_sha256': BINARY_SHA,
                   'profile_sha256': PROFILE_SHA, 'preprocessed_sha256': PREPROCESSED_SHA,
                   'loaded': [n + ' (enforce)' for n in NAMES], 'files': facts,
                   'note': 'TOP 0755 is the last publication step; verify its actual mode.'}
        create_file(PREFIX / 'installation-receipt.json', (json.dumps(receipt, indent=2) + '\n').encode())
        metadata(os.fstat(held[PREFIX / 'installation-receipt.json']), PREFIX / 'installation-receipt.json')
        os.fchmod(held[TOP], 0o755)  # Sole publication gate, after every required check.
        print('INSTALLED: exact artifacts; both dedicated profiles enforce; Orchid remains blocked.')
        print(json.dumps(receipt, indent=2))
    except BaseException as exc:
        # Restrict only descriptors this invocation created, never arbitrary paths.
        for p, mode in ((TOP, 0o700), (BINARY, 0o600)):
            if p in held:
                try:
                    os.fchmod(held[p], mode)
                except OSError as seal_error:
                    print(f'RESEAL FAILED: {p}: {seal_error}', file=sys.stderr)
        print(json.dumps({'error': str(exc), 'created': created,
                          'definitions_may_have_loaded': list(NAMES) if load_attempted else [],
                          'action': 'STOP. Keep Orchid blocked; administrator inspection required.'}, indent=2),
              file=sys.stderr)
        raise
    finally:
        for fd in held.values():
            os.close(fd)


def interrupted(signum, frame):
    raise Refusal(f'interrupted by signal {signum}')


if __name__ == '__main__':
    require(len(sys.argv) == 1 and sys.flags.isolated and sys.flags.no_site,
            'run the reviewed hash-checking command with python3 -I -S; no arguments')
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, interrupted)
    install()
