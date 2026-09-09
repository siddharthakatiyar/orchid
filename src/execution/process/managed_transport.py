"""Opt-in facade for the operations used by the existing Codex transport."""
from dataclasses import dataclass
from pathlib import Path
import time

from .managed import ManagedJob, ManagedJobError, digest, read_record, terminal_facts, write_record
from .runner import LocalProcessRunner


@dataclass
class ManagedHandle:
    job: ManagedJob
    deadline: float
    native_session_id: str | None = None
    result: object = None

    @property
    def stdout_path(self):
        return self.job.root / 'stdout.log'

    @property
    def stderr_path(self):
        return self.job.root / 'stderr.log'

    @property
    def pid(self):
        return self.job.identity['pid']

    @property
    def stream_identities(self):
        return {self.job.root / name: (value['device'], value['inode'])
                for name, value in read_record(self.job.root / 'launcher-ready.json')['streams'].items()}


class ManagedProcessRunner:
    """No LocalProcessRunner dispatch or fallback; helpers only share serialization."""
    managed_required = True
    _command_sha256 = staticmethod(LocalProcessRunner._command_sha256)
    _result_json = staticmethod(LocalProcessRunner._result_json)

    def __init__(self, log_root, *, source_manifest_sha256, on_intent,
                 on_completion, before_release=None, manager=None, defer_reference_release=False,
                 on_observation=None):
        self.log_root = Path(log_root)
        self.log_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.source_manifest_sha256 = source_manifest_sha256
        self.on_intent = on_intent
        self.on_completion = on_completion
        self.on_observation = on_observation
        self.before_release = before_release
        self.manager = manager
        self.handle = None
        self.defer_reference_release = defer_reference_release

    def start(self, command, *, cwd, timeout_seconds, environment,
              inherit_ambient_environment, run_id, stdin_path, journal_context):
        if inherit_ambient_environment or journal_context.control_plane_invocation_id != run_id:
            raise ManagedJobError('managed_transport_identity_or_environment_invalid')
        if not 1 <= timeout_seconds <= 300:
            raise ManagedJobError('managed_transport_deadline_unsupported')
        started = time.monotonic()
        def release():
            if time.monotonic() >= started + timeout_seconds:
                raise ManagedJobError('managed_transport_deadline_before_release')
            if self.before_release is not None:
                self.before_release()
        job = ManagedJob(self.log_root / run_id, manager=self.manager).start(command,
            operation_id=run_id, cwd=str(cwd), environment=environment,
            runtime_seconds=int(timeout_seconds), creation_mask='0077', stdin_path=stdin_path,
            snapshot_id=journal_context.selected_snapshot_id,
            source_manifest_sha256=self.source_manifest_sha256,
            on_intent=self.on_intent, before_release=release)
        self.handle = ManagedHandle(job, started + timeout_seconds)
        return self.handle

    def record_native_session(self, handle, native_session_id):
        if (not native_session_id or len(native_session_id) > 256
                or any(ord(c) < 32 for c in native_session_id)):
            raise ManagedJobError('native_session_invalid')
        if handle.native_session_id is not None:
            if handle.native_session_id != native_session_id:
                raise ManagedJobError('native_session_changed')
            return
        write_record(handle.job.root / 'native-session.json', {
            'native_session_id': native_session_id, 'pid': handle.pid,
            'intent_sha256': digest(handle.job.intent),
            'identity_sha256': digest(handle.job.identity)})
        handle.native_session_id = native_session_id

    def _complete(self, handle, receipt):
        handle.result = handle.job.process_result()
        return handle.result

    def poll(self, handle):
        if handle.result is not None:
            return handle.result
        observed, populated = handle.job.observe()
        if self.on_observation is not None and time.monotonic() < handle.deadline:
            self.on_observation(handle.job, observed, populated)
        pending = handle.job.root / 'target-exited-job-running.json'
        if populated == 1 and observed.get('ExecMainCode') in ('1', '2', '3') and not pending.exists():
            write_record(pending, {'observed': observed, 'populated': populated,
                                  'identity_sha256': digest(handle.job.identity)})
        try:
            terminal_facts(observed, populated)
        except ManagedJobError:
            if time.monotonic() >= handle.deadline:
                write_record(handle.job.root / 'stop-intent.json', {'outcome': 'timed_out'})
                return self.cancel(handle)
            return None
        return self._complete(handle, handle.job.wait(on_completion=self.on_completion, retain_reference=True))

    def cancel(self, handle):
        if handle.result is not None:
            return handle.result
        job = handle.job
        if not (job.root / 'stop-intent.json').exists():
            write_record(job.root / 'stop-intent.json', {'outcome': 'cancelled'})
        job.observe()
        job.manager.stop(job.intent['unit'])
        if (job.root / 'completion.json').exists():
            # A completion callback can fail after the receipt was saved. The
            # already terminal disposition cannot be replaced by cancellation.
            if job.reference:
                job.reference.close()
                job.reference = None
            raise ManagedJobError('managed_completion_callback_failed')
        return self._complete(handle, job.wait(on_completion=self.on_completion, retain_reference=True))

    def abort_active(self):
        if self.handle is not None:
            result = self.cancel(self.handle)
            write_record(self.handle.job.root / 'transport-error.json', {
                'reason': 'transport_or_evidence_callback_failed',
                'cleanup_state': result.state.value})

    def release_reference(self):
        if self.handle is not None and self.handle.job.reference:
            self.handle.job.reference.close()
            self.handle.job.reference = None

    def record_transport(self, handle, record):
        write_record(handle.job.root / 'transport.json', record)
