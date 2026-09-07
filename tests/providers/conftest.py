"""Provider tests observe a fake approved launch identity; never run host qualification."""
import pytest

FAKE_LAUNCH = {'parent_path':'/usr/bin:/bin','bwrap_path':'/usr/bin/bwrap',
               'bwrap_version':'bubblewrap 0.11.1','bwrap_sha256':'a'*64}


@pytest.fixture(autouse=True)
def fake_host_launch_observation(monkeypatch):
    monkeypatch.setattr('providers.codex_qualification.observe_parent_launch', lambda: dict(FAKE_LAUNCH))
