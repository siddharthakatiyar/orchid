"""The durable root: where Orchid keeps its state, and the startup check that vets it.

Everything Orchid must not lose (SQLite state, process and worktree journals, bare mirrors, task
worktrees, logs) lives under one private directory, ``~/.orchid`` by default. This module resolves
that directory and refuses to use it unless it is private to the current user:

* owned by the current user, mode ``0700`` or tighter (no group or other bits);
* not a symlink that leads somewhere unexpected (a temporary directory, or a target that fails
  the same checks);
* not on a memory-backed filesystem (``tmpfs``/``ramfs``), which a reboot empties;
* no ancestor that another user could rename it out from under (group- or world-writable
  without the sticky bit).

``check_root`` only reports. ``fix_root_permissions`` repairs the one thing that is safe to repair
(the mode of a directory the current user already owns) and refuses everything else.
"""

from __future__ import annotations

import os
import pwd
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT_ENV = "ORCHID_HOME"
HOST_CONFIG_ROOT_KEY = "root"
# Directories whose contents the OS or other users may clear or replace.
EPHEMERAL_PREFIXES = ("/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp", "/dev/shm", "/run", "/var/run")
MEMORY_FILESYSTEMS = frozenset({"tmpfs", "ramfs"})

# Subdirectories created under the root. Names are part of the on-disk layout (docs/DURABLE_ROOT.md).
LAYOUT = ("state", "journals", "mirrors", "worktrees", "logs", "caches")


class RootError(RuntimeError):
    """The durable root is unusable. ``code`` is stable; ``fixable`` means ``--fix-permissions`` helps."""

    def __init__(self, code: str, message: str, *, fixable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.fixable = fixable


@dataclass(frozen=True)
class RootReport:
    path: Path
    resolved: Path
    mode: int
    owner_uid: int
    symlink: bool
    created: bool = False
    fixed: bool = False

    def to_json(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "resolved": str(self.resolved),
            "mode": format(self.mode, "04o"),
            "owner_uid": self.owner_uid,
            "symlink": self.symlink,
            "created": self.created,
            "fixed": self.fixed,
        }


def passwd_home() -> Path:
    """The account's home from the passwd database, not ``$HOME`` (which sandboxes rewrite)."""

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def default_root() -> Path:
    return passwd_home() / ".orchid"


def _expand(value: str) -> Path:
    path = Path(value.replace("~", str(passwd_home()), 1) if value.startswith("~") else value)
    return path if path.is_absolute() else Path.cwd() / path


def resolve_root(
    explicit: str | os.PathLike[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    host_config: Mapping[str, object] | None = None,
) -> Path:
    """``explicit`` > ``$ORCHID_HOME`` > host config ``root`` > ``~/.orchid``.

    An explicit path is honoured as given (made absolute); nothing here silently substitutes
    another location.
    """

    env = os.environ if environ is None else environ
    if explicit is not None:
        return _expand(os.fspath(explicit))
    if env.get(ROOT_ENV):
        return _expand(env[ROOT_ENV])
    configured = (host_config or {}).get(HOST_CONFIG_ROOT_KEY)
    if isinstance(configured, str) and configured.strip():
        return _expand(configured.strip())
    return default_root()


def load_host_root_setting(path: str | os.PathLike[str] | None = None) -> Mapping[str, object]:
    """The optional top-level ``root:`` key of ``config/host.yaml`` (empty when absent or unreadable)."""

    from ruamel.yaml import YAML

    from .platform import DEFAULT_HOST_CONFIG, HOST_CONFIG_ENV

    source = Path(path or os.environ.get(HOST_CONFIG_ENV) or DEFAULT_HOST_CONFIG)
    try:
        document = YAML(typ="safe").load(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(document, Mapping) and isinstance(document.get(HOST_CONFIG_ROOT_KEY), str):
        return {HOST_CONFIG_ROOT_KEY: document[HOST_CONFIG_ROOT_KEY]}
    return {}


def _is_ephemeral(path: Path) -> bool:
    text = str(path)
    return any(text == prefix or text.startswith(prefix + "/") for prefix in EPHEMERAL_PREFIXES)


def _filesystem_type(path: Path) -> str | None:
    """Filesystem type of the mount containing ``path`` (Linux ``/proc/self/mountinfo``); ``None`` if unknown."""

    if not sys.platform.startswith("linux"):
        return None
    try:
        best, fstype = "", None
        target = str(path)
        for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
            left, _, right = line.partition(" - ")
            fields = left.split()
            mountpoint = fields[4].replace("\\040", " ")
            if (target == mountpoint or target.startswith(mountpoint.rstrip("/") + "/")) and len(mountpoint) > len(best):
                best, fstype = mountpoint, right.split()[0]
        return fstype
    except (OSError, IndexError):
        return None


def _unsafe_ancestor(path: Path) -> Path | None:
    for ancestor in path.parents:
        try:
            info = ancestor.stat()
        except OSError:
            continue
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            return ancestor
    return None


def check_root(
    path: str | os.PathLike[str],
    *,
    allow_ephemeral: bool = False,
    create: bool = False,
    fix_permissions: bool = False,
) -> RootReport:
    """Vet ``path`` as the durable root; raise ``RootError`` with the reason and the remedy.

    ``create`` makes a missing root (mode ``0700``). ``fix_permissions`` narrows the mode of a root
    the current user owns; it never changes ownership, follows an unexpected symlink or relaxes a check.
    ``allow_ephemeral`` is for tests and throwaway demos: it skips the temporary-directory and
    memory-filesystem refusals only.
    """

    root = Path(path)
    if not root.is_absolute():
        root = Path.cwd() / root
    created = False
    if not os.path.lexists(root):
        if not create:
            raise RootError("root_missing", f"durable root {root} does not exist; run: orchidctl init")
        try:
            root.parent.mkdir(parents=True, exist_ok=True)
            root.mkdir(mode=0o700)
        except OSError as error:
            raise RootError("root_unusable", f"cannot create durable root {root}: {error.strerror}") from None
        os.chmod(root, 0o700)  # mkdir honours the umask; the root must be exactly private
        created = True

    is_link = root.is_symlink()
    resolved = root.resolve()
    if is_link and not allow_ephemeral and _is_ephemeral(resolved):
        raise RootError(
            "root_symlink_unexpected",
            f"durable root {root} is a symlink to {resolved}, a temporary location the OS may clear; "
            "point it at a persistent private directory",
        )
    if not resolved.is_dir():
        raise RootError("root_not_directory", f"durable root {resolved} is not a directory")
    if not allow_ephemeral:
        if _is_ephemeral(resolved):
            raise RootError(
                "root_ephemeral",
                f"durable root {resolved} is under a temporary directory that is cleared on reboot; "
                "use a persistent path such as ~/.orchid",
            )
        fstype = _filesystem_type(resolved)
        if fstype in MEMORY_FILESYSTEMS:
            raise RootError(
                "root_ephemeral",
                f"durable root {resolved} is on {fstype}, which is emptied on reboot; use a persistent filesystem",
            )

    info = resolved.stat()
    if info.st_uid != os.getuid():
        raise RootError(
            "root_wrong_owner",
            f"durable root {resolved} is owned by uid {info.st_uid}, not the current user (uid {os.getuid()}); "
            "Orchid will not use a directory another account controls",
        )
    fixed = False
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        if not fix_permissions:
            raise RootError(
                "root_unsafe",
                f"durable root {resolved} has mode {mode:04o}; it must be 0700 or tighter. "
                f"Run: orchidctl init --fix-permissions (or chmod 700 {resolved})",
                fixable=True,
            )
        os.chmod(resolved, mode & 0o700)
        mode, fixed = stat.S_IMODE(resolved.stat().st_mode), True
    ancestor = _unsafe_ancestor(resolved)
    if ancestor is not None and not allow_ephemeral:
        raise RootError(
            "root_ancestor_writable",
            f"{ancestor}, which contains the durable root, is group- or world-writable without the sticky bit; "
            "another user could replace the root. Tighten it or choose another root",
        )
    return RootReport(root, resolved, mode, info.st_uid, is_link, created=created, fixed=fixed)


def ensure_layout(root: str | os.PathLike[str]) -> dict[str, Path]:
    """Create the standard subdirectories (``0700``) under an already vetted root.

    Subdirectories are only reachable through the private root, so a looser mode on one that an earlier
    version created (``state/`` was made with the default umask) is narrowed in place rather than refused.
    A symlinked or foreign-owned subdirectory is refused.
    """

    base = Path(root)
    paths: dict[str, Path] = {}
    for name in LAYOUT:
        child = base / name
        child.mkdir(mode=0o700, exist_ok=True)
        info = child.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise RootError(
                "root_layout_unsafe",
                f"{child} must be a real directory owned by the current user (not a symlink)",
            )
        if stat.S_IMODE(info.st_mode) & 0o077:
            os.chmod(child, stat.S_IMODE(info.st_mode) & 0o700)
        paths[name] = child
    return paths
