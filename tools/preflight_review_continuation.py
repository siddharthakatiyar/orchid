"""Read-only D33 continuation readiness. No execute flag, grant or API probe."""
from datetime import UTC, datetime
from pathlib import Path
import argparse
import json
import sqlite3

from state import StateStore
from config import AdapterCapabilityView, build_ready_availability_view, build_resolved_control_plane_config, load_configuration
from execution.environment import ExplicitEnvironmentCredentialSource
from execution.candidate_demo import EDITABLE_UNIT, INDEPENDENT_GREETING
from execution.process.managed import read_record
from providers.opencode_review_runtime import CANDIDATE, TASK, runtime_identity, verify_qualification
from supervisor.configured_execution import ConfiguredExecutionService
from supervisor.opencode_review import IndependentReviewContinuation
from supervisor.supervisor import TruthSliceSupervisor
from supervisor.review_continuation import inspect_candidate, select_reviewer
from tools.run_independent_review import CONFIG, ROOT, EVIDENCE, compose


class ReadOnlyStore(StateStore):
    def __init__(self, path):
        self.database_path = Path(path)
        self.implementation_cap = 3

    def _connect(self):
        conn = sqlite3.connect(self.database_path.as_uri() + '?mode=ro', uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def _write(self, operation):
        # Existing evidence APIs may verify an already-persisted identical artifact.
        # SQLite mode=ro allows that read, but rejects any INSERT/UPDATE/DELETE.
        conn = self._connect()
        try:
            return operation(conn)
        finally:
            conn.close()


def build_readonly(qualification):
    task = read_record(ROOT/'first-contact-task.json')
    store = ReadOnlyStore(ROOT/'control/orchid.db')
    resolved = build_resolved_control_plane_config(load_configuration(CONFIG, environment={}, runtime_override_path=None), reload_generation=0)
    adapters = AdapterCapabilityView(frozenset({'opencode_v1', 'codex_cli_v1'}))
    service = ConfiguredExecutionService(resolved=resolved, availability=build_ready_availability_view(resolved.config, adapters),
        adapter_capabilities=adapters, composition=compose(resolved), store=store, clock=lambda:datetime.now(UTC),
        invocation_id_generator=lambda execution:execution, credential_source=ExplicitEnvironmentCredentialSource(), process_environment={})
    route = IndependentReviewContinuation(ROOT/'candidate', checks=(EDITABLE_UNIT, INDEPENDENT_GREETING),
        review_root=ROOT/'future-reviews', qualification=qualification,
        account_status=EVIDENCE/'account-status.json', owner_authority=ROOT/'not-issued.json')
    supervisor = TruthSliceSupervisor(store, Path(task['repo_path']), ROOT/'supervisor', configured_execution=service, offline_candidate=route)
    return supervisor, task, store


def preflight(qualification):
    supervisor, task, store = build_readonly(qualification)
    durable, implementation, failed, contributor, verification = inspect_candidate(supervisor, task, CANDIDATE)
    target = select_reviewer(supervisor, task, 'preflight-only-no-execution', contributor)
    assert contributor.independence_group == 'openai_primary_organization'
    assert store.review_continuation(TASK) is None
    assert not store.list_reviews(TASK)
    return {'task_id':TASK, 'candidate_sha':CANDIDATE, 'state':durable['state'], 'expected_version':durable['version'],
        'candidate_authority_reopened':True, 'implementation_id':implementation['id'], 'failed_review_id':failed['id'],
        'contributor_snapshot_id':contributor.snapshot_id, 'contributor_group':contributor.independence_group,
        'reviewer_group':target.independence_group, 'provider':target.provider_alias, 'model':target.native_model_id,
        'qualification_sha256':verify_qualification(qualification), 'runtime':runtime_identity(),
        'account_eligibility':'UNVERIFIED: fresh approved eligibility observation required before live dispatch',
        'status':'CANDIDATE_READY_LIVE_AUTHORITY_ABSENT', 'real_calls':0, 'live_grants':0,
        'requirements':['explicit private operator continuation authorization bound to this state version and failed review',
            'distinct review-cont-<authorization_id> execution and immutable snapshot',
            'separate fresh native_review_grant authorization bound to execution, candidate and contributor',
            'current qualification and account eligibility at dispatch; one request, zero retries or writers']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qualification', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(preflight(args.qualification), indent=2))
