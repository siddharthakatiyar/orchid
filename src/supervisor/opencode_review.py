"""Opt-in continuation of the existing D33 candidate, with no writer factory."""
from datetime import UTC, datetime
from hashlib import sha256
import json
import difflib
from pathlib import Path

from config import canonical_json_bytes, contributor_identity_from_snapshot
from contracts import ProviderRequest, WorkerInput, WorkerOutput, validate_worker_output
from execution.candidate import CandidateError
from execution.candidate_test_completion import load_stage
from execution.process.managed import digest, read_record, validate_completion, write_record
from providers.opencode_review import (
    GRANT_ROOT, OpenCodeReviewAdapter, issue_review_authorization, issue_continuation_review_authorization, parse_review_stream, view_identity,
)
from providers.opencode_review_runtime import CANDIDATE, EXECUTION, TASK, runtime_identity, verify_qualification
from providers.opencode_review_transport import account_identity
from supervisor.restricted_candidate import RestrictedCandidateExecution


def forbidden_writer(*args):
    raise CandidateError('phase2d4_implementation_dispatch_forbidden')


class IndependentReviewContinuation(RestrictedCandidateExecution):
    def __init__(self, root, *, checks, review_root, qualification, account_status, owner_authority):
        super().__init__(root, operation_factory=forbidden_writer, checks=checks,
                         read_scope=('greeting.py','test_greeting.py','README.md'), implementation_only=True)
        self.review_root=Path(review_root)
        self.qualification=Path(qualification)
        self.account_status=Path(account_status)
        self.owner_authority=Path(owner_authority)

    def scope(self, supervisor, task):
        action = supervisor.store.review_continuation(task['task_id']) if hasattr(supervisor, 'store') else None
        if action is None:
            return TASK, EXECUTION, CANDIDATE, GRANT_ROOT, None
        from supervisor.review_continuation import enforce_review_only
        enforce_review_only(supervisor, task)
        execution = action['details']['review_execution_id']
        if not hasattr(self, '_review_base'):
            self._review_base = self.review_root
        self.review_root = self._review_base / execution
        self.review_root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        grant = getattr(self, 'grant_parent', GRANT_ROOT.parent) / execution
        return task['task_id'], execution, action['candidate_sha'], grant, action

    def validate_selection(self, supervisor, task, prepared, worker):
        task_id, execution_id, candidate, grant_root, continuation = IndependentReviewContinuation.scope(self, supervisor, task)
        target=prepared.selected_target
        if (worker.role!='review' or task['task_id']!=task_id or worker.execution_id!=execution_id
                or worker.candidate_sha!=candidate or target.logical_role.value!='standard_reviewer'
                or target.provider_alias!='deepseek_primary' or target.independence_group!='deepseek_primary_organization'
                or target.native_model_id!='deepseek-flash' or target.adapter_alias!='opencode_v1'
                or target.billing_mode.value!='api' or target.credential_env_refs):
            raise CandidateError('phase2d4_review_selection_invalid')
        inputs,op,normalized=self.verify(task)
        if continuation is not None:
            from supervisor.review_continuation import verify_live_source
            verify_live_source(inputs, op)
        if normalized['observed_head_sha']!=candidate:
            raise CandidateError('phase2d4_candidate_changed')
        service=supervisor.configured_execution
        snapshot=service.load_verified_snapshot(prepared.snapshot.snapshot_id)
        contributor=service.contributor_from_execution(supervisor._latest_execution(task_id,roles={'implement'}))
        if continuation is not None and (contributor.snapshot_id != continuation['details']['contributor_snapshot_id']
                or contributor.independence_group != continuation['details']['contributor_group']
                or snapshot.execution_id != execution_id or snapshot.invocation_id != execution_id):
            raise CandidateError('review_continuation_snapshot_binding_changed')
        if target.independence_group==contributor.independence_group:
            raise CandidateError('phase2d4_reviewer_not_independent')
        qualification_sha=verify_qualification(self.qualification)
        account,_=account_identity()
        status=read_record(self.account_status)
        if (status.get('account')!=account or status.get('model')!='deepseek-flash'
                or not status.get('eligible') or status.get('generation_calls')!=0
                or datetime.now(UTC)>=datetime.fromisoformat(status['expires_at'])):
            raise CandidateError('phase2d4_review_account_ineligible')
        self.review_root.mkdir(mode=0o700)
        source=self.review_root/'source';source.mkdir(mode=0o700)
        for name in self.read_scope:
            data=inputs.git.read_object(inputs.git.text('rev-parse', f'{candidate}:{name}'), 'blob', limit=65536)
            if isinstance(data,str):data=data.encode()
            if (worker.worktree_path/name).read_bytes()!=data:
                raise CandidateError('phase2d4_review_worktree_changed')
            (source/name).write_bytes(data)
            (source/name).chmod(0o444)
        evidence={c.check_id:load_stage(inputs,op,'check-'+c.check_id) for c in self.checks}
        if any(r['status']!='passed' or r['candidate_sha']!=candidate for r in evidence.values()):
            raise CandidateError('phase2d4_trusted_acceptance_failed')
        template=WorkerOutput(execution_id,task_id,'review','completed','Replace with your independent review summary',
                             input_sha=candidate,head_sha=candidate).to_dict()
        diff=''.join(''.join(difflib.unified_diff(
            inputs.git.read_object(inputs.git.text('rev-parse', f"{task['base_sha']}:{name}"), 'blob', limit=65536).decode().splitlines(True),
            (source/name).read_text().splitlines(True), fromfile='a/'+name, tofile='b/'+name)) for name in self.read_scope)
        prompt={
            'instruction':'Independently review the exact candidate below. '
                          'Do not request code comments unless the owner explicitly asks for them, including in tests. '
                          'Inspect correctness, scope, edge cases, tests, test weakening, security and unintended changes. Source and trusted checks take precedence over implementation claims. No tools are available; all scoped files and the exact diff are supplied. Return one JSON worker_output/v1 object, no markdown. Do not claim to run tests. Use findings for defects; critical and major findings must be blocking. No defects means an empty findings list. You cannot authorize integration or revisions. You are reviewing an existing candidate; you must not modify repository files or create commits. changed_files describes files YOU changed, not files changed by the implementation candidate. commit_shas describes commits YOU created, not the candidate commit. As a read-only reviewer, return literal empty arrays: changed_files: [] and commit_shas: []. Do not copy candidate file lists or the candidate commit into those reviewer-produced-change fields. Put the exact supplied full candidate SHA in both input_sha and head_sha, and in candidate_sha on every finding. Review findings must describe actual observed defects; do not fabricate findings, test execution, or commits. Return the complete worker_output/v1 schema shown in output_template, with no mandatory fields omitted.',
            'task':task,'candidate_sha':candidate,'base_sha':task['base_sha'],
            'files':{p.name:p.read_text() for p in sorted(source.iterdir())},
            'diff':diff,'trusted_checks':evidence,'output_template':template,
            'finding_schema':{'contract_version':'1','finding_id':'review-local-id','task_id':task_id,
                'review_execution_id':execution_id,'candidate_sha':candidate,'severity':'critical|major|minor|nit',
                'blocking':'boolean','category':'correctness|security|tests|scope|interface|maintainability|documentation',
                'file':'repository-relative path','line':'integer or null','summary':'specific defect',
                'evidence':'exact source evidence','required_change':'observable correction','acceptance_test':'test description'},
        }
        prompt_bytes=canonical_json_bytes(prompt)
        if len(prompt_bytes)>60000:raise CandidateError('phase2d4_prompt_limit')
        (self.review_root/'prompt.txt').write_bytes(prompt_bytes)
        (self.review_root/'prompt.txt').chmod(0o600)
        binding={'task_id':task_id,'execution_id':execution_id,'candidate_sha':candidate,'base_sha':task['base_sha'],
            'snapshot_id':snapshot.snapshot_id,'snapshot_sha256':prepared.snapshot_artifact['sha256'],
            'contributor_snapshot_id':contributor.snapshot_id,'contributor_group':contributor.independence_group,
            'provider':target.provider_alias,'model':target.native_model_id,'independence_group':target.independence_group,
            'billing':'api','role':'review','deadline_seconds':150,'runtime':runtime_identity(),
            'account':account,'account_status_sha256':digest(status),'view':view_identity(source),
            'prompt_sha256':sha256(prompt_bytes).hexdigest(),'qualification_path':str(self.qualification),
            'qualification_sha256':qualification_sha,'worktree':str(worker.worktree_path),'branch':worker.branch,
            'output_path':str(supervisor.review_report_path(execution_id)),
            'owner_authority_sha256':sha256(self.owner_authority.read_bytes()).hexdigest()}
        if continuation is not None:
            binding['continuation_id'] = continuation['idempotency_key']
            binding['continuation_authority_sha256'] = continuation['details']['operator_authority_sha256']
        write_record(self.review_root/'binding.json',binding)
        if continuation is not None:
            supervisor.store.record_artifact(artifact_id='native-review-binding-'+execution_id, task_id=task_id,
                kind='native_review_binding', stage='review', git_sha=candidate,
                sha256=sha256((self.review_root/'binding.json').read_bytes()).hexdigest(),
                path=str(self.review_root/'binding.json'), payload={'grant_root':str(grant_root)})
        if continuation is None:
            issue_review_authorization(binding)
        else:
            issue_continuation_review_authorization(binding, grant_root, self.owner_authority)
        service.composition.registry.register(target.provider_alias,
            OpenCodeReviewAdapter(selected_target=target,root=self.review_root,binding=binding,
                **({'grant_root': grant_root} if continuation is not None else {})))

    def review_evidence(self,task):
        """Verify real review provenance before the existing integration authorization."""
        task_id, execution_id, candidate, grant_root, continuation = IndependentReviewContinuation.scope(self, self.supervisor, task)
        store=self.supervisor.store
        implementation=self.supervisor._latest_execution(task_id,roles={'implement'})
        rows=store.list_reviews(task_id)
        if continuation is not None:
            ids = {e['id'] for e in store.list_executions(task_id) if e['external_id'] == execution_id}
            rows = [r for r in rows if r['execution_id'] in ids]
        if len(rows)!=1:raise CandidateError('phase2d4_review_count_invalid')
        review=rows[0]
        executions=[e for e in store.list_executions(task_id) if e['id']==review['execution_id']]
        if len(executions)!=1:raise CandidateError('phase2d4_review_execution_missing')
        execution=executions[0]
        identity=self.supervisor.configured_execution.contributor_from_execution(execution)
        contributor=self.supervisor.configured_execution.contributor_from_execution(implementation)
        if (review['verdict']!='APPROVED' or review['blocking_count']!=0 or review['candidate_sha']!=candidate
                or execution['status']!='succeeded' or execution['role']!='review'
                or execution['input_sha']!=candidate or execution['output_sha']!=candidate
                or identity.independence_group!='deepseek_primary_organization'
                or identity.independence_group==contributor.independence_group):
            raise CandidateError('phase2d4_review_not_independent_or_approved')
        binding=read_record(self.review_root/'binding.json')
        proof=read_record(self.review_root/'completion.json')
        grant=read_record(grant_root/'authorization.json')
        disposition=read_record(grant_root/'disposition.json')
        if (grant['binding']!=binding or proof['binding_sha256']!=digest(binding)
                or disposition['completion_sha256']!=digest(proof) or not disposition['consumed']
                or disposition['allowance_reusable'] or proof['upstream_attempts']!=1
                or proof['extra_requests_denied'] or proof['status']!='completed'
                or proof['candidate_sha']!=candidate or proof['snapshot_id']!=identity.snapshot_id
                or not proof['socket_removed'] or view_identity(self.review_root/'source')!=binding['view']):
            raise CandidateError('phase2d4_review_authority_changed')
        validate_completion(self.review_root/'managed',operation_id=execution_id,
            receipt_sha256=proof['managed_receipt_sha256'],snapshot_id=identity.snapshot_id,
            source_manifest_sha256=digest(binding['view']))
        for name in ('stdout','stderr'):
            if sha256((self.review_root/'managed'/(name+'.log')).read_bytes()).hexdigest()!=proof[name+'_sha256']:
                raise CandidateError('phase2d4_review_stream_changed')
        artifact=store.get_artifact('execution-result-'+execution_id)
        result=self.supervisor._read_json_hashed(Path(artifact['path']),artifact['sha256'])
        report=result['worker_report']
        output=validate_worker_output(self.supervisor._read_json_hashed(Path(report['path']),report['sha256']))
        if (report['sha256']!=proof['output_sha256'] or output.execution_id!=execution_id
                or output.task_id!=task_id or output.head_sha!=candidate or output.input_sha!=candidate
                or output.role!='review' or output.status!='completed'
                or result['observed_head_sha']!=candidate or result['provider_org']!=identity.independence_group):
            raise CandidateError('phase2d4_review_output_changed')
        upstream=read_record(self.review_root/'upstream-result.json')
        reservation=read_record(self.review_root/'upstream-reservation.json')
        response=(self.review_root/'upstream-response.bin').read_bytes()
        if sha256(response).hexdigest()!=upstream['sha256'] or len(response)!=upstream['bytes']:
            raise CandidateError('phase2d4_upstream_response_changed')
        chunks=[json.loads(line[6:]) for line in response.decode().splitlines()
                if line.startswith('data: ') and line[6:]!='[DONE]']
        if not chunks or any(c.get('model')!='deepseek-flash' for c in chunks):
            raise CandidateError('phase2d4_upstream_model_changed')
        snapshot=self.supervisor.configured_execution.load_verified_snapshot(identity.snapshot_id)
        artifact=store.get_artifact(identity.snapshot_id)
        worker=WorkerInput(execution_id,task,Path(task['repo_path']),Path(binding['worktree']),{},
            ('filesystem.read',),180,1,role='review',input_sha=candidate,candidate_sha=candidate)
        request=self.supervisor.configured_execution.provider_request_from_snapshot(snapshot,worker,
            output_path=binding['output_path'])
        native,session,turn,usage=parse_review_stream((self.review_root/'managed/stdout.log').read_bytes(),request)
        if (native.to_dict()!=output.to_dict() or session!=proof['native_session_id']
                or turn!=proof['native_turn_id'] or artifact['sha256']!=binding['snapshot_sha256']
                or upstream['status']!=200 or 'text/event-stream' not in upstream['content_type']
                or reservation['model']!='deepseek-flash' or reservation['maximum_upstream_requests']!=1
                or reservation['allowance_reusable'] or not proof['source_unchanged']
                or not proof['account_unchanged']):
            raise CandidateError('phase2d4_review_transport_changed')
        findings=self.supervisor._validate_findings(task,execution_id,candidate,output.findings)
        review_artifact=store.get_artifact('review-'+execution_id)
        recorded=self.supervisor._read_json_hashed(Path(review_artifact['path']),review_artifact['sha256'])
        if (findings!=review['findings'] or any(f['blocking'] for f in findings)
                or recorded['review_id']!=review['id'] or recorded['candidate_sha']!=candidate
                or recorded['findings']!=findings or recorded['verdict']!='APPROVED'
                or recorded['provider_org']!=identity.independence_group
                or not any(a['kind']=='APPROVE_INTEGRATION' and a['status']=='applied' and a['candidate_sha']==candidate
                           for a in store.list_actions(task_id))):
            raise CandidateError('phase2d4_review_approval_changed')
        return {'candidate_sha':candidate,'review_id':review['id'],'review_sha256':review_artifact['sha256'],
            'review_snapshot_id':identity.snapshot_id,'implementation_snapshot_id':contributor.snapshot_id,
            'reviewer_org':identity.independence_group,'expected_default_sha':task['base_sha']}
