"""Current offline selection remains a qualification gate, not a dispatch grant."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from providers import codex_launch as launch
from providers.codex_cli import CodexEngineConfig, build_codex_parent_environment
from providers.codex_host_qualification import run_codex_host_qualification
from providers.codex_permissions import (CodexInvocationScratch, build_permission_profile,
    permission_policy_sha256, validate_temp_profile, CodexPermissionError)
from providers.codex_qualification import evaluate_qualification, READ_ONLY_LAUNCH_PROBES
from tests.providers.test_codex_containment_qualification import _evidence, _facts, _inside_window


@pytest.mark.linux_only
@pytest.mark.parametrize('candidate', [launch.REVIEWED_CANDIDATE, 'orchid-codex-0.153.4-owned-masks', Path('/usr/bin/codex'), None])
def test_artifact_eligibility_is_closed(candidate):
    with pytest.raises(ValueError, match='unreviewed offline native'):
        launch.reviewed_offline_identity(candidate)


@pytest.mark.linux_only
def test_matching_version_or_observed_binary_is_not_an_eligible_qualifier(tmp_path):
    fake = tmp_path/'codex'
    fake.write_text('#!/bin/sh\necho codex-cli 0.153.4\n'); fake.chmod(0o700)
    with pytest.raises(ValueError, match='exact reviewed executable'):
        run_codex_host_qualification(codex_binary=fake, codex_launcher=fake,
            qualification_root=tmp_path/'qualification', adapter_alias='codex_cli_v1', codex_version='codex-cli 0.153.4')
    assert not (tmp_path/'qualification').exists()


def test_exact_artifact_without_evidence_is_not_qualified(tmp_path):
    with pytest.raises((OSError, ValueError)):
        launch.qualified_offline_native(tmp_path/'missing.json')


def test_old_matrix_cannot_stand_in_for_combined_matrix():
    evidence = _evidence()
    historical = replace(evidence, probe_suite_version='phase2c2-reviewed-helper-v4',
        probe_results={k:v for k,v in evidence.probe_results.items() if k in READ_ONLY_LAUNCH_PROBES})
    assert historical.probes_consistent()
    assert not evaluate_qualification(historical, _facts(evidence), lifecycle_role='review',
        billing_mode='subscription', permission_profile='orchid_read_only_v1', now=_inside_window(evidence))[0]
    incomplete = replace(evidence, probe_results={**evidence.probe_results, 'review_native_retirement':False})
    assert not incomplete.probes_consistent()


@pytest.mark.linux_only
def test_prepared_policy_and_environment_have_one_concrete_mapping(tmp_path):
    work=tmp_path/'work';work.mkdir(mode=0o700)
    parent=tmp_path/'parent';parent.mkdir(mode=0o700)
    scratch=CodexInvocationScratch.create(scratch_base=tmp_path/'scratch', invocation_id='one',
        worktree_path=work,parent_tmp=parent)
    profile=build_permission_profile(lifecycle_role='review',worktree_path=work,scratch=scratch,
        trusted_runtime_paths=(launch.REVIEWED_CODEX,))
    engine=CodexEngineConfig(binary_path=launch.REVIEWED_CODEX,version_constraint=None,
        auth_kind='local_account',parent_tmp_path=parent)
    environment=build_codex_parent_environment(engine,{'TMPDIR':'/tmp','TMP':'/tmp','TEMP':'/tmp','PATH':'/bad'})
    assert environment=={'TMPDIR':str(parent),'PATH':launch.CODEX_PARENT_PATH}
    assert profile.shell_environment['TMPDIR']==str(scratch.tmp)
    assert profile.filesystem[str(parent)]=='deny'
    assert profile.policy_sha256==permission_policy_sha256(lifecycle_role='review',trusted_runtime_paths=(launch.REVIEWED_CODEX,),prepared_temp=True)
    assert profile.policy_sha256!=permission_policy_sha256(lifecycle_role='review',trusted_runtime_paths=(launch.REVIEWED_CODEX,))
    parent.rename(tmp_path/'old-parent');parent.mkdir(mode=0o700)
    with pytest.raises(CodexPermissionError):validate_temp_profile(profile)


@pytest.mark.linux_only
@pytest.mark.parametrize('module', ['tools.probe_candidate_scaffolds','tools.probe_native_retirement',
    'tools.probe_candidate_completion','tools.probe_account_proposal',
    'tools.probe_managed_transport','tools.probe_private_runtime','tools.probe_managed_codex','tools.probe_writer_metadata'])
def test_ordinary_offline_callers_require_selection_before_native_work(tmp_path,monkeypatch,module):
    import importlib
    def unavailable(*a,**kw):raise ValueError('test-missing-current-qualification')
    monkeypatch.setattr(launch,'qualified_offline_native',unavailable)
    loaded=importlib.import_module(module)
    run=loaded.main if module.endswith(('private_runtime','managed_codex')) else loaded.run
    args=(tmp_path/'fresh',)
    if module.endswith('completion'):args+=(tmp_path/'transport',tmp_path/'layout',tmp_path/'retirement')
    if module.endswith('account_proposal'):args+=(tmp_path/'transport',tmp_path/'generated')
    if module.endswith('private_runtime'):args+=(['in-place'],)
    if module.endswith('writer_metadata'):args+=('normal',)
    with pytest.raises(ValueError,match='test-missing-current-qualification'):run(*args)
    assert not (tmp_path/'fresh').exists()


def test_managed_setup_path_rechecks_the_reviewed_dependency_before_reservation(tmp_path, monkeypatch):
    from execution.process.managed import ManagedJob
    def changed(*a,**kw):raise ValueError('reviewed dependency changed')
    monkeypatch.setattr(launch,'observe_parent_launch',changed)
    root=tmp_path/'job'
    with pytest.raises(ValueError,match='reviewed dependency changed'):
        ManagedJob(root).start(('/usr/bin/true',),operation_id='fixed',
            environment={'PATH':launch.CODEX_PARENT_PATH},cwd=str(tmp_path))
    assert not root.exists()


def test_postflight_rechecks_prepared_temporary_directory_identities(tmp_path):
    from hashlib import sha256
    from execution.candidate_demo import prepare_candidate_fixture
    from execution.candidate_test_completion import scoped_postflight
    from providers.codex_permissions import temp_mapping_record
    from providers.codex_smoke import prepare_codex_runtime
    from execution.candidate import _inventory, CandidateError
    inputs, source = prepare_candidate_fixture(tmp_path/'fixture',operation_id='mapping')
    runtime=inputs.authority.parent/'contained-mapping-unit';runtime.mkdir(mode=0o700)
    native=tmp_path/'native';native.write_text('generated identity, never executed');native.chmod(0o700)
    native_hash=sha256(native.read_bytes()).hexdigest()
    bindings={name:prepare_codex_runtime(runtime/name,native,native_hash) for name in ('home','codex')}
    parent=runtime/'parent-tmp';parent.mkdir(mode=0o700)
    scratch=CodexInvocationScratch.create(scratch_base=runtime/'scratch',invocation_id='mapping-unit',
        worktree_path=Path(source.directory),parent_tmp=parent)
    profile=build_permission_profile(lifecycle_role='review',worktree_path=Path(source.directory),
        scratch=scratch,trusted_runtime_paths=(native,))
    info=runtime.stat()
    intent={'check_id':'unit','scope':{'root':str(runtime),
        'identity':[info.st_dev,info.st_ino,info.st_uid,info.st_gid,info.st_mode&0o777]},
        'native_binary':str(native),'native_sha256':native_hash,'runtime_bindings':bindings,
        'parent_environment':{'TMPDIR':str(parent)},'temp_mapping':temp_mapping_record(profile),
        'profile_sha256':profile.canonical_sha256,'temp_binding_sha256':profile.temp_binding_sha256,
        'test_view_identity':_inventory(Path(source.directory),inputs.limits,inputs.git.object_format)[3]}
    assert scoped_postflight(inputs,source,intent)['eligible']
    parent.rename(tmp_path/'old-parent');parent.mkdir(mode=0o700)
    with pytest.raises(CandidateError,match='temp_preparation_changed'):
        scoped_postflight(inputs,source,intent)


@pytest.mark.linux_only
def test_mismatched_record_cannot_select_even_the_exact_artifact(tmp_path):
    from tests.providers.test_codex_containment_qualification import _mapping
    value=_mapping()
    value['operation_scope']='offline_contained_checks'
    value['codex_binary_sha256']='0'*64
    path=tmp_path/'mismatched.json';path.write_text(json.dumps(value))
    with pytest.raises(ValueError,match='codex_qualification_binary_mismatch'):
        launch.qualified_offline_native(path)
