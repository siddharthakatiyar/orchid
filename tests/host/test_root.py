"""Durable root resolution and the startup permission check."""

from __future__ import annotations

import json
import os
import stat
import sys

import pytest

from host import root as durable
from host.root import RootError, check_root, ensure_layout, resolve_root
from orchidctl import cli, service

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def test_default_root_is_home_dot_orchid_from_passwd_not_home_env(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv(durable.ROOT_ENV, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "sandbox-home"))
    assert resolve_root(None, environ={}) == durable.passwd_home() / ".orchid"


def test_precedence_explicit_then_env_then_config_then_default(tmp_path) -> None:
    config = {"root": str(tmp_path / "from-config")}
    env = {durable.ROOT_ENV: str(tmp_path / "from-env")}
    assert resolve_root(tmp_path / "explicit", environ=env, host_config=config) == tmp_path / "explicit"
    assert resolve_root(None, environ=env, host_config=config) == tmp_path / "from-env"
    assert resolve_root(None, environ={}, host_config=config) == tmp_path / "from-config"
    assert resolve_root(None, environ={}, host_config={}) == durable.default_root()


def test_tilde_in_configured_root_expands_to_the_passwd_home() -> None:
    assert resolve_root(None, environ={}, host_config={"root": "~/orchid-data"}) == durable.passwd_home() / "orchid-data"


def test_missing_root_is_created_private_and_layout_is_private(tmp_path) -> None:
    report = check_root(tmp_path / "home", create=True, allow_ephemeral=True)
    assert report.created and _mode(report.path) == 0o700
    layout = ensure_layout(report.path)
    assert set(layout) == set(durable.LAYOUT) and all(_mode(path) == 0o700 for path in layout.values())


@pytest.mark.parametrize("mode", [0o755, 0o750, 0o770, 0o777, 0o701])
def test_loose_modes_are_refused_with_the_fix(tmp_path, mode) -> None:
    root = tmp_path / "root"
    root.mkdir()
    root.chmod(mode)
    with pytest.raises(RootError) as caught:
        check_root(root, allow_ephemeral=True)
    assert caught.value.code == "root_unsafe" and caught.value.fixable
    assert "--fix-permissions" in str(caught.value) and f"{mode:04o}" in str(caught.value)
    assert _mode(root) == mode  # a plain check never changes anything


@pytest.mark.parametrize("mode", [0o700, 0o500, 0o600 | 0o100])
def test_owner_only_modes_pass(tmp_path, mode) -> None:
    root = tmp_path / "root"
    root.mkdir()
    root.chmod(mode)
    try:
        assert check_root(root, allow_ephemeral=True).mode == mode
    finally:
        root.chmod(0o700)


def test_fix_permissions_narrows_but_never_widens(tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    root.chmod(0o755)
    report = check_root(root, fix_permissions=True, allow_ephemeral=True)
    assert report.fixed and _mode(root) == 0o700
    root.chmod(0o500)
    assert not check_root(root, fix_permissions=True, allow_ephemeral=True).fixed
    assert _mode(root) == 0o500
    root.chmod(0o700)


def test_root_owned_by_someone_else_is_refused_and_not_fixable(tmp_path, monkeypatch) -> None:
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(root).st_uid + 1)
    with pytest.raises(RootError) as caught:
        check_root(root, fix_permissions=True, allow_ephemeral=True)
    assert caught.value.code == "root_wrong_owner" and not caught.value.fixable


def test_symlink_to_a_temporary_location_is_refused(tmp_path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(target)
    # allow_ephemeral skips the location refusals, so build an "ephemeral" target by prefix instead.
    original = durable.EPHEMERAL_PREFIXES
    durable.EPHEMERAL_PREFIXES = (str(target.resolve()),)
    try:
        with pytest.raises(RootError) as caught:
            check_root(link)
    finally:
        durable.EPHEMERAL_PREFIXES = original
    assert caught.value.code == "root_symlink_unexpected"


def test_symlink_to_a_private_persistent_directory_is_accepted_and_checked_at_the_target(tmp_path) -> None:
    target = tmp_path / "real"
    target.mkdir(mode=0o755)
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(RootError) as caught:  # the target's mode is what counts, not the link's
        check_root(link, allow_ephemeral=True)
    assert caught.value.code == "root_unsafe"
    target.chmod(0o700)
    report = check_root(link, allow_ephemeral=True)
    assert report.symlink and report.resolved == target.resolve()


def test_temporary_and_memory_backed_roots_are_refused_unless_allowed(tmp_path, monkeypatch) -> None:
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    with monkeypatch.context() as filesystem:
        filesystem.setattr(durable, "_is_ephemeral", lambda path: False)
        filesystem.setattr(durable, "_filesystem_type", lambda path: "tmpfs")
        with pytest.raises(RootError) as caught:
            check_root(root)
        assert caught.value.code == "root_ephemeral" and "tmpfs" in str(caught.value)
        assert check_root(root, allow_ephemeral=True).path == root
    monkeypatch.setattr(durable, "_is_ephemeral", lambda path: path == root.resolve())
    with pytest.raises(RootError) as caught:
        check_root(root, create=False)
    assert caught.value.code == "root_ephemeral" and "temporary directory" in str(caught.value)


def test_writable_ancestor_without_sticky_bit_is_refused(tmp_path, monkeypatch) -> None:
    parent = tmp_path / "shared"
    parent.mkdir()
    root = parent / "root"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(durable, "_filesystem_type", lambda path: "ext4")
    monkeypatch.setattr(durable, "_is_ephemeral", lambda path: False)
    parent.chmod(0o777)
    try:
        with pytest.raises(RootError) as caught:
            check_root(root)
        assert caught.value.code == "root_ancestor_writable" and str(parent) in str(caught.value)
        parent.chmod(0o777 | stat.S_ISVTX)
        assert check_root(root).path == root
    finally:
        parent.chmod(0o700)


def test_host_config_root_key_is_read(tmp_path) -> None:
    config = tmp_path / "host.yaml"
    config.write_text("host_config_version: 1\nroot: ~/custom-orchid\nplatforms: {}\n")
    assert durable.load_host_root_setting(config) == {"root": "~/custom-orchid"}
    assert durable.load_host_root_setting(tmp_path / "missing.yaml") == {}


# --- orchidctl init ---------------------------------------------------------------------------


def test_orchidctl_init_creates_then_verifies_then_fixes(tmp_path, capsys) -> None:
    root = tmp_path / "orchid-home"
    assert cli.main(["init", "--root", str(root), "--json"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["created"] is True and created["mode"] == "0700"
    assert (root / "state" / "orchid.db").exists() and (root / "mirrors").is_dir()

    assert cli.main(["init", "--root", str(root), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["created"] is False

    root.chmod(0o755)
    assert cli.main(["init", "--root", str(root), "--json"]) == service.EXIT_ROOT
    refused = json.loads(capsys.readouterr().out)
    assert refused["code"] == "root_unsafe" and "--fix-permissions" in refused["message"]
    assert _mode(root) == 0o755

    assert cli.main(["init", "--root", str(root), "--fix-permissions", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["fixed"] is True and _mode(root) == 0o700


def test_every_command_refuses_a_loose_root_before_touching_state(tmp_path, capsys) -> None:
    root = tmp_path / "orchid-home"
    root.mkdir(mode=0o700)
    root.chmod(0o750)
    assert cli.main(["list", "--root", str(root), "--json"]) == service.EXIT_ROOT
    assert json.loads(capsys.readouterr().out)["code"] == "root_unsafe"
    assert not (root / "state").exists()


def test_explicit_root_in_a_temporary_directory_keeps_working(tmp_path, capsys) -> None:
    assert cli.main(["list", "--root", str(tmp_path / "anywhere"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["tasks"] == []


@pytest.mark.skipif(sys.platform != "darwin" and not sys.platform.startswith("linux"), reason="unix only")
def test_explicit_db_path_outside_the_root_still_works(tmp_path, capsys) -> None:
    db = tmp_path / "elsewhere" / "custom.db"
    assert cli.main(["list", "--root", str(tmp_path / "home"), "--db", str(db), "--json"]) == 0
    assert db.exists()


def test_layout_dirs_made_loose_by_an_older_version_are_narrowed_not_refused(tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    (root / "state").mkdir(mode=0o755)
    ensure_layout(root)
    assert _mode(root / "state") == 0o700


def test_symlinked_layout_dir_is_refused(tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    (tmp_path / "other").mkdir()
    (root / "state").symlink_to(tmp_path / "other")
    with pytest.raises(RootError) as caught:
        ensure_layout(root)
    assert caught.value.code == "root_layout_unsafe"
