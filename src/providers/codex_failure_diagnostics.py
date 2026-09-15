"""Read-only failure diagnostics from the same completed managed invocation.

This linkage conveys no proposal, capture, retry or native-session resume authority.
Missing or inconsistent evidence simply leaves the diagnostic unavailable.
"""
from pathlib import Path
from hashlib import sha256

from execution.candidate import read_trusted_file
from execution.process.managed import ManagedJobError, digest, read_record, validate_completion
from .outcome import AdapterArtifact


def failure_diagnostics(adapter, request):
    try:
        inputs, source = request.inputs, request.source
        root = adapter.process_runner.log_root / source.operation_id
        if inputs.authority not in root.parents:
            return {}
        def stage(name):
            record = inputs.store.get_artifact(inputs._artifact_id(source.operation_id, name))
            payload = record['payload']
            inputs.verify_record(source.operation_id, name, payload)
            return payload
        binding = stage('managed-job-intent')
        completion = stage('managed-job-completion')
        if Path(binding['root']) != root:
            return {}
        receipt = validate_completion(root, operation_id=source.operation_id,
            receipt_sha256=completion['receipt_sha256'], snapshot_id=request.snapshot.snapshot_id,
            source_manifest_sha256=source.sha256, require_success=False)
        if receipt['intent_sha256'] != binding['intent_sha256']:
            return {}
        session = read_record(root / 'native-session.json')
        transport = read_record(root / 'transport.json')
        native_id = session['native_session_id']
        if (set(session) != {'native_session_id','pid','intent_sha256','identity_sha256'}
                or not isinstance(native_id, str) or not 1 <= len(native_id) <= 256
                or any(ord(c) < 32 for c in native_id)
                or session['intent_sha256'] != receipt['intent_sha256']
                or session['identity_sha256'] != receipt['identity_sha256']
                or session['pid'] != receipt['identity']['pid']
                or transport['pid'] != session['pid'] or transport['native_session_id'] != native_id):
            return {}
        from .codex_cli import CodexJsonlParser
        parser = CodexJsonlParser(max_line_bytes=adapter.engine_config.max_event_line_bytes,
                                 max_total_bytes=adapter.engine_config.max_total_output_bytes)
        for channel in ('stdout','stderr'):
            data = read_trusted_file(root / (channel + '.log'), adapter.engine_config.max_total_output_bytes)
            if sha256(data).hexdigest() != transport[channel + '_sha256']:
                return {}
            if channel == 'stdout':
                for offset in range(0, len(data), 65536):
                    parser.feed(data[offset:offset+65536])
        parsed = parser.finalize()
        if parsed.invalid_output_code is not None or parsed.native_session_id != native_id:
            return {}
        path = root / 'native-session.json'
        data = read_trusted_file(path, 65536)
        # This existing record contains only validated IDs and hashes, no raw text.
        return {'native_session_id':native_id, 'diagnostic_artifact':AdapterArtifact(
            path, byte_count=len(data), sha256=sha256(data).hexdigest(), redacted=True)}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ManagedJobError):
        return {}
