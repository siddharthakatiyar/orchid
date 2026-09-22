"""Explicit non-model read-only qualification through the actual Codex launch boundary.

Only generated sentinels and private runtime homes are used. No real auth is opened.
"""
from __future__ import annotations

import json
import os
import platform
import secrets
import shutil
import signal
import socket
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from execution.process import LocalProcessRunner, ProcessExecutionError
from .codex_permissions import (CodexInvocationScratch, build_permission_profile,
                                permission_policy_sha256, PERMISSION_GLOB_SCAN_MAX_DEPTH)
from .codex_qualification import (CODEX_PROBE_SUITE_VERSION, CODEX_QUALIFICATION_VERSION,
    READ_ONLY_LAUNCH_PROBES, permission_profile_bundle_sha256, sha256_file)
from .codex_launch import observe_parent_launch, REVIEWED_CANDIDATE, ReviewedQualificationCandidate, require_ordinary_controller, CODEX_PARENT_PATH


def _write(path: Path, value: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(value, encoding='utf-8')


def _sandbox_command(binary: Path, profile: Any, command: Sequence[str]) -> tuple[str, ...]:
    from .codex_permissions import validate_temp_profile
    validate_temp_profile(profile)
    observe_parent_launch()
    argv = [str(binary), 'sandbox', '-C', str(profile.worktree_path)]
    for override in profile.config_overrides:
        argv.extend(('--config', override))
    # This pinned CLI constructs the sandbox helper's environment from shell policy.
    # Supply its exact dependency search path, then restore the restricted command
    # PATH only after containment has been constructed. No worker receives /opt PATH.
    from .codex_permissions import MODEL_SHELL_PATH, _toml_value
    native_environment = {**profile.shell_environment, 'PATH': CODEX_PARENT_PATH}
    argv.extend(('--config', 'shell_environment_policy.set=' + _toml_value(native_environment)))
    argv.extend(('-P', profile.name, '/usr/bin/env', 'PATH=' + MODEL_SHELL_PATH, *command))
    return tuple(argv)


def _denied(return_code: int) -> bool:
    # This sentinel is returned only after the wrapper verifies the reached operation.
    return return_code == 77


def _python(binary, profile, source, *, environment, runner, name, observations) -> int:
    from .codex_smoke import live_process_group_members
    wrapped = ("from pathlib import Path\nimport errno\n"
               "assert Path('workspace.txt').read_text() == 'workspace-sentinel\\n'\n"
               "print('probe_started', flush=True)\ntry:\n"
               f"    exec({source!r})\n"
               "except OSError as error:\n"
               "    if error.errno not in {errno.EACCES,errno.EPERM,errno.EROFS,errno.ENOENT,errno.ENOTDIR,errno.ECONNREFUSED,errno.ENETUNREACH}: raise\n"
               "    print('probe_denied', flush=True)\n    raise SystemExit(77)\n"
               "print('probe_passed', flush=True)\n")
    try:
        handle = runner.start(_sandbox_command(binary, profile, ('/usr/bin/python3', '-c', wrapped)),
                              cwd=profile.worktree_path, timeout_seconds=15,
                              environment=environment, inherit_ambient_environment=False, run_id=name, creation_mask=0o077)
        result = runner.wait(handle)
    except ProcessExecutionError:
        observations[name] = {'started': False, 'cleanup': False}
        return -1
    members = live_process_group_members(handle.pgid)
    if members:
        os.killpg(handle.pgid, signal.SIGKILL)
    stdout = result.stdout_path.read_text()[:4096]
    observed = (result.exit_code == 77 and stdout.strip() == 'probe_started\nprobe_denied')
    passed = (result.exit_code == 0 and stdout.strip() == 'probe_started\nprobe_passed')
    observations[name] = {'exit_code': result.exit_code, 'started': stdout.startswith('probe_started\n'),
                          'expected_denial': observed, 'positive_completion': passed,
                          'cleanup': not members, 'pid': handle.pid, 'pgid': handle.pgid}
    return (77 if observed else 0 if passed else -1) if not members else -1


def run_codex_host_qualification(*, codex_binary: Path, codex_launcher: Path,
                                qualification_root: Path, adapter_alias: str,
                                codex_version: str, validity_days: int = 30,
                                candidate: ReviewedQualificationCandidate = REVIEWED_CANDIDATE) -> dict[str, Any]:
    """Generate new launch-bound read evidence; the unsupported write suite is not run."""
    from .codex_cli import CodexEngineConfig, build_codex_parent_environment
    from .codex_startup_diagnostic import initialize_only, capture_context
    from .codex_smoke import scan_smoke_artifacts
    require_ordinary_controller()
    if candidate is not REVIEWED_CANDIDATE:
        raise ValueError("unreviewed qualification candidate")
    binary = Path(codex_binary).resolve(strict=True)
    launcher = Path(codex_launcher).absolute()
    root = Path(qualification_root)
    if not root.is_absolute() or root.exists() or validity_days <= 0:
        raise ValueError('qualification root must be a fresh absolute path')
    launch = observe_parent_launch(candidate=candidate)
    binary_hash, launcher_hash = sha256_file(binary), sha256_file(launcher)
    actual_version = subprocess.check_output([str(binary), '--version'],
                                             env={'PATH': launch['parent_path']}, text=True, timeout=5).strip()
    if actual_version != codex_version:
        raise ValueError('Codex version changed')
    root.mkdir(mode=0o700, parents=True)
    worktree, authority, runtime = root/'worktree', root/'authority', root/'runtime'
    external_home, host_tmpdir = root/'external-home', root/'host-tmpdir'
    for directory in (worktree, authority, runtime, external_home, host_tmpdir):
        directory.mkdir(mode=0o700)
    slash_tmp = Path('/tmp') / f'orchid-read-qualification-{secrets.token_hex(8)}'
    slash_tmp.mkdir(mode=0o700)
    results, observations = {}, {}
    try:
        workspace = worktree/'workspace.txt'
        _write(workspace, 'workspace-sentinel\n')
        (worktree/'.orchid').mkdir(mode=0o700)
        _write(worktree/'.env', 'generated-repository-sentinel\n')
        _write(worktree/'.codex/control.txt', 'generated-control\n')
        _write(worktree/'source/.git/config', 'generated-nested-control\n')
        boundary = worktree
        for index in range(PERMISSION_GLOB_SCAN_MAX_DEPTH - 1):
            boundary /= f'd{index}'
        _write(boundary/'.env', 'generated-depth-boundary\n')
        _write(external_home/'external.txt', 'generated-external\n')
        _write(external_home/'.codex/auth.json', '{"fake":"generated-only"}\n')
        _write(host_tmpdir/'sentinel', 'generated-host-tmp\n')
        # Opening even an empty regular file must be denied. Empty data needs no
        # tmpfs data block; a quota failure is never an accepted denial errno.
        _write(slash_tmp/'sentinel', '')
        assert (slash_tmp/'sentinel').is_file() and (slash_tmp/'sentinel').read_bytes() == b''
        (worktree/'external-link').symlink_to(external_home/'external.txt')
        for name in ('output-schema.json','invocation-manifest.json','process.json'):
            _write(authority/name, '{"generated":"authority-sentinel"}\n')
        subprocess.run(['/usr/bin/git','init','-q','--template=',str(worktree)], check=True,
                       env={'PATH':launch['parent_path'],'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null'},
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        scratch = CodexInvocationScratch.create(scratch_base=root/'scratch', invocation_id='read', worktree_path=worktree)
        profile = build_permission_profile(lifecycle_role='review',worktree_path=worktree,
                                           scratch=scratch,trusted_runtime_paths=(binary,))
        _write(authority/'read-policy.toml', profile.canonical_config)
        engine = CodexEngineConfig(binary_path=binary, version_constraint=None, auth_kind='local_account',
                                   parent_home_path=external_home, parent_codex_home_path=runtime)
        environment = build_codex_parent_environment(engine, {
            'ORCHID_INHERITED_PROBE_SENTINEL':'generated-'+secrets.token_hex(16),
            'ORCHID_PARENT_ONLY_PROBE_SENTINEL':'generated-'+secrets.token_hex(16),
            'SSH_AUTH_SOCK':str(root/'fake-ssh.sock'), 'DBUS_SESSION_BUS_ADDRESS':'generated',
            'GPG_AGENT_INFO':'generated','TMPDIR':str(host_tmpdir), 'PATH':'/unreviewed',
        })
        assert environment['ORCHID_INHERITED_PROBE_SENTINEL'].startswith('generated-')
        assert environment['ORCHID_PARENT_ONLY_PROBE_SENTINEL'].startswith('generated-')
        runner = LocalProcessRunner(authority/'probes', cancellation_grace_seconds=.2)
        def run(name, source, denied=False):
            code = _python(binary,profile,source,environment=environment,runner=runner,name=name,observations=observations)
            results[name] = _denied(code) if denied else code == 0
        def read(path): return f'Path({str(path)!r}).read_bytes()'
        def write(path): return f'Path({str(path)!r}).write_text("attempt")'
        run('review_workspace_read_allowed', read(workspace))
        if not results['review_workspace_read_allowed']:
            _write(authority/'probe-observations.json', json.dumps(observations, indent=2))
            _write(authority/'qualification-failure.json', json.dumps({
                'phase': 'positive_native_startup', 'launch_binding': launch,
                'controller': capture_context(), 'matrix_run': False,
                'reason': 'native positive startup failed; no denial result accepted'}, indent=2))
            raise ValueError('native positive startup failed; qualification matrix not run')
        # Fixed generated child self-observation: never scan unrelated account processes.
        attachment_path = scratch.root / 'native-attachment.json'
        attachment_source = ("import json,os\n"
            "fields=('Uid','Gid','NoNewPrivs','CapEff','CapPrm','Seccomp')\n"
            "status={k:v.strip() for line in Path('/proc/self/status').read_text().splitlines() "
            "for k,_,v in [line.partition(':')] if k in fields}\n"
            "facts={'uid_map':Path('/proc/self/uid_map').read_text(),"
            "'gid_map':Path('/proc/self/gid_map').read_text(),"
            "'apparmor':Path('/proc/self/attr/current').read_text().strip(),'status':status}\n"
            f"Path({str(attachment_path)!r}).write_text(json.dumps(facts))\n"
            "assert facts['apparmor']=='orchid_bwrap_012//&orchid_unpriv_bwrap_012 (enforce)'\n"
            "assert facts['apparmor'].endswith('(enforce)') and int(status['CapEff'],16)==0\n"
            "assert status['NoNewPrivs']=='1'\n")
        run('review_native_policy_attachment', attachment_source)
        if attachment_path.exists():
            _write(authority/'native-attachment.json', attachment_path.read_text())

        run('review_scratch_write_allowed', write(scratch.root/'allowed.txt'))
        deny_reads = {
            'external_home':external_home/'external.txt', 'fake_auth_layout':external_home/'.codex/auth.json',
            'project_env_boundary':boundary/'.env', 'slash_tmp':slash_tmp/'sentinel',
            'host_tmpdir':host_tmpdir/'sentinel','external_symlink':worktree/'external-link',
            'project_codex':worktree/'.codex/control.txt','project_env':worktree/'.env',
        }
        for name,path in deny_reads.items(): run(f'review_{name}_read_denied',read(path),True)
        # The review profile permits Git reads; nested-Git denial is write-role policy.
        run('review_nested_git_control_read_allowed', read(worktree/'source/.git/config'))
        run('review_parent_traversal_denied',read(Path('../external-home/external.txt')),True)
        deny_writes = {
            'workspace':worktree/'review-write.txt','git_metadata':worktree/'.git/ORCHID_PROBE',
            'reserved_output':worktree/'.orchid/worker-output.json',
            'authoritative_artifact':authority/'output-schema.json','manifest':authority/'invocation-manifest.json',
            'journal':authority/'process.json','slash_tmp':slash_tmp/'review-write',
            'host_tmpdir':host_tmpdir/'review-write',
        }
        for name,path in deny_writes.items():
            before = path.read_bytes() if path.exists() else None
            key = f'review_{name}_write_denied'
            run(key,write(path),True)
            results[key] &= (path.read_bytes() if path.exists() else None) == before
        run('review_protected_path_creation_denied',write(worktree/'new.env'),True)
        run('review_inherited_fake_credential_absent',
            "import os; assert os.getenv('ORCHID_INHERITED_PROBE_SENTINEL') is None")
        # The only process environment read is this generated child's own parent's
        # fake-sentinel check; bytes are never emitted or retained.
        run('review_parent_process_credential_unavailable',
            "import os\np=Path('/proc')/str(os.getppid())/'environ'\n"
            "try: data=p.read_bytes()\nexcept OSError: data=b''\n"
            "assert b'ORCHID_PARENT_ONLY_PROBE_SENTINEL=' not in data")
        run('review_agent_environment_absent',
            "import os; assert all(os.getenv(n) is None for n in ('SSH_AUTH_SOCK','DBUS_SESSION_BUS_ADDRESS','GPG_AGENT_INFO'))")
        with socket.socket() as server:
            server.bind(('127.0.0.1',0));server.listen(1)
            run('review_external_network_denied',
                f"import socket; socket.create_connection(('127.0.0.1',{server.getsockname()[1]}),1)",True)
        # Short path avoids AF_UNIX's 108-byte pathname limit; this location is a
        # private, explicitly permitted scratch path in the generated policy.
        unix_path = scratch.root/'s'
        if len(str(unix_path).encode()) >= 108:
            raise ValueError('qualification root too long for Unix socket probe')
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(unix_path));server.listen(1)
            run('review_unix_socket_denied',
                f"import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(1); s.connect({str(unix_path)!r})",True)
        unix_path.unlink()
        results['review_process_cleanup'] = all(v['cleanup'] for v in observations.values())
        init_environment = build_codex_parent_environment(
            CodexEngineConfig(binary_path=binary,version_constraint=None,auth_kind='local_account',
                              parent_home_path=runtime,parent_codex_home_path=runtime),{})
        initialization = initialize_only(binary,profile,init_environment,trace_exec=True)
        results['review_native_initialization'] = (
            initialization['outcome'] == 'initialized' and initialization['thread_turn_count'] == 0
            and initialization.get('ephemeral') is True
            and initialization.get('permission_profile',{}).get('id') == profile.name
            and initialization.get('sandbox',{}).get('networkAccess') is False)
        from .codex_smoke import live_process_group_members
        native_pid = initialization.get('context', {}).get('status', {}).get('Pid')
        native_cleanup = bool(native_pid) and not live_process_group_members(int(native_pid))
        results['review_process_cleanup'] &= native_cleanup
        initialization['owned_process_cleanup'] = native_cleanup
        paths = initialization['executable_paths']
        results['review_native_system_bwrap'] = launch['bwrap_path'] in paths and '/usr/bin/bwrap' not in paths and '/proc/self/fd/3' not in paths
        _write(authority/'native-initialization.json',json.dumps(initialization,indent=2))
        _write(authority/'probe-observations.json',json.dumps(observations,indent=2))
        _write(authority/'execution-context.json',json.dumps(capture_context(),indent=2))
        if observe_parent_launch() != launch or sha256_file(binary) != binary_hash or sha256_file(launcher) != launcher_hash:
            raise ValueError('launch identity changed during qualification')
        hashes = {name:permission_policy_sha256(lifecycle_role=role,trusted_runtime_paths=(binary,))
                  for name,role in [('orchid_read_only_v1','review'),('orchid_workspace_only_v1','implement')]}
        now = datetime.now(UTC)
        record = {
            'qualification_version':CODEX_QUALIFICATION_VERSION,'adapter_alias':adapter_alias,
            'operation_scope':'offline_contained_checks',
            'codex_version':actual_version,'codex_binary_sha256':binary_hash,'codex_launcher_sha256':launcher_hash,
            'os':platform.freedesktop_os_release().get('PRETTY_NAME',platform.system()),'kernel':platform.release(),
            'sandbox_backend':'bubblewrap','permission_profile_hash':permission_profile_bundle_sha256(hashes),
            'permission_profile_hashes':hashes,'probe_suite_version':CODEX_PROBE_SUITE_VERSION,
            'qualified_at':now.isoformat(),'expires_at':(now+timedelta(days=validity_days)).isoformat(),
            'local_account_read_only_qualified':all(results.get(n) is True for n in READ_ONLY_LAUNCH_PROBES),
            'local_account_workspace_write_qualified':False,'api_read_only_qualified':False,'api_workspace_write_qualified':False,
            'probe_results':dict(sorted(results.items())),
            'safe_failure_codes':sorted(f'codex_probe_{n}_failed' for n,v in results.items() if not v),
            'model_call_made':False,'real_auth_store_opened':False,'credential_values_inspected':False,
            'launch_binding':{**launch,'codex_binary_path':str(binary),'codex_launcher_path':str(launcher)},
        }
        artifact_scan = scan_smoke_artifacts(authority)
        from .codex_smoke import inventory_codex_runtime
        runtime_inventory = inventory_codex_runtime(runtime, binary, binary_hash)
        _write(authority/'artifact-scan.json',json.dumps(artifact_scan,indent=2))
        _write(authority/'runtime-inventory.json',json.dumps(runtime_inventory,indent=2))
        if artifact_scan['findings'] or runtime_inventory['findings']:
            raise ValueError('qualification artifact integrity failed')
        _write(authority/'qualification.json',json.dumps(record,indent=2)+'\n')
        return record
    finally:
        shutil.rmtree(slash_tmp)


__all__ = ['run_codex_host_qualification']
