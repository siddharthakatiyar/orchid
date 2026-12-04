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
