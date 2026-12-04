"""Boot identity: tells recovery whether the host rebooted since Orchid last looked.

A pid, a process group and a process start time mean nothing across a reboot, so a job
journalled as running by a previous boot is gone by construction. Linux reads the kernel's
boot id; macOS has no boot id, so the boot time (``kern.boottime`` seconds) stands in.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path


def boot_identity() -> str:
    """A string that changes on every reboot and is stable within a boot."""

    if sys.platform.startswith("linux"):
        try:
            return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
        except OSError:
            pass
    try:
        result = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=5,
            stdin=subprocess.DEVNULL,
        )
        match = re.search(r"sec\s*=\s*(\d+)", result.stdout)
        if match:
            return f"boottime-{match.group(1)}"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "unknown"


def read_boot_marker(path: str | os.PathLike[str]) -> str | None:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8")).get("boot_identity")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and value else None


def write_boot_marker(path: str | os.PathLike[str], identity: str) -> None:
    target = Path(path)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps({"boot_identity": identity}, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, target)
