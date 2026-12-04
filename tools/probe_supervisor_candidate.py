"""Opt-in, fresh offline supervisor candidate truth slice; no real generation."""
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
import argparse
import json
import sys
from ruamel.yaml import YAML

from config import AdapterCapabilityView, build_ready_availability_view, build_resolved_control_plane_config, load_configuration
from execution.candidate_demo import EDITABLE_UNIT, INDEPENDENT_GREETING
from execution.candidate_checks import python_check_command
from execution.candidate_proposal import prepare_candidate_proposal
from execution.environment import ExplicitEnvironmentCredentialSource
from providers import build_mock_composition
from providers.mock import DeterministicMockProvider
from execution.process import LocalProcessRunner
from providers.codex_launch import qualified_offline_native
from state import StateStore
from supervisor.candidate_execution import OfflineCandidateExecution
from supervisor.configured_execution import ConfiguredExecutionService
from supervisor.demo import create_demo_fixture, UPDATED_IMPLEMENTATION, UPDATED_TEST
from supervisor.supervisor import TruthSliceSupervisor
from tests.providers.test_candidate_proposal import FAKE
from tests.providers.test_codex_cli import _engine, _capabilities
from tools.probe_managed_proposal import fixture_evidence

CHECKS=(EDITABLE_UNIT,INDEPENDENT_GREETING)


def prepare(root, transport, *, crash_after_state=None, reopen=False, task_id="TS-0001"):
    root=Path(root).resolve()
    if reopen:
        from types import SimpleNamespace
        task=json.loads((root/'task.json').read_text())
        fixture=SimpleNamespace(repo=root/'fixture/product',database=root/'fixture/control/orchid.db')
    else:
        root.mkdir(mode=0o700)
        fixture=create_demo_fixture(root/'fixture', task_id=task_id)
        # Preserve the primary checkout while normal integration CAS advances main.
        import subprocess
        subprocess.run(['/usr/bin/git','-C',str(fixture.repo),'checkout','--detach',fixture.base_sha],check=True,capture_output=True)
        task=fixture.ticket
        task['required_tests']=[{'test_id':c.check_id,'command':list(python_check_command(c)),
            'timeout_seconds':10,'required':True} for c in CHECKS]
        task['required_commit']['minimum_count']=1
        task['max_retries']=0
    yaml=YAML(typ='safe');doc=yaml.load(Path('config/control-plane.yaml'))
    for role in doc['roles'].values():role.update(enabled=False,required_at_startup=False)
    from copy import deepcopy
    provider=deepcopy(doc['providers']['openai_primary'])
    provider.update(enabled=True,family='local_mock',display_name='Offline deterministic candidate',
        independence_group='fixture_generator_group',vendor_namespace=None)
    provider['billing']['modes']['api']['enabled']=False
    doc['providers']['fixture_generator']=provider
    model=deepcopy(doc['models']['openai_general'])
    model.update(enabled=True,provider='fixture_generator',native_model_id='deterministic-greeting-fixture')
    doc['models']['fixture_model']=model
    doc['engines']['codex_cli'].update(enabled=True,supported_provider_families=['local_mock'])
    role=doc['roles']['implementation_worker'];role['enabled']=True
    candidate=deepcopy(next(iter(role['candidates'].values())))
    candidate.update(engine='codex_cli',model='fixture_model',timeout_seconds=180)
    role['candidates']={'offline_candidate':candidate};role['selection']['candidate_order']=['offline_candidate']
    role['selection']['fallback_on']=[];role['retries']['retryable_failure_kinds']=[]
    doc['roles']['standard_reviewer']['enabled']=True
    doc['projects']['entries'][task['project_id']]={'provider_allowlist':['fixture_generator','mock_c_provider'],
        'required_capabilities_by_role':{'implementation_worker':['mechanical']}}
    config=root/'offline.yaml'
    if not reopen:yaml.dump(doc,config)
    resolved=build_resolved_control_plane_config(load_configuration(config,environment={},runtime_override_path=None),reload_generation=0)
    adapters=AdapterCapabilityView(frozenset({'codex_cli_v1','deterministic_mock_v1'}))
    store=StateStore(fixture.database)
    review_runner=LocalProcessRunner(root/'mock-review-logs')
    def reviewer_factory(identity,plan):
        return DeterministicMockProvider(identity.provider_alias,identity.independence_group,
            identity.native_model_id,plan=plan,process_runner=review_runner)
    service=ConfiguredExecutionService(resolved=resolved,availability=build_ready_availability_view(resolved.config,adapters),
        adapter_capabilities=adapters,composition=build_mock_composition(resolved,
        adapter_factories={'deterministic_mock_v1':reviewer_factory},
        mock_plans={'mock_c_provider':{'summary':'Mock review of exact greeting candidate; no blocking findings.','findings':[],
            'commands':[['/usr/bin/cat','greeting.py','test_greeting.py']]}}),
        store=store,clock=lambda:datetime.now(UTC),invocation_id_generator=lambda execution:execution,
        credential_source=ExplicitEnvironmentCredentialSource(),process_environment={})
    native,_=qualified_offline_native()
    def factory(inputs,source,selected,configured):
        binary=inputs.authority/'mock-generator'
        binary.write_text(f'#!{sys.executable}\nmode="good"\nmanaged_fixture=True\nmount_scaffolds=False\nimplementation={UPDATED_IMPLEMENTATION!r}\ntests={UPDATED_TEST!r}\n'+FAKE.replace("'gpt-5.6-luna'","'deterministic-greeting-fixture'"))
        binary.chmod(0o700)
        engine=_engine(binary)
        qualification=inputs.authority/'mock-qualification.json';qualification.write_bytes(engine.qualification_path.read_bytes())
        home=inputs.authority.parent/'mock-home';home.mkdir(mode=0o700)
        engine=replace(engine,qualification_path=qualification,parent_home_path=home,
            parent_codex_home_path=inputs.authority.parent/'runtime',trusted_runtime_paths=(native,))
        capabilities=_capabilities(binary,available_model_ids=('deterministic-greeting-fixture',),
            supports_skip_git_repo_check=True,version='codex-cli 0.153.4')
        operation=prepare_candidate_proposal(inputs=inputs,source=source,resolved=configured.resolved,
            engine_config=engine,capabilities=capabilities,managed=True,
            selected_operation=selected,configured_service=configured)
        _,decision=fixture_evidence(operation,transport)
        if decision.status!='ready':raise RuntimeError(str(decision))
        return operation
    route=OfflineCandidateExecution(root/'candidate',operation_factory=factory,checks=CHECKS,
        read_scope=('greeting.py','test_greeting.py','README.md'))
    supervisor=TruthSliceSupervisor(store,fixture.repo,root/'supervisor',configured_execution=service,
        offline_candidate=route,crash_after_state=crash_after_state)
    if not reopen:(root/'task.json').write_text(json.dumps(task,indent=2))
    return supervisor,task


def run(root,transport, *, reopen=False, verify_only=False):
    supervisor,task=prepare(root,transport,reopen=reopen)
    if not verify_only:
        result=supervisor.run(task)
        print(result,flush=True)
        assert result.state=='DONE',result
    from supervisor.candidate_execution import reopen_supervisor_candidate
    proof=reopen_supervisor_candidate(supervisor,task)
    path=Path(root)/'supervisor-candidate-proof.json'
    if verify_only:
        assert json.loads(path.read_text())==proof
        print('independent evidence reopening passed',flush=True)
    else:
        path.write_text(json.dumps(proof,indent=2)+'\n')
        import os,subprocess
        completed=subprocess.run([sys.executable,'-m','tools.probe_supervisor_candidate',str(root),str(transport),'--verify'],
            env={**os.environ,'PYTHONPATH':'src:.'},check=True,capture_output=True,text=True)
        print(completed.stdout,flush=True)
    return proof

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('transport',type=Path)
    p.add_argument('--reopen',action='store_true')
    p.add_argument('--verify',action='store_true')
    a=p.parse_args();run(a.root,a.transport,reopen=a.reopen or a.verify,verify_only=a.verify)
