"""Controller-created empty mount scaffolds, separate from source payload v1.

Only prepare() may create this opt-in layout. Records live outside worker write
scope and are checked through the existing immutable artifact mechanism.
"""
import os
import stat
from pathlib import Path

from config import canonical_json_bytes
from config.snapshot import sha256_hex
from execution.candidate import CandidateError, _directory_fd

PATHS = ('.agents', '.codex', '.git')
POLICY = 'candidate-empty-mount-scaffolds/v1'


def identity(info, *, timestamps=False):
    return {'device':info.st_dev,'inode':info.st_ino,'uid':info.st_uid,
            'gid':info.st_gid,'mode':stat.S_IMODE(info.st_mode),'type':stat.S_IFMT(info.st_mode),
            **({'mtime_ns':info.st_mtime_ns,'ctime_ns':info.st_ctime_ns} if timestamps else {})}


def create(inputs, source):
    """Called within fresh source preparation, never adopts preexisting entries."""
    descriptor = _directory_fd(Path(source.directory))
    try:
        root = identity(os.fstat(descriptor))
        entries = {}
        for name in PATHS:
            os.mkdir(name, 0o700, dir_fd=descriptor)  # exclusive; no exist_ok
            child = os.open(name, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW, dir_fd=descriptor)
            try:
                os.fsync(child)
                entries[name] = identity(os.fstat(child), timestamps=True)
            finally:
                os.close(child)
        os.fsync(descriptor)
        record = {'version':POLICY,'operation_id':source.operation_id,'source_sha256':source.sha256,
                  'source_directory':source.directory,'root':root,'entries':entries,
                  'permission_contract':'native_candidate_protected_metadata_read_only_v1'}
        inputs.persist(source.operation_id,'source-layout',record)
        return record
    finally:
        os.close(descriptor)


def load(inputs, source, *, required=False):
    key = inputs._artifact_id(source.operation_id,'source-layout')
    artifact = inputs.store.get_artifact(key)
    path = inputs.authority/'manifests'/f'{key}.json'
    if artifact is None:
        if required or os.path.lexists(path):
            raise CandidateError('candidate_layout_missing')
        return None
    value = artifact['payload']
    inputs.verify_record(source.operation_id,'source-layout',value)
    if (value['version'] != POLICY or value['operation_id'] != source.operation_id
            or value['source_sha256'] != source.sha256 or value['source_directory'] != source.directory
            or set(value['entries']) != set(PATHS)
            or value['permission_contract'] != 'native_candidate_protected_metadata_read_only_v1'):
        raise CandidateError('candidate_layout_binding_invalid')
    return value


def verify_directory(descriptor, expected):
    before = os.fstat(descriptor)
    if (identity(before, timestamps=True) != expected or not stat.S_ISDIR(before.st_mode)
            or before.st_uid != os.geteuid() or stat.S_IMODE(before.st_mode) != 0o700):
        raise CandidateError('candidate_scaffold_identity_changed')
    with os.scandir(descriptor) as entries:
        if next(entries, None) is not None:
            raise CandidateError('candidate_scaffold_not_empty')
    if identity(os.fstat(descriptor), timestamps=True) != expected:
        raise CandidateError('candidate_scaffold_identity_changed')


def sha(record):
    return sha256_hex(canonical_json_bytes(record))


def bind_native_proof(inputs, source, proof_path):
    """Explicit controller opt-in; preparation alone never qualifies native use."""
    from providers.codex_runtime_retirement import file_reference
    layout = load(inputs, source, required=True)
    record = {'layout_sha256':sha(layout),'proof':file_reference(proof_path)}
    verify_native_proof(record, layout)
    inputs.persist(source.operation_id,'source-layout-qualification',record)
    return record


def verify_native_proof(record, layout, *, current=True):
    import json
    from providers.codex_runtime_retirement import verify_reference
    from providers.codex_qualification import managed_proposal_code_binding
    from providers.codex_status_wrapper import NATIVE_BINARY, NATIVE_SHA256
    from execution.process.managed import read_record, validate_completion
    proof = json.loads(verify_reference(record['proof']))
    prepared = proof.get('prepared_temp') is True
    if prepared:
        from providers.codex_launch import REVIEWED_CODEX, REVIEWED_CODEX_SHA256, qualified_offline_native
        NATIVE_BINARY, NATIVE_SHA256 = REVIEWED_CODEX, REVIEWED_CODEX_SHA256
        if current:
            qualified_offline_native()
        if proof.get('native_binary') != str(NATIVE_BINARY) or proof.get('maintenance_only'):
            raise CandidateError('candidate_layout_native_selection_invalid')
    elif current:
        raise CandidateError('candidate_layout_historical_runtime')
    if (record['layout_sha256'] != sha(layout) or proof['version'] != 1
            or proof['native_sha256'] != NATIVE_SHA256 or proof['model_calls'] != 0
            or proof['provider_dispatches'] != 0 or proof['runtime_inventory']['findings']
            or proof['authority_scan']['findings'] or len(proof['commands']) != 2
            or (current and proof['code_binding'] != managed_proposal_code_binding())):
        raise CandidateError('candidate_layout_qualification_invalid')
    if current:
        from hashlib import sha256
        tool_root=Path(__file__).parents[2]/'tools'
        names = ('probe_candidate_scaffolds.py','probe_native_filesystem.py','probe_invocation_tmpdir.py')
        expected={name:sha256((tool_root/name).read_bytes()).hexdigest() for name in names}
        if proof['proof_tools'] != expected:
            raise CandidateError('candidate_layout_probe_tool_changed')
    filesystem=proof['filesystem_helper']
    job=Path(filesystem['managed_root']);intent=read_record(job/'intent.json')
    validate_completion(job,operation_id=intent['operation_id'],receipt_sha256=filesystem['completion_sha256'],
        snapshot_id=intent['snapshot_id'],source_manifest_sha256=intent['source_manifest_sha256'])
    if filesystem['command'] != [str(NATIVE_BINARY),'exec-server','--listen','stdio://','--strict-config']:
        raise CandidateError('candidate_layout_filesystem_command_invalid')
    operations=filesystem['events']['operations']
    expected_positive={'positive-write','positive-mkdir','positive-remove'}
    expected_denied={name+'/'+op for name in PATHS for op in ('write','mkdir','remove','replace')}
    if prepared:
        expected_positive |= {'positive-temp-'+n for n in ('write','read','mkdir','nested','copy','copy-read',
            'remove-direct','remove-copied','remove-nested/child','remove-nested')}
        expected_denied |= {'temp-boundary-'+str(i)+'/read' for i in range(7)}
    if (len(operations)!=len(expected_positive)+len(expected_denied) or {v['label'] for v in operations if v['allowed']} != expected_positive
            or {v['label'] for v in operations if not v['allowed']} != expected_denied
            or filesystem['events']['native_exit']!=0 or filesystem['events']['inference_calls']!=0
            or any(v['error_kind'] not in ('Permission denied','Read-only file system','Device or resource busy','Resource busy','Is a directory','File exists') for v in operations if not v['allowed'])):
        raise CandidateError('candidate_layout_filesystem_denials_invalid')
    from execution.candidate import read_trusted_file
    if json.loads(read_trusted_file(job/'stdout.log',65536)) != filesystem['events']:
        raise CandidateError('candidate_layout_filesystem_events_changed')
    for command in proof['commands']:
        root=Path(command['managed_root']);intent=read_record(root/'intent.json')
        validate_completion(root,operation_id=intent['operation_id'],receipt_sha256=command['completion_sha256'],
            snapshot_id=intent['snapshot_id'],source_manifest_sha256=intent['source_manifest_sha256'])
        if intent['launch']['command'][:3] != [str(NATIVE_BINARY),'sandbox','-C']:
            raise CandidateError('candidate_layout_native_command_invalid')
        events=command['events']
        expected={n+'/'+op for n in PATHS for op in ('file','mkdir','remove','rename','replace-file','replace-link','external-link','native-apply-patch')}
        if (events['native_edit_positive'] is not True or len(events['denials'])!=len(expected)
                or {v['operation'] for v in events['denials']} != expected
                or command['projected_directories'] != []
                or any(v.get('exit_code',1)==0 for v in events['denials'])):
            raise CandidateError('candidate_layout_native_denials_invalid')
        if current:
            readonly = {row.split()[4] for row in events['mounts'] if 'ro' in row.split()[5].split(',')}
            cwd = Path(intent['launch']['cwd'])
            if readonly != {str(cwd/name) for name in PATHS}:
                raise CandidateError('candidate_layout_readonly_mounts_missing')
            for denied in events['denials']:
                if denied['operation'].endswith('/native-apply-patch'):
                    name = denied['operation'].split('/')[0]
                    target = str(cwd/name/'config')
                    if (denied.get('exit_code') != 1 or denied.get('write_target') != target
                            or denied.get('read_only_mount') is not True
                            or denied.get('native_error') not in ('Failed to write file '+target, 'Failed to write file '+name+'/config')):
                        raise CandidateError('candidate_layout_native_write_rejection_unproven')
        from execution.candidate import read_trusted_file
        if json.loads(read_trusted_file(root/'stdout.log',65536)) != events:
            raise CandidateError('candidate_layout_native_events_changed')
    return proof


def verify_qualification(inputs, source, profile):
    layout=load(inputs,source)
    if layout is None:return
    artifact=inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'source-layout-qualification'))
    if artifact is None:raise CandidateError('candidate_layout_qualification_missing')
    value=artifact['payload'];inputs.verify_record(source.operation_id,'source-layout-qualification',value)
    proof=verify_native_proof(value,layout)
    if proof['policy_sha256'] != profile.policy_sha256:
        raise CandidateError('candidate_layout_permission_policy_changed')
