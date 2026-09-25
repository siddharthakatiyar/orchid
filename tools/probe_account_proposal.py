"""Complete account-aware offline proposal; generator/session/usage are simulated.

Native sandbox performs the edits, followed by real capture/admission/finalizer
and existing qualified contained checks. No native generation command is run.
"""
import argparse
from dataclasses import asdict, replace
from providers.codex_launch import CURRENT_OFFLINE_QUALIFICATION, CODEX_PARENT_PATH
from pathlib import Path
import json

from execution.candidate_contained import QualifiedFixtureRunner
from execution.candidate_proposal import run_candidate_proposal
from execution.process.managed import write_record
from providers.codex_host_qualification import _sandbox_command
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile
from providers.codex_status_wrapper import NATIVE_BINARY
from providers.proposal import verify_proposal_link
from supervisor.demo import UPDATED_IMPLEMENTATION, UPDATED_TEST
from tests.providers.test_candidate_proposal import prepared, CHECKS
from tools.probe_managed_proposal import fixture_evidence


def run(root, transport_evidence, generated, case='good', *, layout_proof=None, retirement_proof=None,
        prepared_operation=None):
    from providers.codex_launch import qualified_offline_native
    native, _ = qualified_offline_native()
    account = generated / 'home/.codex'
    operation = prepared_operation or prepared(root, None, mode='terminal-cancel' if case=='terminal-cancel' else 'good', qualify=False, timeout=90, managed=True, native_binary=native,
        account_runtime=(generated/'home',account,generated/'status'),
        mount_scaffolds=layout_proof is not None, runtime_retirement_evidence=retirement_proof)
    if layout_proof is not None:
        from execution.candidate_layout import bind_native_proof
        bind_native_proof(operation.request.inputs, operation.request.source, layout_proof)
    adapter = operation.adapter
    inputs, source = operation.request.inputs, operation.request.source
    # Render the exact future scratch paths without precreating invocation scratch.
    scratch = CodexInvocationScratch.create(scratch_base=adapter.engine_config.scratch_base_path,
        invocation_id=source.operation_id, worktree_path=Path(source.directory),
        parent_tmp=adapter.engine_config.parent_tmp_path,
        protected_roots=(adapter.engine_config.parent_home_path, inputs.authority))
    profile = build_candidate_profile(source=source,scratch=scratch,runtime_paths=(native,))
    gate = scratch.root/'runtime-observed'
    code = 'from pathlib import Path\nimport time,stat\n'
    code += f'gate=Path({str(gate)!r});deadline=time.monotonic()+25\nwhile not gate.exists():\n assert time.monotonic()<deadline\n time.sleep(.02)\n'
    implementation, tests = UPDATED_IMPLEMENTATION, UPDATED_TEST
    if case=='weakened':
        implementation = 'def greet(name: str) -> str:\n    return "Hello, " + name.strip() + "!"\n'
        tests = 'import unittest\nclass Weakened(unittest.TestCase):\n    def test_no_behavior(self):\n        self.assertTrue(True)\n'
    for name, data in (('greeting.py',implementation),('test_greeting.py',tests)):
        code += f'p=Path({name!r});mode=stat.S_IMODE(p.stat().st_mode);p.write_text({data!r});assert stat.S_IMODE(p.stat().st_mode)==mode\n'
    command = _sandbox_command(native,profile,('/usr/bin/python3','-I','-S','-c',code))
    scratch.cleanup()
    original = adapter.engine_config.binary_path.read_text()
    old = "Path('greeting.py').write_text(implementation)\nPath('test_greeting.py').write_text(tests)"
    new = ('import resource\nresource.setrlimit(resource.RLIMIT_CORE,(0,0))\n'
        +f'assert subprocess.run({command!r},stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True,timeout=35,env={{"HOME":os.environ["HOME"],"CODEX_HOME":os.environ["CODEX_HOME"],"PATH":{CODEX_PARENT_PATH!r},"LC_ALL":"C.UTF-8","TMPDIR":os.environ["TMPDIR"]}}).returncode==0')
    assert old in original
    if retirement_proof is not None and case != 'no-native':
        from tools.probe_native_retirement import initialization_command, initialization_driver
        retirement_gate = inputs.authority/'retirement-observed.json'
        driver = initialization_driver(initialization_command(profile,binary=native),Path(source.directory),retirement_gate)
        prefix, suffix = driver.split('p.stdin.close()',1)
        prefix = '\n'.join(line for line in prefix.splitlines() if not line.startswith('print(json.dumps('))+'\n'
        suffix = '\n'.join(line for line in suffix.splitlines() if not line.startswith('print(json.dumps('))+'\n'
        new += '\n'+prefix
        original += '\np.stdin.close()\n'+suffix
    adapter.engine_config.binary_path.write_text(original if case == 'no-native' else original.replace(old,new))
    observer=adapter.process_runner.on_observation
    def observe(job, facts, populated):
        observer(job,facts,populated)
        if observer.observed and not gate.exists(): write_record(gate,{'release':True})
        if retirement_proof is not None and len(observer.observed)==2 and not retirement_gate.exists():
            write_record(retirement_gate,{'observation_count':2})
    adapter.process_runner.on_observation=observe
    if case == 'cleanup-before':
        original_completion = adapter.process_runner.on_completion
        def complete(receipt, path):
            from execution.process.managed import validate_completion, digest
            validate_completion(path,operation_id=source.operation_id,receipt_sha256=digest(receipt),
                snapshot_id=operation.request.snapshot.snapshot_id,source_manifest_sha256=source.sha256)
            for name in observer.observed:
                helper=Path(name)
                assert helper.parent == account/'tmp/arg0'
                for item in helper.iterdir(): item.unlink()
                helper.rmdir()
            original_completion(receipt,path)
        adapter.process_runner.on_completion=complete
    evidence,decision=fixture_evidence(operation,transport_evidence)
    assert decision.status=='ready',decision
    qualification=CURRENT_OFFLINE_QUALIFICATION.resolve()
    native_evidence=json.loads(qualification.read_text())
    checks=QualifiedFixtureRunner(inputs,qualification_path=qualification,binary=native,
        launcher=Path(native_evidence['launch_binding']['codex_launcher_path']))
    if case == 'missing-receipt':
        from contracts import CancellationToken
        outcome=operation.gateway.invoke_proposal(operation.request,CancellationToken(),
            selected_target=operation.prepared.selected_target,child_environment=operation.prepared.child_environment)
        assert outcome.raw.adapter_status.value == 'completed',outcome.raw
        receipt_path=Path(inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-receipt'))['path'])
        receipt_path.rename(receipt_path.with_suffix('.removed'))
        try:
            inputs.capture(source,outcome.process,claimed_changes=outcome.proposal.files_changed)
        except (OSError,ValueError):
            result={'status':'capture_rejected_missing_runtime_receipt','outcome':outcome}
        else: raise AssertionError('capture accepted missing runtime receipt')
    elif case == 'terminal-cancel':
        from concurrent.futures import ThreadPoolExecutor
        from contracts import CancellationToken
        import time
        token=CancellationToken()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(run_candidate_proposal,operation,checks=CHECKS,check_runner=checks,cancellation=token)
            while not future.done():
                handle=adapter.process_runner.handle
                if handle is not None and handle.stdout_path.exists() and b'turn.completed' in handle.stdout_path.read_bytes():
                    token.cancel()
                time.sleep(.01)
            result=future.result()
        assert result['outcome'].raw.adapter_status.value=='cancelled',result['outcome'].raw
        assert inputs.store.get_artifact(inputs._artifact_id(source.operation_id,'account-runtime-receipt')) is None
    else:
        result=run_candidate_proposal(operation,checks=CHECKS,check_runner=checks)
    summary={'case':case,'status':result['status'],'raw_status':result['outcome'].raw.adapter_status.value,
        'reason':result['outcome'].raw.safe_error_code,'model_calls':0,'api_calls':0,
        'generator_session_usage':'deterministic_fixture_simulations','edits':'native_contained',
        'checkpoint_c':False,'scaffold_layout_enabled':layout_proof is not None,
        'native_retirement_enabled':retirement_proof is not None}
    if 'receipt' in result:
        summary.update(candidate_receipt=asdict(result['receipt']),admission=asdict(result['admission']),
            verification=asdict(result['verification']),tests=asdict(result['tests']))
        verify_proposal_link(inputs,source)
    write_record(inputs.authority/'account-proposal-proof.json',summary)
    print(json.dumps(summary))
    if case == 'good':
        assert result['status']=='candidate_produced' and result['tests'].tests_passed,summary
    elif case == 'weakened':
        assert result['status']=='candidate_produced' and not result['candidate_accepted'],summary
        assert [o.status for o in result['tests'].observations]==['passed','failed']
    else:
        assert result['status'] in ('proposal_rejected','capture_rejected_missing_runtime_receipt'),summary
        assert not inputs.git.text('for-each-ref','--format=%(refname)','refs/orchid/candidates/')
    return operation,result

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('root',type=Path);parser.add_argument('transport_evidence',type=Path);parser.add_argument('generated',type=Path)
    parser.add_argument('--case',choices=('good','no-native','cleanup-before','missing-receipt','terminal-cancel'),default='good')
    args=parser.parse_args();run(args.root,args.transport_evidence,args.generated,args.case)
