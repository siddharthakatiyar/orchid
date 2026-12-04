"""Shared pytest configuration.

``linux_only`` marks tests that need the qualified Linux host: a systemd user manager,
Bubblewrap, AppArmor, ``/proc`` cgroups, or the host-pinned native fixtures. They are skipped
(never deleted) on other platforms; the Linux host still runs every one of them.
"""

import sys

import pytest

LINUX_ONLY_REASON = (
    "linux_only: needs the qualified Linux host (systemd user manager, Bubblewrap, AppArmor, "
    "/proc cgroups or host-pinned native fixtures)"
)


def pytest_configure(config):
    config.addinivalue_line("markers", "linux_only: skipped on non-Linux hosts (see tests/conftest.py)")


def pytest_collection_modifyitems(config, items):
    if sys.platform.startswith("linux"):
        return
    skip = pytest.mark.skip(reason=LINUX_ONLY_REASON)
    for item in items:
        if item.get_closest_marker("linux_only"):
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def _native_test_root(tmp_path_factory):
    """Keep native-fixture scratch dirs out of ``$HOME`` off Linux.

    Several tests default ``ORCHID_NATIVE_TEST_ROOT`` to the home directory, which the Linux
    host's sandbox profiles expect. Elsewhere that default only litters ``~`` with
    ``.orchid-*``/``supervisor-*``/``d41-*``/``d42-*`` dirs, so point it at pytest's managed
    temp dir (pruned automatically) unless the caller set it explicitly.
    """
    import os

    if sys.platform.startswith("linux") or os.environ.get("ORCHID_NATIVE_TEST_ROOT"):
        yield
        return
    root = tmp_path_factory.mktemp("native-root")
    os.environ["ORCHID_NATIVE_TEST_ROOT"] = str(root)
    try:
        yield
    finally:
        os.environ.pop("ORCHID_NATIVE_TEST_ROOT", None)
