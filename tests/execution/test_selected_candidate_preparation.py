"""Selected-operation preparation is configuration-preserving and never invokes."""
from datetime import UTC, datetime
from dataclasses import replace
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from config import AdapterCapabilityView, build_ready_availability_view, build_resolved_control_plane_config, load_configuration
from execution.candidate import CandidateError
from execution.candidate_demo import prepare_candidate_fixture
from execution.candidate_proposal import prepare_candidate_proposal
from execution.environment import ExplicitEnvironmentCredentialSource
from providers import build_mock_composition
from providers.composition import deterministic_mock_factory
from supervisor.configured_execution import ConfiguredExecutionService
from tests.providers.test_candidate_proposal import prepared


@pytest.fixture
def selected(tmp_path):
    template = prepared(tmp_path / 'template', None, qualify=False, fixture_identity=True)
    inputs, source = prepare_candidate_fixture((tmp_path / 'selected').resolve(), operation_id='exec-TS-0001-1')
    yaml = YAML(typ='safe')
    document = yaml.load(template.request.inputs.authority / 'proposal-smoke.yaml')
    document['roles']['standard_reviewer']['enabled'] = True
    document['projects']['entries'][source.project_id]['provider_allowlist'].append('mock_c_provider')
    config_path = inputs.authority / 'selected.yaml'
    yaml.dump(document, config_path)
    resolved = build_resolved_control_plane_config(load_configuration(config_path, environment={}, runtime_override_path=None), reload_generation=0)
    adapters = AdapterCapabilityView(frozenset({'codex_cli_v1', 'deterministic_mock_v1'}))
    service = ConfiguredExecutionService(resolved=resolved, availability=build_ready_availability_view(resolved.config, adapters),
        adapter_capabilities=adapters, composition=build_mock_composition(resolved, adapter_factories={'deterministic_mock_v1': deterministic_mock_factory}, mock_plans={'mock_c_provider': {}}),
        store=inputs.store, clock=lambda: datetime.now(UTC), invocation_id_generator=lambda execution: execution,
        credential_source=ExplicitEnvironmentCredentialSource(), process_environment={})
    routing = service.routing_request(execution_id=source.operation_id, project_id=source.project_id,
                                      lifecycle_role='implement', risk='ordinary')
    operation = service.prepare_invocation(task_id=source.task_id, routing_request=routing)
    arguments = dict(inputs=inputs, source=source, resolved=resolved,
        engine_config=template.adapter.engine_config, capabilities=template.adapter.capabilities,
        selected_operation=operation, configured_service=service)
    return arguments


def test_selected_preparation_keeps_reviewer_policy_and_one_snapshot(selected, monkeypatch):
    inputs, service, original = selected['inputs'], selected['configured_service'], selected['selected_operation']
    before = inputs.store.list_artifacts(inputs.task['task_id'])
    def no_second_resolution(**kwargs):
        raise AssertionError('candidate preparation attempted another resolution')
    monkeypatch.setattr(service, 'prepare_invocation', no_second_resolution)
    operation = prepare_candidate_proposal(**selected)
    assert operation.prepared is original and operation.service is service
    assert operation.request.snapshot == original.snapshot
    assert operation.gateway is service.composition.gateway
    assert operation.service.resolved.config.roles[next(r for r in service.resolved.config.roles if r.value == 'standard_reviewer')].enabled
    after = inputs.store.list_artifacts(inputs.task['task_id'])
    assert before == after
    snapshots = [a for a in after if a['kind'] == 'configuration_snapshot']
    assert len(snapshots) == 1
    assert not list((inputs.authority / 'native').glob('**/spawn-claim'))
    assert inputs.store.list_executions(inputs.task['task_id']) == []


@pytest.mark.parametrize('mutation', ['target', 'execution', 'service', 'resolved', 'missing_selected'])
def test_selected_preparation_rejects_contradictions(selected, mutation):
    original = selected['selected_operation']
    if mutation == 'target':
        selected['selected_operation'] = replace(original, selected_target=replace(original.selected_target, native_model_id='different'))
    elif mutation == 'execution':
        selected['selected_operation'] = replace(original, snapshot=replace(original.snapshot, execution_id='other-execution'))
    elif mutation == 'service':
        selected['configured_service'] = None
    elif mutation == 'resolved':
        selected['resolved'] = replace(selected['resolved'], reload_generation=9)
    else:
        selected['selected_operation'] = None
    with pytest.raises(CandidateError):
        prepare_candidate_proposal(**selected)
    assert selected['inputs'].store.list_executions('TS-0001') == []


def test_selected_preparation_retains_real_independent_reviewer_resolution(selected):
    from config import contributor_identity_from_snapshot
    operation = prepare_candidate_proposal(**selected)
    service = operation.service
    request = service.routing_request(execution_id='review-TS-0001-1', project_id=operation.request.source.project_id,
        lifecycle_role='review', risk='ordinary', contributors=(contributor_identity_from_snapshot(operation.request.snapshot),))
    reviewer = service.prepare_invocation(task_id='TS-0001', routing_request=request)
    assert reviewer.snapshot.lifecycle_role == 'review'
    assert reviewer.snapshot.snapshot_id != operation.request.snapshot.snapshot_id
    assert reviewer.selected_target.independence_group != operation.prepared.selected_target.independence_group
    assert len([a for a in selected['inputs'].store.list_artifacts('TS-0001') if a['kind'] == 'configuration_snapshot']) == 2


def test_selected_operation_does_not_authorize_live_provider(tmp_path, monkeypatch):
    from execution.candidate_proposal import dry_run_candidate_proposal
    template = prepared(tmp_path, None, qualify=False, execution_id='proposal-test')
    assert template.prepared.snapshot.execution_id == template.request.source.operation_id
    assert template.prepared.snapshot.selection['provider_family'] != 'local_mock'
    service = template.service
    service.composition = build_mock_composition(service.resolved, adapter_factories={}, mock_plans={})
    operation = prepare_candidate_proposal(inputs=template.request.inputs, source=template.request.source,
        resolved=service.resolved, engine_config=template.adapter.engine_config,
        capabilities=template.adapter.capabilities, selected_operation=template.prepared,
        configured_service=service)
    assert operation.prepared is template.prepared
    assert operation.request.authorization is None
    monkeypatch.setattr(operation.adapter.process_runner, 'start',
        lambda *a, **k: pytest.fail('selection authorized provider dispatch'))
    assert dry_run_candidate_proposal(operation).status != 'ready'
    outcome = operation.gateway.invoke_proposal(operation.request,
        selected_target=operation.prepared.selected_target,
        child_environment=operation.prepared.child_environment)
    assert outcome.proposal is None and outcome.raw.adapter_status.value != 'completed'
    assert template.request.inputs.store.list_executions('TS-0001') == []
    assert not list((template.request.inputs.authority / 'native').glob('**/spawn-claim'))
