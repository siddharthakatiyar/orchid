"""Resume only the existing D33 trial through the ordinary supervisor.

Default mode only resolves and verifies prerequisites; --execute permits the one
owner-authorized review. No writer factory or fallback adapter is installed.
"""
from datetime import UTC, datetime
from pathlib import Path
import json

from config import (AdapterCapabilityView, build_ready_availability_view,
    build_resolved_control_plane_config, load_configuration, resolve_execution_target, RouteExhaustedDecision)
from config.schema import LogicalRole
from execution.environment import ExplicitEnvironmentCredentialSource
from execution.candidate_demo import EDITABLE_UNIT, INDEPENDENT_GREETING
from execution.process.managed import read_record
from providers.composition import ConfiguredMockComposition, ConfiguredMockAdapterIdentity, ConfiguredMockRoute
from providers.gateway import ProviderGateway
from providers.registry import ProviderRegistry
from providers.opencode_review_runtime import CANDIDATE, TASK, EXECUTION, verify_qualification
from providers.opencode_review_transport import account_identity
from providers.opencode_review import GRANT_ROOT
from supervisor.configured_execution import ConfiguredExecutionService
from supervisor.opencode_review import IndependentReviewContinuation
from supervisor.supervisor import TruthSliceSupervisor
from state import StateStore

ROOT=Path('/dev/shm/od33-29/trial')
EVIDENCE=Path('/home/siddharthakatiyar/.orchid-d4-20261029')
CONFIG=Path(__file__).resolve().parents[1]/'config/trials/phase2d4-review.yaml'


def compose(resolved):
    config=resolved.config
    role=LogicalRole.STANDARD_REVIEWER
    candidate=config.roles[role].candidates['deepseek_exact_review']
    engine=config.engines[candidate.engine];model=config.models[candidate.model]
    provider=config.providers[model.provider];billing=provider.billing.modes[candidate.billing_mode]
    identity=ConfiguredMockAdapterIdentity(candidate.engine,engine.kind,engine.adapter,model.provider,
        provider.family,provider.independence_group,candidate.model,model.native_model_id,candidate.billing_mode,
        billing.auth.credential_env_refs,None)
    route=ConfiguredMockRoute(role,'deepseek_exact_review',0,identity,180)
    registry=ProviderRegistry()
    return ConfiguredMockComposition(registry,ProviderGateway(registry),{route.key:route},{provider.alias:identity} if hasattr(provider,'alias') else {model.provider:identity})


def build(qualification):
    task=read_record(ROOT/'first-contact-task.json')
    assert task['task_id']==TASK and task['max_retries']==0
    resolved=build_resolved_control_plane_config(load_configuration(CONFIG,environment={},runtime_override_path=None),reload_generation=0)
    adapters=AdapterCapabilityView(frozenset({'opencode_v1','codex_cli_v1'}))
    store=StateStore(ROOT/'control/orchid.db')
    service=ConfiguredExecutionService(resolved=resolved,availability=build_ready_availability_view(resolved.config,adapters),
        adapter_capabilities=adapters,composition=compose(resolved),store=store,clock=lambda:datetime.now(UTC),
        invocation_id_generator=lambda execution:execution,credential_source=ExplicitEnvironmentCredentialSource(),process_environment={})
    route=IndependentReviewContinuation(ROOT/'candidate',checks=(EDITABLE_UNIT,INDEPENDENT_GREETING),
        review_root=Path('/dev/shm/od4/real-review'),qualification=qualification,
        account_status=EVIDENCE/'account-status.json',owner_authority=EVIDENCE/'selected-review-authority.json')
    supervisor=TruthSliceSupervisor(store,Path(task['repo_path']),ROOT/'supervisor',configured_execution=service,offline_candidate=route)
    return task,store,service,route,supervisor


def preflight(task,store,service,route):
    assert store.get_task(TASK)['state']=='RUNNING'
    assert len(store.list_executions(TASK))==1 and not store.list_reviews(TASK)
    assert store.get_integration_result(TASK) is None and not GRANT_ROOT.exists()
    _,_,normalized=route.verify(task)
    assert normalized['observed_head_sha']==CANDIDATE
    contributor=service.contributor_from_execution(store.list_executions(TASK)[0])
    request=service.routing_request(execution_id=EXECUTION,project_id=task['project_id'],lifecycle_role='review',risk=task['risk'],contributors=(contributor,))
    target=resolve_execution_target(service.resolved.config,request,service.availability,service.adapter_capabilities)
    assert not isinstance(target,RouteExhaustedDecision),target
    assert target.provider_alias=='deepseek_primary' and target.native_model_id=='deepseek-flash'
    assert target.independence_group!=contributor.independence_group
    assert target.billing_mode.value=='api' and target.adapter_alias=='opencode_v1'
    verify_qualification(route.qualification)
    status=read_record(route.account_status)
    assert status['eligible'] and status['account']==account_identity()[0]
    assert datetime.now(UTC)<datetime.fromisoformat(status['expires_at'])
    assert read_record(route.owner_authority)['api_billing_approved'] is True
    return {'candidate':CANDIDATE,'state':'RUNNING','provider':target.provider_alias,
            'model':target.native_model_id,'independence_group':target.independence_group,'real_review_calls':0}


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--qualification',required=True,type=Path)
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--reopen',action='store_true')
    args=parser.parse_args()
    task,store,service,route,supervisor=build(args.qualification)
    if args.reopen:
        assert store.get_task(TASK)['state']=='DONE'
        route.review_evidence(task)
        route.verify_integration_result(task,store.get_integration_result(TASK))
        before=len(store.list_executions(TASK))
        result=supervisor.run(task)
        assert len(store.list_executions(TASK))==before
        print(result)
    else:
        print(json.dumps(preflight(task,store,service,route)),flush=True)
        if args.execute:print(supervisor.run(task),flush=True)
