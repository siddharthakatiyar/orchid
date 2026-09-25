"""Explicit managed local administrative observation, never provider readiness.

The reviewed fixed `login status` path may load owner configuration as data.
This exception does not extend to model execution or account-aware app-server.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import time

from execution.candidate import _directory_fd, read_trusted_file
from execution.process.managed import ManagedJob, digest, validate_completion, write_record
from .codex_account_preflight import inspect_account_mapping
from .codex_cli import CodexEngineConfig, build_codex_parent_environment
from .codex_status_wrapper import NATIVE_BINARY, NATIVE_SHA256, STATUSES, REASONS, selected_native as _selected_native

STATUS_POLICY = 'codex-0.153.4-fixed-login-status-owner-config-data-v1'
WRAPPER = Path(__file__).with_name('codex_status_wrapper.py').resolve()


def selected_native(selection=None):
    return (NATIVE_BINARY, NATIVE_SHA256) if selection is None else _selected_native(selection)


def status_request(home: Path, codex_home: Path, *, native_selection=None) -> tuple[dict, dict]:
    binary, _ = selected_native(native_selection)
    mapping = inspect_account_mapping(home, codex_home)
    structural_blockers = set(mapping['blockers']) - {
        'status_user_config_not_isolated', 'account_runtime_attribution_unqualified',
        'managed_normalized_account_status_unproven'}
    if (structural_blockers or mapping['bootstrap'].get('.env') != 'absent'
            or any('device' not in mapping['roots'].get(k, {})
                   for k in ('home', 'codex_home', 'tmp', 'tmp/arg0'))):
        raise ValueError('account_status_structural_preflight_failed')
    environment = build_codex_parent_environment(CodexEngineConfig(
        binary_path=binary, version_constraint=None, auth_kind='local_account',
        parent_home_path=home, parent_codex_home_path=codex_home), {'LC_ALL': 'C.UTF-8'})
    request = {'version': 1, 'environment': environment, 'roots': mapping['roots']}
    if native_selection is not None:
        request['native_selection'] = native_selection
    return request, mapping


def _validate_normalized(value: dict):
    if (set(value) != {'version', 'status', 'reason', 'native_exit_code', 'observed_at',
                       'remote_credentials_verified', 'generation_qualified'}
            or value['version'] != 1 or value['status'] not in STATUSES
            or value['reason'] not in REASONS or value['remote_credentials_verified'] is not False
            or value['generation_qualified'] is not False
            or (value['native_exit_code'] is not None and type(value['native_exit_code']) is not int)):
        raise ValueError('account_status_normalized_record_invalid')
    datetime.fromisoformat(value['observed_at'])
    pairs = {'local_account_label_observed': ('native_label_only', 0),
             'api_mode_observed': ('incompatible_api_mode', 0),
             'not_logged_in': ('native_not_logged_in', 1),
             'configuration_error': ('native_configuration_error', 1)}
    if value['status'] in pairs and (value['reason'], value['native_exit_code']) != pairs[value['status']]:
        raise ValueError('account_status_normalized_exit_mismatch')


def observe_account_status(*, authority: Path, home: Path, codex_home: Path,
                           operation_id: str, cancellation=None, native_selection=None) -> dict:
    """One fixed managed observation, with exclusive authority/no automatic retry."""
    if not authority.is_absolute():
        raise ValueError('account_status_authority_must_be_absolute')
    # New neutral working directory; no worker source or project configuration
    # is supplied. Owner configuration is data for this fixed admin operation.
    request, mapping = status_request(home, codex_home, native_selection=native_selection)
    if authority == codex_home or codex_home in authority.parents or authority == home:
        raise ValueError('account_status_authority_overlaps_account')
    parent_fd = _directory_fd(authority.parent)
    os.close(parent_fd)
    binary, native_hash = selected_native(native_selection)
    if (binary.is_symlink()
            or sha256(binary.read_bytes()).hexdigest() != native_hash):
        raise ValueError('account_status_binary_changed')
    authority.mkdir(mode=0o700)
    neutral = authority / 'neutral'; neutral.mkdir(mode=0o700)
    wrapper_sha = sha256(WRAPPER.read_bytes()).hexdigest()
    write_record(authority / 'structural.json', mapping)
    write_record(authority / 'request.json', request)
    write_record(authority / 'status-policy.json', {
        'policy': STATUS_POLICY, 'native_binary': str(binary), 'native_sha256': native_hash,
        'wrapper_path': str(WRAPPER), 'wrapper_sha256': wrapper_sha,
        'command': ['login', 'status'], 'raw_output_persistence': False,
        'remote_credentials_verified': False, 'generation_qualified': False})
    job = ManagedJob(authority / 'job')
    def before_release():
        current, _ = status_request(home, codex_home, native_selection=native_selection)
        if current != request or sha256(WRAPPER.read_bytes()).hexdigest() != wrapper_sha:
            raise ValueError('account_status_launch_binding_changed')
        if cancellation is not None and cancellation.cancelled:
            raise ValueError('account_status_cancelled_before_release')
    job.start(('/usr/bin/python3', '-I', '-S', str(WRAPPER)),
        operation_id=operation_id, environment=request['environment'], cwd=str(neutral),
        runtime_seconds=20, creation_mask='0077', stdin_path=authority / 'request.json',
        before_release=before_release)
    result = {'status': 'status_unavailable', 'reason': 'managed_observation_failed',
              'policy': STATUS_POLICY, 'remote_credentials_verified': False,
              'generation_qualified': False}
    try:
        while True:
            if cancellation is not None and cancellation.cancelled:
                receipt = job.cancel()
                result['reason'] = 'managed_cancelled'
                break
            observed, populated = job.observe()
            if not populated:
                receipt = job.wait()
                break
            if time.monotonic() >= job.deadline:
                receipt = job.cancel()
                result['reason'] = 'managed_deadline'
                break
            time.sleep(.02)
        result['receipt_sha256'] = digest(receipt)
        validate_completion(job.root, operation_id=operation_id,
                            receipt_sha256=digest(receipt))
        if cancellation is not None and cancellation.cancelled:
            raise ValueError('account_status_cancelled')
        current, _ = status_request(home, codex_home, native_selection=native_selection)
        if current != request or sha256(WRAPPER.read_bytes()).hexdigest() != wrapper_sha:
            raise ValueError('account_status_postflight_binding_changed')
        if read_trusted_file(job.root / 'stderr.log', 4096):
            raise ValueError('account_status_wrapper_stderr_nonempty')
        value = json.loads(read_trusted_file(job.root / 'stdout.log', 4096))
        _validate_normalized(value)
        result.update(value)
        result['managed_completion_verified'] = True
    except Exception:
        # Native output is never in these exceptions; still retain only a fixed
        # failure reason so future library diagnostics cannot enter this record.
        result['status'] = 'status_unavailable'
        result['managed_completion_verified'] = False
        if not (job.root / 'completion.json').exists():
            try: job.cancel()
            except Exception: pass
    if cancellation is not None and cancellation.cancelled:
        result.update(status='status_unavailable', reason='managed_cancelled', managed_completion_verified=False)
    write_record(authority / 'observation.json', result)
    return result
