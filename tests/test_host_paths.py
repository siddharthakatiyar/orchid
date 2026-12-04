"""Guard: host account paths must be derived at runtime, never committed as literals.

Seven files are the documented exception: their bytes are hashed into the runtime qualification / review identity
(launch_implementation_sha256, opencode runtime_identity), and the host qualification JSONs carry the matching literal
path. Changing them requires a host re-qualification, so they keep the host path literal until that is done.
"""
import os
import pwd
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HOST_PINNED = ['src/providers/codex_launch.py', 'src/providers/codex_status_wrapper.py', 'src/providers/opencode_review.py', 'src/providers/opencode_review_runtime.py', 'src/providers/opencode_review_transport.py', 'tools/probe_codex_descriptor_candidate.py', 'tools/run_independent_review.py']
LITERAL = re.compile(r"/home/(?!<)[A-Za-z][A-Za-z0-9_.-]*")


def _tracked_sources():
    for top in ("src", "tools", "config"):
        for path in sorted((REPO / top).rglob("*")):
            if path.is_file() and path.suffix in {".py", ".yaml", ".yml", ".json", ".apparmor"} and "__pycache__" not in path.parts:
                yield path


def test_no_new_hardcoded_home_paths():
    offenders = {str(p.relative_to(REPO)) for p in _tracked_sources() if LITERAL.search(p.read_text(errors="replace"))}
    unexpected = offenders - set(HOST_PINNED)
    assert not unexpected, f"hard-coded home paths outside the documented host-pinned files: {sorted(unexpected)}"


def test_host_pinned_files_still_need_their_literal():
    # if one of these no longer carries a literal, remove it from HOST_PINNED so the guard stays tight
    for name in HOST_PINNED:
        assert LITERAL.search((REPO / name).read_text()), name


def _passwd_home():
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def test_startup_diagnostic_pin_derives_from_account_home():
    from providers import codex_startup_diagnostic as mod
    assert mod.PINNED_BINARY == _passwd_home() / ".codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex"


def test_harden_targets_derive_from_account_home():
    from tools import harden_codex_account_directories as mod
    home = _passwd_home()
    assert mod.AUTHORIZED_TARGETS == (str(home / ".codex"), str(home / ".codex/tmp"))


def test_bubblewrap_installer_paths_derive_from_checkout():
    # the installer runs as root, where HOME is /root: its inputs follow the checkout, which sits in the staging account's home
    from tools import install_bubblewrap_012 as mod
    assert mod.PROFILE_SOURCE == REPO / "docs/phase2c2_orchid_bwrap_012.apparmor"
    assert mod.SOURCE == REPO.parent / ".orchid-bwrap-preparation-20260921/prepared-2/stage/bwrap"


def test_trial_config_has_no_host_specific_command():
    text = (REPO / "config/trials/phase2d4-review.yaml").read_text()
    assert not LITERAL.search(text)
