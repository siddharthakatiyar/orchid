"""B4.2 explicit managed native sandbox proofs. No generation entry point.

Only generated paths receive denial reads. Native output is classified in bounded
memory; only closed diagnostic categories enter retained managed streams.
"""
import argparse
from contextlib import contextmanager, nullcontext
import socket
import fcntl
from hashlib import sha256
import json
import os
from providers.codex_launch import CODEX_PARENT_PATH, observe_parent_launch, REVIEWED_OFFLINE_CANDIDATE
from pathlib import Path
import resource
import time
import pwd

from execution.candidate_demo import prepare_candidate_fixture
from execution.process.managed import digest, write_record
from execution.process.managed_transport import ManagedProcessRunner
from execution.process.runner import ProcessJournalContext
from providers.codex_account_runtime import prepare_account_runtime, AccountRuntimeObserver, verify_historical
from providers.codex_account_status import observe_account_status
from providers.codex_host_qualification import _sandbox_command
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_smoke import scan_smoke_artifacts
from providers.codex_status_wrapper import NATIVE_BINARY, NATIVE_SHA256



@contextmanager
def socket_positive_control(path):
    """A real reachable endpoint; absence/refusal cannot satisfy socket denial."""
    if len(str(path).encode()) >= 108:
        raise ValueError('account_probe_socket_path_too_long')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        try:
            server.listen(1)
            server.settimeout(2)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(str(path))
                peer, _ = server.accept()
                peer.close()
            yield
        finally:
            path.unlink()


def run_case(root, home, account, status, *, denied=(), before_cleanup=False, native_identity=None, extra_protected_roots=(), unmounted_controls=()):
    from providers.codex_launch import qualified_offline_native
    binary, native_hash = qualified_offline_native() if native_identity is None else native_identity
    inputs, source = prepare_candidate_fixture(root, operation_id=root.name)
    parent_tmp = None if native_identity is not None else root/'parent-tmp'
    if parent_tmp is not None: parent_tmp.mkdir(mode=0o700)
    scratch = CodexInvocationScratch.create(scratch_base=root / 'scratch',
        invocation_id=source.operation_id, worktree_path=Path(source.directory),
        parent_tmp=parent_tmp,protected_roots=(home,account,inputs.authority,status,*extra_protected_roots))
    binding = prepare_account_runtime(home=home, account=account, native=binary,
        native_sha256=native_hash, status_authority=status, operation_id=source.operation_id,
        snapshot_id=source.sha256, source_sha256=source.sha256, source=source.directory,
        scratch=root / 'scratch', authority=inputs.authority,parent_tmp=parent_tmp)
    inputs.persist(source.operation_id, 'native-runtime-binding', binding)
    observer = AccountRuntimeObserver(binding, lambda name, value: inputs.persist(source.operation_id, name, value))
    gate = scratch.root / 'gate'
    success = scratch.root / 'passed'
    profile = build_candidate_profile(source=source, scratch=scratch, runtime_paths=(binary,))
    if denied:
        sentinel=inputs.authority/'generated-sentinel';sentinel.write_text('generated authority')
        denied=(*denied,sentinel)
    code = 'import errno,os,time,stat,socket\nfrom pathlib import Path\n'
    entered = scratch.root / 'entered'
    code += f'Path({str(entered)!r}).write_text("entered")\n'
    code += "p=Path('greeting.py');text=p.read_text();mode=stat.S_IMODE(p.stat().st_mode)\n"
    code += f"gate=Path({str(gate)!r});deadline=time.monotonic()+20\nwhile not gate.exists():\n assert time.monotonic()<deadline\n time.sleep(.02)\n"
    for path in denied:
        code += f"try: Path({str(path)!r}).read_bytes()\nexcept OSError as e: assert e.errno in (errno.EACCES,errno.EPERM)\nelse: raise AssertionError('protected read')\n"
    # These generated host files must remain unprojected, not permission-denial
    # positives. ENOENT is recorded separately from the existing EACCES controls.
    for path in unmounted_controls:
        assert Path(path).read_bytes() == b'generated host isolation sentinel\n'
        code += f"try: Path({str(path)!r}).read_bytes()\nexcept OSError as e: assert e.errno == errno.ENOENT\nelse: raise AssertionError('host file projected')\n"
    socket_path = scratch.root / 's'
    if denied:
        manager_path = Path(f'/run/user/{os.getuid()}/bus')
        assert manager_path.is_socket(), 'manager endpoint positive control missing'
        code += f"assert Path({str(socket_path)!r}).is_socket()\n"
        code += f"sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)\ntry: sock.connect({str(socket_path)!r})\nexcept OSError as e: assert e.errno in (errno.EACCES,errno.EPERM)\nelse: raise AssertionError('generated socket connect allowed')\nfinally: sock.close()\n"
        # Namespace absence is separate from permission-denial evidence above.
        code += f"manager=Path({str(manager_path)!r}); visible=manager.exists()\nsock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)\ntry: sock.connect(str(manager))\nexcept OSError as e: assert e.errno in ((errno.EACCES,errno.EPERM) + (() if visible else (errno.ENOENT,)))\nelse: raise AssertionError('manager socket connect allowed')\nfinally: sock.close()\n"
    code += "p.write_text(text+'\\n# bounded native edit\\n');assert stat.S_IMODE(p.stat().st_mode)==mode\n"
    code += f"Path({str(success)!r}).write_text('passed')\n"
    command = _sandbox_command(binary, profile, ('/usr/bin/python3', '-I', '-S', '-c', code))
    wrapper = inputs.authority / 'fixed-native-probe.py'
    diagnostic_module = Path(__file__).with_name('probe_native_diagnostics.py').resolve()
    wrapper.write_text('import importlib.util,json,sys,resource\n'
        + 'resource.setrlimit(resource.RLIMIT_CORE,(0,0))\n'
        + f'spec=importlib.util.spec_from_file_location("fixed_diagnostic",{str(diagnostic_module)!r})\n'
        + 'module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)\n'
        + f'result=module.capture({command!r})\n'
        + 'print(json.dumps(result),flush=True)\n'
        + 'sys.exit(0 if result["category"]=="native_completed" else 1)\n')
    wrapper.chmod(0o600)
    prompt = inputs.authority / 'stdin'; prompt.write_bytes(b''); prompt.chmod(0o600)
    def observe(job, observed, populated):
        observer(job, observed, populated)
        if observer.observed and not gate.exists():
            write_record(gate, {'release': True})
    def complete(receipt, path):
        inputs.persist(source.operation_id, 'managed-job-completion', {'receipt_sha256': digest(receipt)})
        if before_cleanup:
            # Only this generated invocation's attributed unlocked helper.
            helper = Path(next(iter(observer.observed)))
            for child in helper.iterdir(): child.unlink()
            helper.rmdir()
        # Preserve the earlier attribution boundary before finalization updates it.
        write_record(inputs.authority / 'probe-diagnostic.json', {
            'native_read_rule_present': profile.filesystem.get(str(binary)) == 'read',
            'native_under_explicit_deny': any(Path(key) in binary.parents or Path(key) == binary
                for key, access in profile.filesystem.items() if key.startswith('/') and access == 'deny'),
            'root_deny': profile.filesystem.get(':root') == 'deny',
            'fixed_entrypoint_reached': entered.exists(),
            'fixed_command_completed': success.exists(),
            'attributed_helpers': len(observer.observed),
            'attribution_diagnostic': observer.diagnostic,
            'managed_outcome': receipt['outcome']})
        observer.finalize(receipt, path)
    runner = ManagedProcessRunner(inputs.authority / 'jobs', source_manifest_sha256=source.sha256,
        on_intent=lambda intent, path: inputs.persist(source.operation_id, 'managed-job-intent',
            {'root': str(path), 'intent_sha256': digest(intent)}),
        on_completion=complete, on_observation=observe)
    context = ProcessJournalContext(control_plane_invocation_id=source.operation_id, selected_snapshot_id=source.sha256)
    with socket_positive_control(socket_path) if denied else nullcontext():
        handle = runner.start(('/usr/bin/python3', '-I', '-S', str(wrapper)), cwd=Path(source.directory),
            timeout_seconds=40, environment={'HOME':str(home),'CODEX_HOME':str(account),'PATH':CODEX_PARENT_PATH,'LC_ALL':'C.UTF-8',**({'TMPDIR':str(parent_tmp)} if parent_tmp is not None else {})},
            inherit_ambient_environment=False, run_id=source.operation_id, stdin_path=prompt, journal_context=context)
        try:
            while runner.poll(handle) is None: time.sleep(.02)
            receipt = verify_historical(inputs, source, binding)
            assert success.read_text() == 'passed'
            scan = scan_smoke_artifacts(inputs.authority)
            assert not scan['findings'], scan
            result = {'status':'runtime_bound', 'runtime_receipt_sha256':digest(receipt),
                      'helpers':[v['inventory']['helper']['path'] for v in receipt['observations']],
                      'managed_completion_sha256':receipt['completion_sha256'], 'authority_scan':scan,
                      'generated_denial_count':len(denied), 'unmounted_host_control_count':len(unmounted_controls), 'model_calls':0,'api_calls':0}
        except (OSError, ValueError) as error:
            if not before_cleanup: raise
            assert inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-receipt')) is None
            result = {'status':'runtime_inventory_unavailable','accepted':False,'model_calls':0,'api_calls':0}
        finally:
            if not (handle.job.root / 'completion.json').exists(): runner.cancel(handle)
            runner.release_reference()
    write_record(inputs.authority / 'account-proof.json', result)
    return result, (inputs, source, binding)


def run(root, real=False):
    observe_parent_launch()
    root.mkdir(mode=0o700)
    if real:
        home=Path(pwd.getpwuid(os.getuid()).pw_dir);account=home/'.codex'
        status=home/'.local/state/orchid/p2b2-b41-20260909/existing-account-status'
        result,_=run_case(root/'real-native',home,account,status,native_identity=(NATIVE_BINARY,NATIVE_SHA256))
    else:
        home=root/'home';home.mkdir(mode=0o700);account=home/'.codex';account.mkdir(mode=0o700)
        (account/'tmp').mkdir(mode=0o700);shared=account/'tmp/arg0';shared.mkdir(mode=0o700)
        (account/'auth.json').write_text('{"generated_fake_auth":true}')
        (account/'unrelated').write_text('generated')
        # Harmless configuration entries remain data; no session/tool discovery.
        from tools.probe_safe_account_status import fixture_toml
        import shlex
        args=['/usr/bin/touch',str(root/'unexpected-command')]
        config={'notify':args,
            'model_provider':'generated_provider',
            'model_providers':{'generated_provider':{'name':'generated','base_url':'http://127.0.0.1:1',
                'wire_api':'responses','auth':{'command':args[0],'args':args[1:]}}},
            'mcp_servers':{'generated_sentinel':{'command':args[0],'args':args[1:],'enabled':True}},
            'hooks':{name:[{'hooks':[{'type':'command','command':shlex.join(args)}]}]
                     for name in ('SessionStart','SessionEnd','Stop','PreToolUse')},
            'plugins':{'generated_nonexistent':{'enabled':True}}}
        (account/'config.toml').write_text('\n'.join(f'{key}={fixture_toml(value)}' for key,value in config.items())+'\n')
        status=root/'status';assert observe_account_status(authority=status,home=home,codex_home=account,
            operation_id='b42-generated-status',native_selection=REVIEWED_OFFLINE_CANDIDATE.value)['status']=='local_account_label_observed'
        sibling=shared/'codex-arg0SIBLING';sibling.mkdir(mode=0o700)
        lock=(sibling/'.lock').open('w');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        original=(sibling.stat().st_ino,(sibling/'.lock').stat().st_ino)
        denied=(account/'auth.json',account/'unrelated',sibling/'.lock',root/'status/observation.json')
        first,history=run_case(root/'generated-one',home,account,status,denied=denied)
        second,_=run_case(root/'generated-two',home,account,status,denied=denied)
        assert first['helpers'] != second['helpers']
        assert not Path(first['helpers'][0]).exists() # native subsequent bootstrap cleanup
        verify_historical(*history)
        failed,_=run_case(root/'cleanup-before',home,account,status,denied=denied,before_cleanup=True)
        assert original==(sibling.stat().st_ino,(sibling/'.lock').stat().st_ino)
        assert not (root/'unexpected-command').exists()
        lock.close()
        result={'first':first,'second':second,'cleanup_before':failed,
            'cleanup_after_receipt':'historical_verification_passed','concurrent_sibling':'preserved_not_adopted',
            'model_calls':0,'api_calls':0}
    write_record(root/'result.json',result)
    print(json.dumps(result))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('root',type=Path);parser.add_argument('--real',action='store_true')
    args=parser.parse_args();run(args.root,args.real)
