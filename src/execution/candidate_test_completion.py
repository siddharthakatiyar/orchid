"""Controller-owned postflight linkage for credential-free contained checks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat

from config import canonical_json_bytes
from config.snapshot import sha256_hex
from execution.candidate import CandidateError, _inventory, read_trusted_file
from execution.process import LocalProcessRunner, ProcessExecutionError, live_process_group_members
from providers.codex_smoke import inventory_codex_runtime, scan_smoke_artifacts


def completion_code_binding():
    root = Path(__file__).parents[1]
    names = ('execution/candidate_contained.py', 'execution/candidate_checks.py',
             'execution/candidate_test_completion.py', 'execution/process/runner.py')
    return {name: sha256_hex((root / name).read_bytes()) for name in names}


def retained_tree(root):
    """Bounded non-following metadata/hashes; the existing inventory decides safety."""
    entries, size = [], 0
    paths = [root]
    for parent, directories, files in os.walk(root, followlinks=False):
        paths.extend(Path(parent) / name for name in sorted(directories + files))
        if len(paths) > 1024:
            raise CandidateError('contained_inventory_bound_exceeded')
    for path in sorted(paths):
        info = path.lstat()
        item = {'path': str(path.relative_to(root)), 'mode': stat.S_IMODE(info.st_mode),
                'type': stat.S_IFMT(info.st_mode), 'uid': info.st_uid, 'gid': info.st_gid,
                'device': info.st_dev, 'inode': info.st_ino}
        if stat.S_ISLNK(info.st_mode):
            item['target'] = os.readlink(path)
        elif stat.S_ISREG(info.st_mode):
            size += info.st_size
            if size > 16 * 1024 * 1024:
                raise CandidateError('contained_inventory_bound_exceeded')
            item['sha256'] = sha256_hex(read_trusted_file(path, 4 * 1024 * 1024))
        entries.append(item)
    return entries


def scoped_postflight(inputs, view, intent):
    root = Path(intent['scope']['root'])
    expected_root = inputs.authority.parent / f'contained-{view.operation_id}-{intent["check_id"]}'
    if root != expected_root or root.is_symlink() or set(p.name for p in root.iterdir()) != {'home', 'codex', 'scratch', 'parent-tmp'}:
        raise CandidateError('contained_scope_partition_changed')
    info = root.lstat()
    if intent['scope']['identity'] != [info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)]:
        raise CandidateError('contained_scope_root_changed')
    scratch_info = (root / 'scratch').lstat()
    if not stat.S_ISDIR(scratch_info.st_mode) or scratch_info.st_uid != os.getuid() or scratch_info.st_mode & 0o077:
        raise CandidateError('contained_scratch_root_unsafe')
    native = Path(intent['native_binary'])
    inventories = {}
    for name in ('home', 'codex'):
        binding = intent['runtime_bindings'][name]
        if binding['root'] != str(root / name):
            raise CandidateError('contained_runtime_scope_changed')
        inventories[name] = inventory_codex_runtime(root / name, native, intent['native_sha256'], runtime_binding=binding)
    # Exact siblings are completely classified. No name-based recursive exclusions.
    scans = {'authority': scan_smoke_artifacts(inputs.authority),
             'scratch': scan_smoke_artifacts(root / 'scratch'),
             'parent_tmp': scan_smoke_artifacts(root / 'parent-tmp')}
    parent_tmp = root / 'parent-tmp'
    from providers.codex_permissions import _private_directory_identity
    mapping = intent['temp_mapping']
    worker = root/'scratch'/f'{view.operation_id}-{intent["check_id"]}'
    directories = (parent_tmp, root/'scratch', worker, *(worker/name for name in ('home','tmp','cache','config')))
    expected = [list(_private_directory_identity(p)) for p in directories]
    recorded = [list(item) for item in mapping['directories']]
    if (mapping['parent_tmp'] != str(parent_tmp) or mapping['worker_root'] != str(worker)
            or mapping['worker_tmp'] != str(worker/'tmp') or recorded != expected
            or mapping['canonical_sha256'] != intent['profile_sha256']
            or sha256_hex(json.dumps(mapping,sort_keys=True).encode()) != intent['temp_binding_sha256']):
        raise CandidateError('contained_temp_preparation_changed')
    if intent['parent_environment'].get('TMPDIR') != str(parent_tmp):
        raise CandidateError('contained_parent_tmp_changed')
    observed = _inventory(Path(view.directory), inputs.limits, inputs.git.object_format)
    unchanged = (observed[0] == view.files
                 and canonical_json_bytes(observed[3]) == canonical_json_bytes(intent['test_view_identity']))
    return {'runtime_inventories': inventories, 'artifact_scans': scans,
            'retained_runtime': {name: retained_tree(root / name) for name in ('home', 'codex')},
            'retained_scratch': retained_tree(root / 'scratch'),
            'retained_parent_tmp': retained_tree(parent_tmp), 'view_integrity': unchanged,
            'eligible': unchanged and not any(v['findings'] for v in inventories.values())
                        and not any(v['findings'] for v in scans.values())}


def load_stage(inputs, operation, stage):
    artifact = inputs.store.get_artifact(inputs._artifact_id(operation, stage))
    if artifact is None:
        raise CandidateError('contained_completion_missing')
    value = artifact['payload']
    inputs.verify_record(operation, stage, value)
    return value


def verify_contained_completion(inputs, view, check, observation, *, require_success=True):
    """Revalidate receipt and retained evidence, never infer success from exit zero."""
    try:
        intent = load_stage(inputs, view.operation_id, f'contained-intent-{check.check_id}')
        receipt = load_stage(inputs, view.operation_id, f'contained-result-{check.check_id}')
        if (observation.process_evidence_id != inputs._artifact_id(view.operation_id, f'contained-result-{check.check_id}')
                or observation.candidate_sha != view.candidate_sha or observation.view_sha256 != view.sha256
                or observation.check_sha256 != check.sha256
                or observation.completion_sha256 != sha256_hex(canonical_json_bytes(receipt))
                or receipt['intent_sha256'] != sha256_hex(canonical_json_bytes(intent))
                or intent['check_id'] != check.check_id
                or intent['code_binding'] != completion_code_binding()
                or any(intent[name] != expected or receipt[name] != expected for name, expected in (
                    ('candidate_sha', view.candidate_sha), ('view_sha256', view.sha256), ('check_sha256', check.sha256)))
                or intent['creation_mask'] != '0077'):
            return False
        from execution.candidate_checks import python_check_command
        # The exact final argv is already bound by the persisted test plan and intent.
        if intent['test_command'] != list(python_check_command(check)):
            return False
        process = receipt['process']
        run_id = f'{view.operation_id}-{check.check_id}'
        log_root = inputs.authority / 'candidate-tests' / run_id
        for key, name in (('stdout_path', 'stdout.log'), ('stderr_path', 'stderr.log'), ('metadata_path', 'process.json')):
            if process[key] != str(log_root / name):
                return False
        journal_bytes = read_trusted_file(log_root / 'process.json', 65536)
        journal = json.loads(journal_bytes)
        if (sha256_hex(journal_bytes) != receipt['journal_sha256']
                or journal['result'] != process or journal['control_plane_invocation_id'] != run_id
                or journal['selected_snapshot_id'] != view.sha256 or journal['creation_mask'] != '0077'
                or journal['command_sha256'] != LocalProcessRunner._command_sha256(tuple(intent['command']))
                or journal['cwd'] != view.directory or journal['timeout_seconds'] != 10
                or process['exit_code'] != observation.exit_code):
            return False
        for name in ('stdout', 'stderr'):
            if sha256_hex(read_trusted_file(log_root / f'{name}.log', 1048576)) != receipt[f'{name}_sha256']:
                return False
        behavioral_passed = (process['exit_code'] == 0 and read_trusted_file(log_root / 'stdout.log', 1048576)
                             .rstrip().endswith(f'orchid-check-completed:{check.sha256}'.encode()))
        if behavioral_passed != receipt['behavioral_passed'] or behavioral_passed != (observation.status == 'passed'):
            return False
        current = scoped_postflight(inputs, view, intent)
        previous = receipt['postflight']
        # Authority grows as later checks/receipts are appended; each scan must be
        # clean, while this check's runtime and scratch must remain exactly bound.
        for key in ('runtime_inventories', 'retained_runtime', 'retained_scratch', 'retained_parent_tmp', 'view_integrity'):
            if current[key] != previous[key]:
                return False
        complete = (previous['eligible'] is True
                and current['eligible'] is True and receipt['cleanup_ok'] is True
                and receipt['surviving_writers_observed'] is False
                and not receipt['launch_limitation'] and not receipt['log_limitations']
                and not live_process_group_members(journal['pgid']))
        return complete and (not require_success or (receipt['verification_eligible'] is True
                and process['state'] == 'succeeded' and observation.status == 'passed'))
    except (OSError, ValueError, KeyError, TypeError, ProcessExecutionError):
        return False
