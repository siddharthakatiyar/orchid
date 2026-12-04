"""Fixed read-only OpenCode runtime; external network and host HOME are absent."""
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import stat

from execution.process.managed import digest, read_record

BINARY = Path('/home/siddharthakatiyar/.opencode/bin/opencode')
BINARY_SHA256 = '9ca0b9953d49997601655e54f846a3efa464f237e47c6f1b04716d0f2e64c4c2'
BWRAP = Path('/opt/orchid/bubblewrap/0.12.0/bin/bwrap')
CHILD = Path(__file__).with_name('opencode_review_child.py')
MODEL = 'deepseek/deepseek-flash'
CANDIDATE = 'b8473299e29c34d372f8fa3e859edd4f0b6b922e'
TASK = 'D33-0001'
EXECUTION = 'review-D33-0001-1'


def runtime_identity():
    from providers.codex_account_preflight import _directory
    from providers.codex_launch import observe_parent_launch
    _directory(BINARY.parent)
    info = BINARY.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o755 or info.st_nlink != 1
            or 'security.capability' in os.listxattr(BINARY)
            or sha256(BINARY.read_bytes()).hexdigest() != BINARY_SHA256):
        raise ValueError('opencode_runtime_identity_changed')
    root = Path(__file__).parents[1]
    names = ('providers/opencode_review_runtime.py', 'providers/opencode_review_child.py',
             'providers/opencode_review_transport.py', 'providers/opencode_review.py',
             'execution/process/managed.py', 'execution/process/managed_launcher.py',
             'supervisor/opencode_review.py', 'supervisor/review_continuation.py', 'supervisor/supervisor.py',
             'state/store.py', 'execution/candidate_completion.py', 'execution/candidate_finalize.py',
             'supervisor/candidate_execution.py', '../tools/qualify_opencode_review.py', '../tools/run_independent_review.py')
    return {'binary': str(BINARY), 'sha256': BINARY_SHA256, 'version': '1.18.34',
            'kernel': platform.release(), 'launch': observe_parent_launch(),
            'code': {name: sha256((root/name).read_bytes()).hexdigest() for name in names}}


def native_config(capability):
    return {
        'model': MODEL, 'enabled_providers': ['deepseek'], 'permission': {'*': 'deny'},
        'snapshot': False, 'share': 'disabled', 'autoupdate': False, 'plugin': [],
        'lsp': False, 'formatter': False,
        'agent': {
            'title': {'disable': True}, 'summary': {'disable': True},
            'compaction': {'disable': True},
            'orchid-review': {'mode': 'primary', 'steps': 1, 'permission': {'*': 'deny'},
                'prompt': 'You are an independent read-only reviewer. Evaluate the supplied exact Git candidate and trusted evidence. Return only the requested JSON object. Do not call tools or request revisions from another agent.'},
        },
        'provider': {'deepseek': {'options': {'apiKey': capability, 'maxRetries': 0}}},
    }


def sandbox_command(source, scratch, config, bridge):
    for p in (source, scratch, config, bridge):
        if not Path(p).is_absolute() or Path(p).is_symlink():
            raise ValueError('opencode_absolute_nonsymlink_path_required')
    return [str(BWRAP), '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
            '--ro-bind', '/usr', '/usr', '--ro-bind', '/lib', '/lib', '--ro-bind', '/lib64', '/lib64',
            '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
            '--ro-bind', str(BINARY), '/opencode', '--ro-bind', str(CHILD), '/child.py',
            '--ro-bind', str(source), '/candidate', '--ro-bind', str(config), '/config.json',
            '--ro-bind', str(bridge), '/bridge.sock', '--bind', str(scratch), '/work',
            '--chdir', '/candidate', '/usr/bin/python3', '-I', '/child.py']


def verify_qualification(path):
    from datetime import datetime, UTC
    record = read_record(path)
    if (record.get('version') != 'opencode-review-offline-v1'
            or record.get('identity') != runtime_identity()
            or record.get('real_generation_calls') != 0
            or not record.get('checks') or not all(v is True for v in record['checks'].values())
            or datetime.now(UTC) >= datetime.fromisoformat(record['expires_at'])):
        raise ValueError('opencode_review_qualification_invalid')
    required = {'native_json', 'one_upstream', 'retry_denied', 'wrong_scope_denied',
                'source_readonly', 'home_masked', 'external_network_denied', 'private_tmp',
                'managed_completion', 'cancellation', 'timeout', 'no_redispatch'}
    if set(record['checks']) != required:
        raise ValueError('opencode_review_qualification_incomplete')
    from execution.process.managed import validate_completion
    if len(record.get('jobs', [])) != 5 or not record.get('evidence_files'):
        raise ValueError('opencode_review_qualification_evidence_missing')
    for filename, expected in record['evidence_files'].items():
        file = Path(filename)
        if file.is_symlink() or sha256(file.read_bytes()).hexdigest() != expected:
            raise ValueError('opencode_review_qualification_evidence_changed')
    for job in record['jobs']:
        validate_completion(Path(job['root']), operation_id=job['operation_id'],
            receipt_sha256=job['receipt_sha256'], snapshot_id=job['snapshot_id'],
            source_manifest_sha256=job['source_manifest_sha256'], require_success=False)
    return digest(record)
