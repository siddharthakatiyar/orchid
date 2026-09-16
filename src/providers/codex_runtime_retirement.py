"""Opt-in native retirement evidence; absent paths are never terminal inventories."""
from hashlib import sha256
import json
import os
from pathlib import Path

from execution.candidate import read_trusted_file
from execution.process.managed import digest, read_record, validate_completion

POLICY = 'account-native-retirement/v2'


def file_reference(path, limit=4*1024*1024):
    data = read_trusted_file(Path(path), limit)
    return {'path':str(path),'sha256':sha256(data).hexdigest()}


def verify_reference(reference, limit=4*1024*1024):
    data = read_trusted_file(Path(reference['path']),limit)
    if sha256(data).hexdigest() != reference['sha256']:
        raise ValueError('retirement_evidence_changed')
    return data


def qualify(path, *, native, native_sha256):
    """Controller-supplied generated native proof, never a task-selected policy."""
    ref = file_reference(path)
    proof = json.loads(verify_reference(ref))
    from .codex_qualification import managed_proposal_code_binding
    tool = Path(__file__).parents[2]/'tools/probe_native_retirement.py'
    if (proof['version'] != 1 or proof['generated_account'] is not True
            or proof['model_calls'] != 0 or proof['provider_dispatches'] != 0
            or proof['native_sha256'] != native_sha256
            or proof['command'] != [str(native),'exec-server','--listen','stdio://','--strict-config']
            or proof['code_binding'] != managed_proposal_code_binding()
            or proof['proof_tool_sha256'] != sha256(tool.read_bytes()).hexdigest()
            or proof['authority_scan']['findings'] or proof['locked_generated_sibling_preserved'] is not True
            or proof['generated_sibling_before'] != proof['generated_sibling_after']
            or {v[0] for v in proof['generated_sibling_before']} != {'codex-arg0SIBLING','.lock','apply_patch','applypatch','codex-execve-wrapper','codex-linux-sandbox'}):
        raise ValueError('retirement_qualification_invalid')
    binding=proof['binding']
    if binding['pinned_binary'] != str(native) or binding['pinned_sha256'] != native_sha256:
        raise ValueError('retirement_qualification_native_mismatch')
    job=Path(proof['managed_root']); intent=read_record(job/'intent.json')
    receipt=validate_completion(job,operation_id=binding['operation_id'],
        receipt_sha256=proof['completion_sha256'],snapshot_id=binding['snapshot_id'],
        source_manifest_sha256=binding['source_sha256'])
    events=proof['events']
    if (len(events)!=2 or events[0].get('initialized') is not True or events[0].get('turns')!=0
            or events[1] != {'orderly_stdio_eof':True,'native_exit':0}
            or not proof['observations'] or len(proof['observations'])!=1):
        raise ValueError('retirement_qualification_lifecycle_invalid')
    observed=proof['observations'][0]
    if (observed['pid'] != events[0]['native_pid'] or observed['native_executable'] != str(native)
            or observed['managed_identity_sha256'] != receipt['identity_sha256']
            or observed['managed_intent_sha256'] != receipt['intent_sha256']
            or observed['binding_sha256'] != digest(binding) or observed['inventory']['findings']
            or proof['helper_present_after_completion'] != {observed['inventory']['helper']['path']:False}):
        raise ValueError('retirement_qualification_attribution_invalid')
    authority=job.parent.parent
    observation=authority/'manifests'/f"candidate-v1-{binding['operation_id']}-account-runtime-observation-0.json"
    if json.loads(read_trusted_file(observation,65536)) != observed:
        raise ValueError('retirement_qualification_observation_changed')
    # Preserve exact generated wrapper bytes and managed/native records. No account walk.
    wrapper=Path(intent['launch']['command'][-1])
    if wrapper.parent != authority or intent['launch']['command'][:3] != ['/usr/bin/python3','-I','-S']:
        raise ValueError('retirement_qualification_wrapper_invalid')
    refs=[file_reference(p) for p in (observation,wrapper,job/'intent.json',job/'completion.json',job/'stdout.log')]
    if [json.loads(line) for line in read_trusted_file(job/'stdout.log',65536).splitlines()] != events:
        raise ValueError('retirement_qualification_events_changed')
    return {'policy':POLICY,'proof':ref,'files':refs,'code_binding':proof['code_binding'],
            'native_binary':str(native),'native_sha256':native_sha256,
            'evidence_basis':'native_stdio_eof_shutdown_removes_attributed_helper'}


def validate_policy(policy, *, current=False):
    if policy['policy'] != POLICY:
        raise ValueError('retirement_policy_invalid')
    verify_reference(policy['proof'])
    for reference in policy['files']:verify_reference(reference)
    if current:
        fresh=qualify(Path(policy['proof']['path']),native=Path(policy['native_binary']),native_sha256=policy['native_sha256'])
        if fresh != policy:raise ValueError('retirement_policy_changed')


def native_terminal(inputs, source, root, *, transport_required=True):
    """Reopen durable output: successful exit alone cannot satisfy this predicate."""
    from .codex_cli import CodexJsonlParser
    from .proposal import validate_proposal, MAX_PROPOSAL_BYTES
    key=inputs._artifact_id(source.operation_id,'proposal-intent')
    artifact=inputs.store.get_artifact(key)
    if artifact is None:raise ValueError('retirement_proposal_intent_missing')
    intent=artifact['payload'];inputs.verify_record(source.operation_id,'proposal-intent',intent)
    for reference in intent['artifacts'].values():verify_reference(reference)
    data=read_trusted_file(Path(root)/'stdout.log',4*1024*1024)
    parser=CodexJsonlParser(max_line_bytes=262144,max_total_bytes=4*1024*1024)
    parser.feed(data);parsed=parser.finalize()
    if (parsed.invalid_output_code or not parsed.native_session_id
            or [e.event_type for e in parsed.events if e.event_type in ('turn.completed','turn.failed')] != ['turn.completed']):
        raise ValueError('retirement_native_terminal_missing')
    output=Path(intent['final_output_path'])
    if inputs.authority not in output.parents:raise ValueError('retirement_output_exposed')
    validate_proposal(read_trusted_file(output,MAX_PROPOSAL_BYTES),source)
    files=[file_reference(output),file_reference(Path(root)/'stdout.log')]
    if transport_required:
        session=read_record(Path(root)/'native-session.json');transport=read_record(Path(root)/'transport.json')
        identity=read_record(Path(root)/'identity.json');managed_intent=read_record(Path(root)/'intent.json')
        if (session['native_session_id'] != parsed.native_session_id or transport['native_session_id'] != parsed.native_session_id
                or session['identity_sha256'] != digest(identity) or session['intent_sha256'] != digest(managed_intent)
                or session['pid'] != identity['pid'] or transport['pid'] != identity['pid']
                or transport['stdout_sha256'] != sha256(data).hexdigest()
                or transport['stderr_sha256'] != file_reference(Path(root)/'stderr.log')['sha256']):
            raise ValueError('retirement_native_transport_mismatch')
        files.extend(file_reference(Path(root)/name) for name in ('native-session.json','transport.json','stderr.log'))
    return {'files':files,'session_id':parsed.native_session_id,'terminal':'turn.completed',
            'source_sha256':source.sha256,'proposal_intent_sha256':digest(intent)}
