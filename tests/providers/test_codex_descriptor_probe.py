"""Maintenance probe guards; generated argv is not native execution evidence."""
import json
from types import SimpleNamespace

import pytest

from tools.probe_codex_descriptor_candidate import descriptor_profile, mask_boundary
from providers.codex_permissions import CodexInvocationScratch
from providers.codex_proposal import build_candidate_profile


@pytest.mark.parametrize('fds,accepted', [([3,4,5],True),([3,3,3],False)])
def test_actual_trace_parser_rejects_reused_mask_descriptor(tmp_path, fds, accepted):
    argv=['bwrap']
    for fd,name in zip(fds,('.env','.codex/control.txt','d/.env')):
        argv.extend(['--ro-bind-data',str(fd),name])
    trace=tmp_path/'exec.trace'
    trace.write_text('123 execve("/opt/orchid/bubblewrap/0.12.0/bin/bwrap", '+json.dumps(argv)+', []) = 0\n')
    if accepted:
        assert [m['fd'] for m in mask_boundary(trace)[0]['masks']]==fds
    else:
        with pytest.raises(AssertionError):mask_boundary(trace)


def test_trace_rejects_system_helper_fallback(tmp_path):
    trace=tmp_path/'exec.trace'
    trace.write_text('123 execve("/usr/bin/bwrap", ["bwrap"], []) = 0\n')
    with pytest.raises(AssertionError,match='system Bubblewrap'):mask_boundary(trace)


def test_descriptor_profile_only_adds_restrictions(tmp_path):
    work=tmp_path/'work';work.mkdir()
    (tmp_path/'codex').write_text('generated identity fixture; never executed')
    for name in ('README.md','test_greeting.py'):(work/name).write_text('generated')
    scratch=CodexInvocationScratch.create(scratch_base=tmp_path/'scratch',invocation_id='probe',worktree_path=work)
    base=build_candidate_profile(source=SimpleNamespace(directory=str(work)),scratch=scratch,runtime_paths=(tmp_path/'codex',))
    profile=descriptor_profile(base)
    assert all(profile.filesystem[k]==v for k,v in base.filesystem.items())
    additions={k:v for k,v in profile.filesystem.items() if k not in base.filesystem}
    assert additions=={str(work/'README.md'):'deny',str(work/'test_greeting.py'):'deny',
                       str(work/'generated-missing-mask-a'):'read',str(work/'generated-missing-mask-b'):'read'}
    assert profile.config_overrides[2:]==base.config_overrides[2:]
    assert profile.policy_sha256!=base.policy_sha256
