"""Opt-in systemd user jobs. Not wired into provider qualification or routing.

Only the owning manager enforces teardown. PID/PGID observations never authorize
completion. The controller retains a D-Bus unit reference until evidence is saved.
"""
from __future__ import annotations
import ctypes
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import uuid
from datetime import UTC, datetime
from hashlib import sha256

from config import canonical_json_bytes
from execution.candidate import read_trusted_file
from .runner import LocalProcessRunner, ProcessExecutionError, ProcessResult, ProcessState


class ManagedJobError(ProcessExecutionError):
    pass


FIXED = {'Type': 'exec', 'ExitType': 'cgroup', 'KillMode': 'control-group',
         'Restart': 'no', 'SendSIGKILL': 'yes', 'Delegate': 'no',
         'RemainAfterExit': 'yes', 'RuntimeRandomizedExtraUSec': '0'}
PROPERTIES = tuple(FIXED) + ('Id', 'LoadState', 'InvocationID', 'ControlGroup',
    'ActiveState', 'SubState', 'Result', 'ExecMainPID', 'ExecMainCode',
    'ExecMainStatus', 'ExecMainStartTimestampMonotonic', 'ExecMainExitTimestampMonotonic',
    'RuntimeMaxUSec', 'TimeoutStopUSec', 'NRestarts', 'UMask')


def digest(value):
    return sha256(canonical_json_bytes(value)).hexdigest()


def write_record(path: Path, value) -> None:
    data = canonical_json_bytes(value) + b'\n'
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Exclusive publication: partial records are never visible, existing evidence
        # is never replaced, and the directory is synced before releasing a target.
        os.link(temporary, path, follow_symlinks=False)
        temporary.unlink()
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def read_record(path):
    return json.loads(read_trusted_file(Path(path), 65536))


def boot_id():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def stdin_binding(path):
    """Bind finite, protected prompt input without opening FIFOs or following links."""
    path = Path(path)
    if not path.is_absolute():
        raise ManagedJobError('stdin_absolute_path_required')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_mode & 0o022 or before.st_size > 65536):
            raise ManagedJobError('stdin_not_bounded_protected_regular_file')
        data = os.read(fd, 65537)
        after = os.fstat(fd)
        if ((before.st_size, before.st_mtime_ns, before.st_ctime_ns) !=
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns) or len(data) != before.st_size):
            raise ManagedJobError('stdin_changed')
        return {'path': str(path), 'device': before.st_dev, 'inode': before.st_ino,
                'size': len(data), 'sha256': sha256(data).hexdigest(),
                'uid': before.st_uid, 'mode': stat.S_IMODE(before.st_mode)}
    finally:
        os.close(fd)


class UnitReference:
    """One sd-bus connection solely to retain one exact transient unit."""
    def __init__(self, unit):
        self.lib = ctypes.CDLL('libsystemd.so.0')
        self.bus = ctypes.c_void_p()
        self.lib.sd_bus_open_user.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        self.lib.sd_bus_open_user.restype = ctypes.c_int
        self.lib.sd_bus_unref.argtypes = [ctypes.c_void_p]
        self.lib.sd_bus_unref.restype = ctypes.c_void_p
        self.lib.sd_bus_call_method.restype = ctypes.c_int
        # Fixed args of this variadic C function; the final string is a vararg.
        self.lib.sd_bus_call_method.argtypes = [ctypes.c_void_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_char_p]
        if self.lib.sd_bus_open_user(ctypes.byref(self.bus)) < 0:
            raise ManagedJobError('manager_unavailable')
        result = self.lib.sd_bus_call_method(self.bus, b'org.freedesktop.systemd1',
            b'/org/freedesktop/systemd1', b'org.freedesktop.systemd1.Manager',
            b'RefUnit', None, None, b's', ctypes.c_char_p(unit.encode()))
        if result < 0:
            self.close()
            raise ManagedJobError('unit_reference_unavailable')

    def close(self):
        if self.bus:
            self.lib.sd_bus_unref(self.bus)
            self.bus = ctypes.c_void_p()


class UserManager:
    """Narrow installed user-manager interface, no alternate channels or retries."""
    def call(self, argv):
        try:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, timeout=15, close_fds=True)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ManagedJobError('manager_unavailable_or_uncertain') from error
        if result.returncode:
            raise ManagedJobError(f'manager_call_failed: {result.stderr.strip()[:1000]}')
        return result.stdout

    def show(self, unit=None):
        argv = ['/usr/bin/systemctl', '--user', '--no-ask-password', '--no-pager', 'show']
        if unit:
            argv += [unit] + ['--property=' + key for key in PROPERTIES]
        else:
            argv += ['--property=Version', '--property=ControlGroup']
        return dict(line.split('=', 1) for line in self.call(argv).splitlines() if '=' in line)

    def create(self, intent, root):
        spec = intent['launch']
        argv = ['/usr/bin/systemd-run', '--user', '--no-ask-password',
                '--unit=' + intent['unit'], '--service-type=exec']
        props = {**FIXED, 'RuntimeMaxSec': f"{spec['runtime_seconds']}s",
                 'TimeoutStopSec': f"{spec['stop_seconds']}s"}
        if spec.get('creation_mask') is not None:
            props['UMask'] = spec['creation_mask']
        for key, value in props.items():
            argv += ['--property=' + ('RuntimeRandomizedExtraSec' if key == 'RuntimeRandomizedExtraUSec' else key) + '=' + value]
        # env -i clears the manager environment *before* Python starts.
        argv += ['/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', '/usr/bin/python3', '-I',
                 str(Path(__file__).with_name('managed_launcher.py')), str(root)]
        return self.call(argv)

    def stop(self, unit):
        self.call(['/usr/bin/systemctl', '--user', '--no-ask-password', 'stop', unit])

    def reference(self, unit):
        return UnitReference(unit)


def validate_intent(intent):
    operation = intent['operation_id']
    if intent['launch'].get('creation_mask') not in (None, '0077'):
        raise ManagedJobError('invalid_creation_mask')
    if (intent.get('version') != 1
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', operation)
            or not re.fullmatch('[a-f0-9]{32}', intent['nonce'])
            or intent['unit'] != 'orchid-job-' + operation.lower() + '-' + intent['nonce'] + '.service'
            or intent['launch_sha256'] != digest(intent['launch'])
            or intent['requested_properties'] != FIXED
            or intent['recovery_policy'] != 'stop_without_redispatch'):
        raise ManagedJobError('intent_invalid')


def validate_effective(intent, observed):
    mask = intent['launch'].get('creation_mask')
    if mask is not None and (mask != '0077' or observed.get('UMask') != mask):
        raise ManagedJobError('required_creation_mask_ineffective')
    if any(observed.get(k) != v for k, v in FIXED.items()):
        raise ManagedJobError('required_property_ineffective')
    for name, seconds in (('RuntimeMaxUSec', 'runtime_seconds'), ('TimeoutStopUSec', 'stop_seconds')):
        minutes, remainder = divmod(intent['launch'][seconds], 60)
        expected = (f'{minutes}min' + (f' {remainder}s' if remainder else '')
                    if minutes else f'{remainder}s')
        if observed.get(name) != expected:
            raise ManagedJobError('required_deadline_ineffective')
    if (observed.get('Id') != intent['unit'] or observed.get('LoadState') != 'loaded'
            or observed.get('NRestarts') != '0'):
        raise ManagedJobError('unit_identity_or_restart_mismatch')


def validate_identity(intent, identity, observed):
    validate_effective(intent, observed)
    if (identity['boot_id'] != boot_id() or identity['uid'] != os.getuid()
            or observed.get('InvocationID') != identity['invocation_id']
            or observed.get('ExecMainPID') != str(identity['pid'])
            or observed.get('ExecMainStartTimestampMonotonic') != identity['start_monotonic']
            or observed.get('ControlGroup') not in ('', identity['cgroup'])):
        raise ManagedJobError('job_identity_mismatch')


def terminal_facts(observed, populated):
    """Retained manager terminal state with ExitType=cgroup is the fallback proof.

    An absent cgroup or unit alone is never sufficient. The verified retained unit
    must have transitioned to exited/dead/failed, with terminal ExecMain evidence.
    """
    if populated not in (None, 0):
        raise ManagedJobError('job_still_populated')
    if ((observed.get('ActiveState'), observed.get('SubState')) not in
                {('active', 'exited'), ('inactive', 'dead'), ('failed', 'failed')}
            or observed.get('ExecMainCode') not in ('1', '2', '3')
            or int(observed.get('ExecMainExitTimestampMonotonic', '0')) <= 0):
        raise ManagedJobError('terminal_target_or_teardown_unknown')


class ManagedJob:
    def __init__(self, root, *, manager=None):
        self.root = Path(root).resolve()
        self.manager = manager or UserManager()
        self.reference = None

    def start(self, command, *, operation_id, environment, cwd, runtime_seconds=10,
              stop_seconds=2, snapshot_id=None, source_manifest_sha256=None, on_intent=None,
              creation_mask=None, stdin_path=None, before_release=None):
        self.deadline = time.monotonic() + runtime_seconds + stop_seconds + 5
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', operation_id):
            raise ManagedJobError('invalid_operation_identity')
        if creation_mask not in (None, '0077'):
            raise ManagedJobError('invalid_creation_mask')
        argv = LocalProcessRunner._validate_command(command)
        if not Path(argv[0]).is_absolute() or not Path(cwd).is_absolute():
            raise ManagedJobError('absolute_launch_paths_required')
        if (type(runtime_seconds) is not int or not 1 <= runtime_seconds <= 300
                or type(stop_seconds) is not int or not 1 <= stop_seconds <= 10):
            raise ManagedJobError('invalid_deadline')
        from providers.codex_launch import CODEX_PARENT_PATH, observe_parent_launch
        parent_path = environment.get('PATH')
        if parent_path == CODEX_PARENT_PATH:
            # Native setup has one reviewed dependency path; workers still get
            # the restricted path from the rendered containment policy.
            observe_parent_launch(parent_path)
        if parent_path not in ('/usr/bin:/bin', CODEX_PARENT_PATH) or any(
                not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k) or '\x00' in v
                for k, v in environment.items()):
            raise ManagedJobError('invalid_explicit_environment')
        # Exclusive operation directory is also the permanent no-redispatch reservation.
        self.root.mkdir(mode=0o700, parents=False)
        nonce = uuid.uuid4().hex
        launch = {'command': list(argv), 'cwd': str(cwd), 'environment': dict(environment),
                  'runtime_seconds': runtime_seconds, 'stop_seconds': stop_seconds}
        if creation_mask is not None:
            launch['creation_mask'] = creation_mask
        if stdin_path is not None:
            launch['stdin'] = stdin_binding(stdin_path)
        self.intent = {'version': 1, 'operation_id': operation_id, 'nonce': nonce,
            'unit': 'orchid-job-' + operation_id.lower() + '-' + nonce + '.service',
            'launch': launch, 'launch_sha256': digest(launch), 'requested_properties': FIXED,
            'launcher_sha256': sha256(Path(__file__).with_name('managed_launcher.py').read_bytes()).hexdigest(),
            'snapshot_id': snapshot_id, 'source_manifest_sha256': source_manifest_sha256,
            'created_at': datetime.now(UTC).isoformat(), 'recovery_policy': 'stop_without_redispatch'}
        write_record(self.root.parent / ('.orchid-managed-' + operation_id + '.json'),
                     {'root': str(self.root), 'unit': self.intent['unit'], 'intent_sha256': digest(self.intent)})
        write_record(self.root / 'intent.json', self.intent)
        write_record(self.root / 'launch.json', launch)
        if on_intent is not None:
            on_intent(self.intent, self.root)
        creation_requested = False
        try:
            write_record(self.root / 'manager.json', self.manager.show())
            creation_requested = True
            output = self.manager.create(self.intent, self.root)
            write_record(self.root / 'creation.json', {'stdout': output})
            self.reference = self.manager.reference(self.intent['unit'])
            deadline = time.monotonic() + 3
            while not (self.root / 'launcher-ready.json').exists():
                if time.monotonic() > deadline:
                    raise ManagedJobError('partial_launch_unknown')
                time.sleep(.01)
            ready = read_record(self.root / 'launcher-ready.json')
            if creation_mask is not None and ready.get('creation_mask') != creation_mask:
                raise ManagedJobError('launcher_creation_mask_mismatch')
            if ready.get('stdin') != launch.get('stdin'):
                raise ManagedJobError('launcher_stdin_mismatch')
            observed = self.manager.show(self.intent['unit'])
            write_record(self.root / 'launch-observed.json', observed)
            validate_effective(self.intent, observed)
            cgroup = observed.get('ControlGroup', '')
            if (not cgroup.startswith('/user.slice/') or '..' in cgroup.split('/')
                    or not cgroup.endswith('/' + self.intent['unit'])
                    or ready['cgroup'] != '0::' + cgroup + '\n'
                    or observed.get('ExecMainPID') != str(ready['pid'])
                    or not re.fullmatch('[a-f0-9]{32}', observed.get('InvocationID', ''))):
                raise ManagedJobError('initial_target_boundary_mismatch')
            cgpath = Path('/sys/fs/cgroup' + cgroup)
            self.identity = {'uid': os.getuid(), 'boot_id': boot_id(),
                'invocation_id': observed['InvocationID'], 'cgroup': cgroup,
                'cgroup_inode': cgpath.stat().st_ino, 'cgroup_device': cgpath.stat().st_dev,
                'pid': ready['pid'], 'pgid': ready['pgid'], 'process_start_ticks': LocalProcessRunner._process_start_ticks(ready['pid']),
                'start_monotonic': observed['ExecMainStartTimestampMonotonic']}
            write_record(self.root / 'identity.json', self.identity)
            write_record(self.root / 'initial.json', observed)
            if stdin_path is not None and stdin_binding(stdin_path) != launch['stdin']:
                raise ManagedJobError('stdin_changed_before_release')
            if before_release is not None:
                before_release()
            write_record(self.root / 'release', {'intent_sha256': digest(self.intent)})
        except Exception as error:
            write_record(self.root / 'launch-error.json', {'error': str(error), 'outcome': 'uncertain'})
            # Creation may have happened. Only stop the exact reserved unit; never retry create.
            if creation_requested:
                try:
                    self.manager.stop(self.intent['unit'])
                    if hasattr(self, 'identity'):
                        write_record(self.root / 'stop-intent.json', {'outcome': 'uncertain'})
                        self.wait()
                except ManagedJobError:
                    pass
            if self.reference:
                self.reference.close()
            raise
        return self

    def observe(self):
        observed = self.manager.show(self.intent['unit'])
        validate_identity(self.intent, self.identity, observed)
        path = Path('/sys/fs/cgroup' + self.identity['cgroup'])
        populated = None
        try:
            stat = path.stat()
            if (stat.st_ino, stat.st_dev) != (self.identity['cgroup_inode'], self.identity['cgroup_device']):
                raise ManagedJobError('cgroup_replaced')
            populated = int(dict(line.split() for line in (path / 'cgroup.events').read_text().splitlines())['populated'])
        except FileNotFoundError:
            pass
        return observed, populated

    def cancel(self):
        if not (self.root / 'stop-intent.json').exists():
            write_record(self.root / 'stop-intent.json', {'outcome': 'cancelled'})
        self.observe()  # Verify exact identity before stopping.
        self.manager.stop(self.intent['unit'])
        return self.wait()

    def wait(self, *, on_completion=None, retain_reference=False):
        deadline = getattr(self, 'deadline', time.monotonic() + self.intent['launch']['stop_seconds'] + 5)
        while True:
            observed, populated = self.observe()
            try:
                terminal_facts(observed, populated)
                break
            except ManagedJobError:
                if time.monotonic() >= deadline:
                    raise ManagedJobError('job_teardown_unknown')
                time.sleep(.02)
        outcome = ('timed_out' if observed['Result'] == 'timeout' else
                   'succeeded' if observed['Result'] == 'success' and observed['ExecMainCode'] == '1'
                    and observed['ExecMainStatus'] == '0' else 'failed')
        if (self.root / 'stop-intent.json').exists():
            outcome = read_record(self.root / 'stop-intent.json')['outcome']
        receipt = {'version': 1, 'intent_sha256': digest(self.intent), 'identity_sha256': digest(self.identity),
            'initial_sha256': digest(read_record(self.root / 'initial.json')),
            'identity': self.identity, 'terminal': observed, 'populated': populated,
            'teardown_basis': 'verified_retained_manager_ExitType_cgroup_terminal',
            'outcome': outcome, 'finished_at': datetime.now(UTC).isoformat()}
        write_record(self.root / 'completion.json', receipt)
        self._write_process_result(receipt)
        if on_completion is not None:
            on_completion(receipt, self.root)
        # Persisted evidence precedes releasing the manager reference or resetting failures.
        self.manager.stop(self.intent['unit'])
        if self.reference and not retain_reference:
            self.reference.close()
            self.reference = None
        return receipt

    def _write_process_result(self, receipt):
        terminal = receipt['terminal']
        code = int(terminal['ExecMainStatus'])
        if terminal['ExecMainCode'] != '1':
            code = -code
        state = ProcessState(receipt['outcome']) if receipt['outcome'] != 'uncertain' else ProcessState.FAILED
        result = ProcessResult(self.intent['operation_id'], state, self.identity['pid'], code,
            self.intent['created_at'], receipt['finished_at'],
            (datetime.fromisoformat(receipt['finished_at']) - datetime.fromisoformat(self.intent['created_at'])).total_seconds(),
            self.root / 'stdout.log', self.root / 'stderr.log', self.root / 'process.json')
        write_record(result.metadata_path, {
            'journal_version': 1, 'control_plane_invocation_id': result.run_id,
            'selected_snapshot_id': self.intent['snapshot_id'],
            'command_sha256': LocalProcessRunner._command_sha256(self.intent['launch']['command']),
            'cwd': self.intent['launch']['cwd'], 'pid': result.pid, 'pgid': self.identity['pgid'],
            'process_start_ticks': self.identity['process_start_ticks'],
            'native_session_id': (read_record(self.root / 'native-session.json')['native_session_id']
                if (self.root / 'native-session.json').exists() else None), 'state': state.value,
            'result': LocalProcessRunner._result_json(result),
            'managed_job_receipt_sha256': digest(receipt)})
        return result

    def process_result(self):
        """Return the actual target result only after the managed receipt is durable."""
        payload = read_record(self.root / 'process.json')['result']
        return ProcessResult(**{key: ProcessState(value) if key == 'state' else
            Path(value) if key.endswith('_path') else value for key, value in payload.items()})

    @classmethod
    def recover(cls, root, *, intent_sha256, identity_sha256, manager=None):
        job = cls(root, manager=manager)
        job.intent = read_record(job.root / 'intent.json')
        job.identity = read_record(job.root / 'identity.json')
        if digest(job.intent) != intent_sha256 or digest(job.identity) != identity_sha256:
            raise ManagedJobError('recovery_evidence_mismatch')
        validate_intent(job.intent)
        validate_identity(job.intent, job.identity, read_record(job.root / 'initial.json'))
        if (job.root / 'completion.json').exists():
            raise ManagedJobError('terminal_already_recorded_no_redispatch')
        job.reference = job.manager.reference(job.intent['unit'])
        job.observe()
        if not (job.root / 'stop-intent.json').exists():
            write_record(job.root / 'stop-intent.json', {'outcome': 'uncertain'})
        job.manager.stop(job.intent['unit'])
        return job.wait()


def validate_completion(root, *, operation_id, receipt_sha256, snapshot_id=None,
                        source_manifest_sha256=None, require_success=True):
    """Internal capture prerequisite, in addition to existing proposal gates.

    The expected receipt hash belongs in external trusted authority, never source.
    This is not a live qualification receipt or a model-written success Boolean.
    """
    root = Path(root)
    intent = read_record(root / 'intent.json')
    identity = read_record(root / 'identity.json')
    initial = read_record(root / 'initial.json')
    receipt = read_record(root / 'completion.json')
    expected_unit = 'orchid-job-' + operation_id.lower() + '-' + intent['nonce'] + '.service'
    if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', operation_id)
            or not re.fullmatch('[a-f0-9]{32}', intent['nonce'])
            or intent['unit'] != expected_unit or intent['operation_id'] != operation_id
            or intent['snapshot_id'] != snapshot_id or intent['source_manifest_sha256'] != source_manifest_sha256
            or intent['launch_sha256'] != digest(intent['launch'])
            or receipt_sha256 != digest(receipt) or receipt['intent_sha256'] != digest(intent)
            or receipt['identity_sha256'] != digest(identity) or receipt['identity'] != identity
            or receipt['initial_sha256'] != digest(initial)
            or receipt['teardown_basis'] != 'verified_retained_manager_ExitType_cgroup_terminal'):
        raise ManagedJobError('receipt_binding_mismatch')
    validate_intent(intent)
    if receipt.get('version') != 1:
        raise ManagedJobError('receipt_version_unknown')
    validate_identity(intent, identity, initial)
    validate_identity(intent, identity, receipt['terminal'])
    terminal_facts(receipt['terminal'], receipt['populated'])
    if receipt['outcome'] not in {'succeeded', 'failed', 'cancelled', 'timed_out', 'uncertain'}:
        raise ManagedJobError('job_outcome_unknown')
    if require_success and (receipt['terminal']['ExecMainCode'] != '1' or receipt['outcome'] != 'succeeded' or receipt['terminal']['Result'] != 'success' or receipt['terminal']['ExecMainStatus'] != '0'):
        raise ManagedJobError('job_not_successful')
    return receipt
