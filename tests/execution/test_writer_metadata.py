"""Non-generation regression for the pinned standalone native metadata lifecycle."""
from pathlib import Path
import tempfile

import pytest

from tools.probe_writer_metadata import run


@pytest.mark.parametrize('case',['normal','timeout'])
def test_native_protected_mounts_clean_after_managed_completion(case):
    # Installed native bootstrap requires a private owner-home runtime. Keep failed
    # fixtures available for inspection; never repair their directories or modes.
    parent=Path(tempfile.mkdtemp(prefix='.orchid-metadata-regression-',dir=Path.home()))
    proof=run(parent/'probe',case)
    inside=proof['inside_events'][0]
    assert inside['python3']=='/usr/bin/python3' and inside['python_on_path'] is None
    assert len(inside['mounts'])==3 and all(' ro,' in line for line in inside['mounts'])
    assert all(v['mode']=='0o555' for v in inside['metadata'].values())
    host=proof['observations'][0]['metadata']
    assert all(v['mode']=='0o755' and v['children']==[] for v in host.values())
    assert all(v is None for v in proof['after_target_exit_and_verified_job_teardown'].values())
    assert proof['outcome']==('succeeded' if case=='normal' else 'timed_out')
    assert proof['model_calls']==0 and proof['provider_dispatches']==0
