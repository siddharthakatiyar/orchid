"""Invocation-local evidence over persistent account metadata; no account walk.

Live checks stop at the exact native-held helper. Historical verification uses
immutable authority records and never reopens temporary account helper paths.
"""
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from itertools import islice

from execution.candidate import read_trusted_file, _directory_fd
from execution.process.managed import digest, read_record, validate_completion, validate_identity, stdin_binding
from execution.process.runner import LocalProcessRunner
from .codex_account_preflight import _directory
from .codex_account_status import status_request, STATUS_POLICY, WRAPPER, _validate_normalized
from .codex_launch import observe_parent_launch
from .codex_status_wrapper import NATIVE_BINARY, NATIVE_SHA256, selected_native
from .codex_smoke import CODEX_RUNTIME_POLICY, codex_runtime_policy_sha256, approved_codex_runtime_reference

ACCOUNT_MODE = 'persistent_account_v1'
FRESH_MODE = 'fresh_private_v1'
STATUS_MAX_AGE_SECONDS = 86400
MAX_NATIVE_PROCESSES = 16
MAX_DESCRIPTORS = 64
MAX_HELPERS = 4


def _record(path):
    return json.loads(read_trusted_file(Path(path), 65536))


def _file(path):
    data = read_trusted_file(Path(path), 65536)
    return {'path': str(path), 'sha256': sha256(data).hexdigest()}


def _binary(path, expected):
    path = Path(path)
    # Hash only the explicitly approved executable, never authentication files.
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
            or info.st_mode & 0o022 or not os.access(path, os.X_OK)
            or sha256(path.read_bytes()).hexdigest() != expected):
        raise ValueError('account_runtime_executable_changed')


def validate_status(authority, home, account, *, now=None):
    """Reuse B4.1 normalized observation with its exact managed and policy links."""
    authority = Path(authority)
    saved = _record(authority / 'request.json')
    selection = saved.get('native_selection')
    native, native_hash = selected_native(selection)
    request, _ = status_request(Path(home), Path(account), native_selection=selection)
    policy = _record(authority / 'status-policy.json')
    observation = _record(authority / 'observation.json')
    normalized = _record(authority / 'job/stdout.log')
    _validate_normalized(normalized)
    if (saved != request or policy['policy'] != STATUS_POLICY
            or policy['wrapper_path'] != str(WRAPPER)
            or policy['wrapper_sha256'] != sha256(WRAPPER.read_bytes()).hexdigest()
            or policy['native_binary'] != str(native) or policy['native_sha256'] != native_hash
            or policy['command'] != ['login', 'status'] or policy['raw_output_persistence'] is not False
            or normalized['status'] != 'local_account_label_observed'
            or any(observation.get(k) != v for k, v in normalized.items())
            or observation.get('managed_completion_verified') is not True
            or observation.get('policy') != STATUS_POLICY
            or read_trusted_file(authority / 'job/stderr.log', 4096)):
        raise ValueError('account_runtime_status_invalid')
    age = ((now or datetime.now(UTC)) - datetime.fromisoformat(normalized['observed_at'])).total_seconds()
    if not 0 <= age < STATUS_MAX_AGE_SECONDS:
        raise ValueError('account_runtime_status_stale')
    intent = read_record(authority / 'job/intent.json')
    if (intent['launch']['environment'] != request['environment']
            or intent['launch']['command'] != ['/usr/bin/python3', '-I', '-S', str(WRAPPER)]
            or intent['launch']['creation_mask'] != '0077'
            or intent['launch']['stdin'] != stdin_binding(authority / 'request.json')):
        raise ValueError('account_runtime_status_launch_invalid')
    receipt = validate_completion(authority / 'job', operation_id=intent['operation_id'],
        receipt_sha256=observation['receipt_sha256'])
    return {'authority': str(authority), 'normalized': normalized,
            'receipt_sha256': digest(receipt),
            'files': [_file(authority / name) for name in
                      ('request.json', 'status-policy.json', 'observation.json', 'job/stdout.log', 'job/stderr.log')],
            'native_binary': policy['native_binary'], 'native_sha256': policy['native_sha256']}


def prepare_account_runtime(*, home, account, native, native_sha256, status_authority,
                            operation_id, snapshot_id, source_sha256, source, scratch, authority,
                            retirement_evidence=None, parent_tmp=None):
    request, mapping = status_request(Path(home), Path(account))
    status = validate_status(status_authority, home, account)
    if status['native_binary'] != str(native) or status['native_sha256'] != native_sha256:
        raise ValueError('account_runtime_status_native_mismatch')
    _binary(native, native_sha256)
    roots = [Path(p) for p in (source, scratch, authority)]
    if any(a == b or a in b.parents or b in a.parents for i, a in enumerate(roots) for b in roots[i+1:]):
        raise ValueError('account_runtime_topology_overlap')
    if any(p == Path(home) or p == Path(account) or Path(account) in p.parents or p in Path(account).parents for p in roots):
        raise ValueError('account_runtime_topology_overlap')
    retirement = {}
    if retirement_evidence is not None:
        from .codex_runtime_retirement import qualify
        retirement['retirement_policy'] = qualify(retirement_evidence, native=native, native_sha256=native_sha256)
    if parent_tmp is not None:
        from .codex_permissions import _private_directory_identity
        identity = _private_directory_identity(Path(parent_tmp))
        if any(Path(parent_tmp) == p or Path(parent_tmp) in p.parents or p in Path(parent_tmp).parents
               for p in (*roots, Path(home), Path(account))):
            raise ValueError('account_parent_tmp_overlap')
        retirement['parent_tmp_identity'] = list(identity)
    return {**retirement, 'mode': ACCOUNT_MODE, 'root': str(account), 'home': str(home),
            'roots': request['roots'], 'bootstrap': mapping['bootstrap'],
            'pinned_binary': str(native), 'pinned_sha256': native_sha256,
            'policy_sha256': codex_runtime_policy_sha256(), 'parent_launch': observe_parent_launch(),
            'status': status, 'creation_mask': '0077',
            'operation_id': operation_id, 'snapshot_id': snapshot_id, 'source_sha256': source_sha256,
            'topology': dict(zip(('source', 'scratch', 'authority'), map(str, roots)))}


def validate_live(binding):
    if 'retirement_policy' in binding:
        from .codex_runtime_retirement import validate_policy
        validate_policy(binding['retirement_policy'], current=True)
    if binding['mode'] != ACCOUNT_MODE or binding['creation_mask'] != '0077':
        raise ValueError('account_runtime_mode_invalid')
    request, mapping = status_request(Path(binding['home']), Path(binding['root']))
    if request['roots'] != binding['roots'] or mapping['bootstrap'] != binding['bootstrap']:
        raise ValueError('account_runtime_roots_changed')
    if validate_status(binding['status']['authority'], binding['home'], binding['root']) != binding['status']:
        raise ValueError('account_runtime_status_changed')
    _binary(binding['pinned_binary'], binding['pinned_sha256'])
    if observe_parent_launch() != binding['parent_launch']:
        raise ValueError('account_runtime_launch_changed')


def validate_job_binding(binding, intent):
    launch = intent['launch']
    environment = launch['environment']
    allowed_environment = {'HOME', 'CODEX_HOME', 'PATH', 'LC_ALL'}
    if 'parent_tmp_identity' in binding:
        from .codex_permissions import _private_directory_identity
        expected = binding['parent_tmp_identity']
        if (environment.get('TMPDIR') != expected[0]
                or list(_private_directory_identity(Path(expected[0]))) != expected):
            raise ValueError('account_runtime_parent_tmp_changed')
        allowed_environment.add('TMPDIR')
    if (intent['operation_id'] != binding['operation_id']
            or intent['snapshot_id'] != binding['snapshot_id']
            or intent['source_manifest_sha256'] != binding['source_sha256']
            or launch['creation_mask'] != '0077'
            or launch['cwd'] != binding['topology']['source']
            or environment.get('HOME') != binding['home']
            or environment.get('CODEX_HOME') != binding['root']
            or environment.get('PATH') != binding['parent_launch']['parent_path']
            or set(environment) - allowed_environment):
        raise ValueError('account_runtime_managed_launch_mismatch')


def _metadata(path, info=None):
    info = Path(path).lstat() if info is None else info
    return {'path': str(path), 'device': info.st_dev, 'inode': info.st_ino,
            'uid': info.st_uid, 'gid': info.st_gid, 'mode': stat.S_IMODE(info.st_mode),
            'type': stat.S_IFMT(info.st_mode), 'size': info.st_size,
            'mtime_ns': info.st_mtime_ns, 'ctime_ns': info.st_ctime_ns}


def inventory_helper(binding, helper):
    """Exactly five bounded children; account/shared-parent listings are forbidden."""
    shared = Path(binding['root']) / 'tmp/arg0'
    helper = Path(helper)
    if helper.parent != shared or not re.fullmatch(r'codex-arg0[A-Za-z0-9]+', helper.name):
        raise ValueError('account_runtime_helper_path_invalid')
    for name, expected in binding['roots'].items():
        if _directory(Path(expected['path'])) != expected:
            raise ValueError('account_runtime_roots_changed')
    _binary(binding['pinned_binary'], binding['pinned_sha256'])
    descriptor = _directory_fd(helper)
    try:
        directory = _metadata(helper, os.fstat(descriptor))
        if directory['type'] != stat.S_IFDIR or directory['mode'] != 0o700 or directory['uid'] != os.geteuid():
            raise ValueError('account_runtime_helper_unsafe')
        with os.scandir(descriptor) as entries:
            names = [entry.name for entry in islice(entries, 7)]
        if set(names) != {'.lock', *CODEX_RUNTIME_POLICY['aliases']} or len(names) != 5:
            raise ValueError('account_runtime_inventory_incomplete')
        lock_info = os.stat('.lock', dir_fd=descriptor, follow_symlinks=False)
        lock = _metadata(helper / '.lock', lock_info)
        if (lock['type'] != stat.S_IFREG or lock['mode'] != 0o600
                or lock['uid'] != os.geteuid() or lock['size'] != 0 or lock_info.st_nlink != 1):
            raise ValueError('account_runtime_lock_unsafe')
        references = []
        for alias in CODEX_RUNTIME_POLICY['aliases']:
            path = helper / alias
            info = _metadata(path, os.stat(alias, dir_fd=descriptor, follow_symlinks=False))
            if info['type'] != stat.S_IFLNK:
                raise ValueError('account_runtime_reference_invalid')
            target = os.readlink(alias, dir_fd=descriptor)
            if not approved_codex_runtime_reference(relative=path.relative_to(binding['root']).as_posix(),
                    target=target, uid=info['uid'], safe_parents=True, pinned_binary=Path(binding['pinned_binary'])):
                raise ValueError('account_runtime_reference_invalid')
            references.append({**info, 'target': target, 'target_recursively_scanned': False})
        if (_metadata(helper) != directory
                or _metadata(helper / '.lock', os.stat('.lock', dir_fd=descriptor, follow_symlinks=False)) != lock):
            raise ValueError('account_runtime_inventory_changed')
        for expected in binding['roots'].values():
            if _directory(Path(expected['path'])) != expected:
                raise ValueError('account_runtime_roots_changed')
        return {'helper': directory, 'lock': lock, 'references': references, 'findings': []}
    finally:
        os.close(descriptor)



class AccountRuntimeObserver:
    """Called only by the existing managed poll loop; bounded metadata work per call.

    Direct native targets and direct native children of an owned wrapper are
    supported. No process tree discovery or account-wide helper discovery occurs.
    """
    def __init__(self, binding, persist, *, inputs=None, source=None):
        self.binding = binding
        self.inputs, self.source = inputs, source
        self.persist = persist
        self.observed = {}
        self.failure = None
        self.stage = "attribution"
        self.current_helper = None
        self.diagnostic = None
        self.verified_completion = None
        self.native_terminal_verified = False

    def __call__(self, job, observed, populated):
        if self.failure or not populated:
            return
        self.stage = "attribution"
        try:
            validate_identity(job.intent, job.identity, observed)
            validate_job_binding(self.binding, job.intent)
            if "retirement_policy" in self.binding:
                self._check_retirement_live(job)
            root_pid = job.identity['pid']
            if LocalProcessRunner._process_start_ticks(root_pid) != job.identity['process_start_ticks']:
                # Whole-job child draining cannot establish a new native owner.
                return
            with Path(f'/proc/{root_pid}/task/{root_pid}/children').open() as stream:
                child_text = stream.read(257)
            if len(child_text) > 256:
                raise ValueError('account_runtime_process_bound_exceeded')
            children = child_text.split()
            if len(children) >= MAX_NATIVE_PROCESSES:
                raise ValueError('account_runtime_process_bound_exceeded')
            for pid in [root_pid, *map(int, children)]:
                proc = Path(f'/proc/{pid}')
                try:
                    if os.readlink(proc / 'exe') != self.binding['pinned_binary']:
                        continue
                    start = LocalProcessRunner._process_start_ticks(pid)
                    if (not start or proc.stat().st_uid != os.geteuid()
                            or (proc / 'cgroup').read_text() != '0::' + job.identity['cgroup'] + '\n'):
                        raise ValueError('account_runtime_native_identity_invalid')
                    with os.scandir(proc / 'fd') as entries:
                        fds = [entry.name for entry in islice(entries, MAX_DESCRIPTORS + 1)]
                    if len(fds) > MAX_DESCRIPTORS:
                        raise ValueError('account_runtime_descriptor_bound_exceeded')
                    for fd in fds:
                        try:
                            target = Path(os.readlink(proc / 'fd' / fd))
                        except FileNotFoundError:
                            continue
                        if target.name != '.lock' or target.parent.parent != Path(self.binding['root']) / 'tmp/arg0':
                            continue
                        # Only this explicitly relevant descriptor's lock metadata.
                        with (proc / 'fdinfo' / fd).open() as stream:
                            info = stream.read(4097)
                        if len(info) > 4096:
                            raise ValueError('account_runtime_lock_evidence_oversized')
                        self.current_helper = str(target.parent)
                        inventory = inventory_helper(self.binding, target.parent)
                        lock = inventory['lock']
                        opened = (proc / 'fd' / fd).stat()
                        token = f'{os.major(lock["device"]):02x}:{os.minor(lock["device"]):02x}:{lock["inode"]}'
                        pattern = r'lock:\s+\d+: FLOCK\s+ADVISORY\s+WRITE\s+' + str(pid) + r'\s+' + re.escape(token) + r'\s+0 EOF'
                        lines = [line for line in info.splitlines() if re.fullmatch(pattern, line)]
                        if (len(lines) != 1 or (opened.st_dev, opened.st_ino) != (lock['device'], lock['inode'])
                                or LocalProcessRunner._process_start_ticks(pid) != start
                                or os.readlink(proc / 'exe') != self.binding['pinned_binary']
                                or (proc / 'cgroup').read_text() != '0::' + job.identity['cgroup'] + '\n'):
                            raise ValueError('account_runtime_lock_owner_invalid')
                        key = str(target.parent)
                        value = {'pid': pid, 'start_ticks': start, 'cgroup': job.identity['cgroup'],
                                 'native_executable': self.binding['pinned_binary'], 'fd': fd,
                                 'lock_owner': lines[0], 'inventory': inventory,
                                 'managed_identity_sha256': digest(job.identity),
                                 'managed_intent_sha256': digest(job.intent), 'binding_sha256': digest(self.binding)}
                        if key in self.observed:
                            if self.observed[key] != value:
                                raise ValueError('account_runtime_attribution_changed')
                        else:
                            if len(self.observed) >= MAX_HELPERS:
                                raise ValueError('account_runtime_helper_bound_exceeded')
                            self.persist('account-runtime-observation-' + str(len(self.observed)), value)
                            self.observed[key] = value
                except FileNotFoundError:
                    # Fast exit never grants attribution. Existing observations
                    # still require their exact terminal inventory later.
                    continue
        except (OSError, ValueError, KeyError) as error:
            self.failure = 'runtime_attribution_unavailable'
            self.diagnostic = self._diagnostic(error, self.failure)

    def _check_retirement_live(self, job):
        # Observed early disappearance cannot be hidden by later native success.
        for value in self.observed.values():
            helper = Path(value['inventory']['helper']['path'])
            try:
                metadata = _metadata(helper)
                if metadata != value['inventory']['helper']:
                    self.stage = 'live_helper_identity'
                    self.current_helper = str(helper)
                    raise ValueError('account_runtime_helper_changed')
            except FileNotFoundError:
                pid = value['pid']
                if LocalProcessRunner._process_start_ticks(pid) == value['start_ticks']:
                    from .codex_runtime_retirement import native_terminal
                    self.stage = 'active_helper_disappearance'
                    self.current_helper = str(helper)
                    native_terminal(self.inputs, self.source, job.root, transport_required=False)

    def _diagnostic(self, error, code):
        # No raw exception messages or arbitrary paths: only stable categories
        # and the exact helper already reached through native lock attribution.
        relative = None
        if self.current_helper is not None:
            path = Path(self.current_helper)
            if path.parent == Path(self.binding['root']) / 'tmp/arg0' and re.fullmatch(r'codex-arg0[A-Za-z0-9]+', path.name):
                relative = 'tmp/arg0/' + path.name
        return {'version': 1, 'stage': self.stage, 'failure_code': code,
                'exception_type': type(error).__name__ if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',type(error).__name__) else 'validation_error',
                'errno': error.errno if isinstance(error, OSError) and isinstance(error.errno, int) else None,
                'relative_helper': relative,
                'helper_identity': {k:v for k,v in self.observed.get(self.current_helper, {}).get('inventory', {}).get('helper', {}).items() if k != 'path'},
                'managed_completion_verified': self.verified_completion is not None,
                'managed_outcome': self.verified_completion.get('outcome') if self.verified_completion else None,
                'native_turn_verified': self.native_terminal_verified}

    def finalize(self, receipt, root):
        self.stage = "managed_completion"
        try:
            verified = validate_completion(Path(root), operation_id=self.binding['operation_id'],
                receipt_sha256=digest(receipt), snapshot_id=self.binding['snapshot_id'],
                source_manifest_sha256=self.binding['source_sha256'], require_success=False)
            self.verified_completion = verified
            if verified['outcome'] != 'succeeded':
                # Preserve known cancellation/timeout transport dispositions;
                # neither may publish a successful account runtime receipt.
                self.persist('account-runtime-disposition', {
                    'disposition': 'runtime_inventory_unavailable',
                    'reason': 'managed_' + verified['outcome'],
                    'diagnostic': self._diagnostic(ValueError(), 'managed_unsuccessful'),
                    'binding_sha256': digest(self.binding),
                    'operation_id': self.binding['operation_id'],
                    'managed_completion_sha256': digest(verified),
                    'attributed_helpers': len(self.observed), 'accepted': False})
                return None
            if 'retirement_policy' in self.binding:
                return self._finalize_retirement(verified, root)
            return self._finalize(receipt, root)
        except (OSError, ValueError, RuntimeError) as error:
            self.persist('account-runtime-disposition', {
                'disposition': 'runtime_inventory_unavailable',
                'diagnostic': self.diagnostic or self._diagnostic(error, {
                    'managed_completion':'managed_completion_invalid',
                    'retirement_policy':'retirement_qualification_unavailable',
                    'native_terminal':'native_terminal_unverified',
                    'live_binding':'runtime_live_binding_invalid',
                    'durable_observation':'runtime_durable_observation_invalid',
                    'final_helper_inventory':'runtime_terminal_inventory_unavailable'
                }.get(self.stage,'runtime_verification_failed')),
                'binding_sha256': digest(self.binding),
                'operation_id': self.binding['operation_id'],
                'managed_completion_sha256': digest(receipt),
                'attributed_helpers': len(self.observed), 'accepted': False})
            raise

    def _finalize_retirement(self, verified, root):
        from .codex_runtime_retirement import native_terminal, validate_policy, POLICY
        binding = self.binding
        if self.inputs is None or self.source is None:
            raise ValueError('retirement_durable_context_missing')
        if self.failure or not self.observed:
            raise ValueError(self.failure or 'runtime_attribution_unavailable')
        self.stage = 'retirement_policy'
        validate_policy(binding['retirement_policy'], current=True)
        validate_job_binding(binding, read_record(Path(root)/'intent.json'))
        self.stage = 'native_terminal'
        terminal = native_terminal(self.inputs, self.source, root)
        self.native_terminal_verified = True
        self.stage = 'live_binding'
        validate_live(binding)
        helpers = []
        for index,value in enumerate(self.observed.values()):
            self.stage = 'durable_observation'
            self.inputs.verify_record(self.source.operation_id, 'account-runtime-observation-'+str(index), value)
            if (value['binding_sha256'] != digest(binding)
                    or value['managed_intent_sha256'] != verified['intent_sha256']
                    or value['managed_identity_sha256'] != verified['identity_sha256']):
                raise ValueError('account_runtime_invocation_mismatch')
            self.stage = 'final_helper_inventory'
            self.current_helper = value['inventory']['helper']['path']
            try:
                current = inventory_helper(binding, self.current_helper)
            except FileNotFoundError:
                # Only total absence of this exact child is eligible. Missing lock
                # or alias inside a surviving helper never becomes retirement.
                try:
                    Path(self.current_helper).lstat()
                except FileNotFoundError:
                    helpers.append({'disposition':'retired',
                        'observed_inventory_sha256':digest(value['inventory']),
                        'terminal_observation':'exact_path_absent_after_verified_whole_job_completion'})
                else:
                    raise ValueError('retirement_partial_inventory')
            else:
                if current != value['inventory']:
                    raise ValueError('runtime_inventory_unavailable')
                helpers.append({'disposition':'retained','inventory':current})
        validate_live(binding)
        result = {'version':2,'policy':POLICY,'mode':ACCOUNT_MODE,
            'disposition':'complete_with_qualified_retirement' if any(h['disposition']=='retired' for h in helpers) else 'complete_retained',
            'binding_sha256':digest(binding),'operation_id':binding['operation_id'],
            'snapshot_id':binding['snapshot_id'],'source_sha256':binding['source_sha256'],
            'managed_root':str(root),'completion_sha256':digest(verified),
            'observations':list(self.observed.values()),'terminal_helpers':helpers,
            'native_terminal':terminal,'findings':[],
            'terminal_requirement':'bound_live_inventory_then_qualified_native_shutdown_or_exact_retained_inventory'}
        self.persist('account-runtime-receipt',result)
        return result

    def _finalize(self, receipt, root):
        binding = self.binding
        validate_job_binding(binding, read_record(Path(root) / 'intent.json'))
        verified = validate_completion(Path(root), operation_id=binding['operation_id'],
            receipt_sha256=digest(receipt), snapshot_id=binding['snapshot_id'],
            source_manifest_sha256=binding['source_sha256'])
        if self.failure or not self.observed:
            raise ValueError(self.failure or 'runtime_attribution_unavailable')
        self.stage = "live_binding"
        validate_live(binding)
        inventories = []
        for value in self.observed.values():
            self.stage = 'final_helper_inventory'
            self.current_helper = value['inventory']['helper']['path']
            current = inventory_helper(binding, value['inventory']['helper']['path'])
            if current != value['inventory']:
                raise ValueError('runtime_inventory_unavailable')
            if (value['managed_intent_sha256'] != verified['intent_sha256']
                    or value['managed_identity_sha256'] != verified['identity_sha256']):
                raise ValueError('account_runtime_invocation_mismatch')
            inventories.append(current)
        result = {'version': 1, 'mode': ACCOUNT_MODE, 'disposition': 'complete',
                  'binding_sha256': digest(binding), 'operation_id': binding['operation_id'],
                  'snapshot_id': binding['snapshot_id'], 'source_sha256': binding['source_sha256'],
                  'managed_root': str(root), 'completion_sha256': digest(verified),
                  'observations': list(self.observed.values()), 'inventories': inventories,
                  'findings': [], 'terminal_requirement': 'exact_helper_present_and_unchanged_after_whole_job_completion'}
        self.persist('account-runtime-receipt', result)
        return result


def verify_historical(inputs, source, binding):
    """Integrity/binding verification, deliberately no live account path access."""
    inputs.verify_source(source)
    def record(name):
        artifact = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, name))
        if artifact is None:
            raise ValueError('account_runtime_evidence_missing')
        value = artifact['payload']
        inputs.verify_record(source.operation_id, name, value)
        return value
    if inputs.store.get_artifact(inputs._artifact_id(source.operation_id, 'account-runtime-disposition')) is not None:
        raise ValueError('account_runtime_failed_disposition')
    if record('native-runtime-binding') != binding or binding['mode'] != ACCOUNT_MODE:
        raise ValueError('account_runtime_binding_invalid')
    receipt = record('account-runtime-receipt')
    managed = record('managed-job-intent')
    completion = record('managed-job-completion')
    if receipt.get('version') == 2:
        return _verify_retirement_historical(inputs, source, binding, receipt, managed, completion, record)
    if 'retirement_policy' in binding:
        raise ValueError('retirement_receipt_required')
    if (receipt['version'] != 1 or receipt['mode'] != ACCOUNT_MODE
            or receipt['binding_sha256'] != digest(binding) or receipt['operation_id'] != source.operation_id
            or receipt['snapshot_id'] != binding['snapshot_id'] or receipt['source_sha256'] != source.sha256
            or receipt['disposition'] != 'complete' or receipt['findings']
            or receipt['managed_root'] != managed['root']
            or receipt['completion_sha256'] != completion['receipt_sha256']
            or not 1 <= len(receipt['observations']) <= MAX_HELPERS
            or len(receipt['inventories']) != len(receipt['observations'])
            or len({v['helper']['path'] for v in receipt['inventories']}) != len(receipt['inventories'])
            or receipt['terminal_requirement'] != 'exact_helper_present_and_unchanged_after_whole_job_completion'):
        raise ValueError('account_runtime_receipt_invalid')
    validate_job_binding(binding, read_record(Path(managed['root']) / 'intent.json'))
    verified = validate_completion(Path(managed['root']), operation_id=source.operation_id,
        receipt_sha256=receipt['completion_sha256'], snapshot_id=binding['snapshot_id'],
        source_manifest_sha256=source.sha256)
    if verified['intent_sha256'] != managed['intent_sha256']:
        raise ValueError('account_runtime_managed_link_invalid')
    for index, value in enumerate(receipt['observations']):
        if (record('account-runtime-observation-' + str(index)) != value
                or value['binding_sha256'] != digest(binding)
                or value['managed_intent_sha256'] != verified['intent_sha256']
                or value['managed_identity_sha256'] != verified['identity_sha256']
                or value['cgroup'] != verified['identity']['cgroup']
                or value['inventory'] != receipt['inventories'][index] or value['inventory']['findings']):
            raise ValueError('account_runtime_observation_invalid')
    return receipt


def _verify_retirement_historical(inputs, source, binding, receipt, managed, completion, record):
    from .codex_runtime_retirement import POLICY, validate_policy, native_terminal
    if 'retirement_policy' not in binding:
        raise ValueError('retirement_policy_missing')
    validate_policy(binding['retirement_policy'])
    if (receipt['policy'] != POLICY or receipt['mode'] != ACCOUNT_MODE
            or receipt['binding_sha256'] != digest(binding) or receipt['operation_id'] != source.operation_id
            or receipt['snapshot_id'] != binding['snapshot_id'] or receipt['source_sha256'] != source.sha256
            or receipt['findings'] or receipt['managed_root'] != managed['root']
            or receipt['completion_sha256'] != completion['receipt_sha256']
            or not 1 <= len(receipt['observations']) <= MAX_HELPERS
            or len(receipt['terminal_helpers']) != len(receipt['observations'])
            or len({v['inventory']['helper']['path'] for v in receipt['observations']}) != len(receipt['observations'])
            or receipt['terminal_requirement'] != 'bound_live_inventory_then_qualified_native_shutdown_or_exact_retained_inventory'):
        raise ValueError('retirement_receipt_invalid')
    root=Path(managed['root'])
    validate_job_binding(binding, read_record(root/'intent.json'))
    verified=validate_completion(root,operation_id=source.operation_id,receipt_sha256=receipt['completion_sha256'],
        snapshot_id=binding['snapshot_id'],source_manifest_sha256=source.sha256)
    if verified['intent_sha256'] != managed['intent_sha256']:
        raise ValueError('account_runtime_managed_link_invalid')
    if native_terminal(inputs,source,root) != receipt['native_terminal']:
        raise ValueError('retirement_native_evidence_changed')
    retired=False
    for index,(value,terminal) in enumerate(zip(receipt['observations'],receipt['terminal_helpers'])):
        if (record('account-runtime-observation-'+str(index)) != value
                or value['binding_sha256'] != digest(binding)
                or value['managed_intent_sha256'] != verified['intent_sha256']
                or value['managed_identity_sha256'] != verified['identity_sha256']
                or value['cgroup'] != verified['identity']['cgroup'] or value['inventory']['findings']):
            raise ValueError('account_runtime_observation_invalid')
        if terminal['disposition']=='retired':
            retired=True
            expected={'disposition':'retired','observed_inventory_sha256':digest(value['inventory']),
                'terminal_observation':'exact_path_absent_after_verified_whole_job_completion'}
        else:
            expected={'disposition':'retained','inventory':value['inventory']}
        if terminal != expected:raise ValueError('retirement_terminal_helper_invalid')
    expected='complete_with_qualified_retirement' if retired else 'complete_retained'
    if receipt['disposition'] != expected:raise ValueError('retirement_disposition_invalid')
    return receipt
