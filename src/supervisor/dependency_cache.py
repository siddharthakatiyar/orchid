"""Per-project shared dependency caches for worktree test runs.

Each project gets isolated, private (``0700``) cache directories under the durable root
(``<root>/caches/<project_key>/<ecosystem>/<lockfile_hash>``), keyed by the SHA-256 of the worktree's lockfiles.
The cache paths are exposed to test processes via standard environment variables:

* ``uv``  -> ``UV_CACHE_DIR``
* ``pip`` -> ``PIP_CACHE_DIR``
* ``npm`` -> ``npm_config_cache``

When running inside a Bubblewrap sandbox (``bwrap_test_command`` / ``CacheLease.bwrap_args``), ONLY each active
cache leaf directory is bind-mounted read-write (at ``/orchid-cache/<ecosystem>``); parent cache directories,
other projects' caches, ``$HOME``, and Orchid's durable state are never exposed.

Cache size per project is bounded by ``max_bytes`` with simple LRU eviction (protecting active entries).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from policy.dependency_cache import CACHE_ECOSYSTEMS, DEFAULT_CACHE_MAX_BYTES

ECOSYSTEM_ENV_VARS: Mapping[str, str] = {
    "uv": "UV_CACHE_DIR",
    "pip": "PIP_CACHE_DIR",
    "npm": "npm_config_cache",
}

# Ordered (primary_lockfiles, fallback_manifests) per ecosystem, relative to worktree root.
ECOSYSTEM_LOCKFILES: Mapping[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "uv": (("uv.lock",), ("pyproject.toml", "requirements.txt")),
    "pip": (
        ("requirements.txt", "requirements-dev.txt", "requirements-test.txt", "poetry.lock", "pdm.lock", "Pipfile.lock"),
        ("pyproject.toml", "setup.cfg", "setup.py"),
    ),
    "npm": (("package-lock.json", "npm-shrinkwrap.json"), ("package.json",)),
}

CONTAINER_CACHE_ROOT = "/orchid-cache"
MAX_LOCKFILE_BYTES = 16 * 1024 * 1024  # 16 MiB safety cap when hashing lockfiles
_PROJECT_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_LOCK_KEY_RE = re.compile(r"^[0-9a-f]{16}$|^default$")
_LRU_FILENAME = ".lru.json"
_LOCK_FILENAME = ".cache.lock"


class DependencyCacheError(RuntimeError):
    """Fail-closed error when a cache directory fails ownership, permission, or symlink checks."""


@dataclass(frozen=True)
class CacheMount:
    """One read-write bind mount for a single cache leaf directory inside a test sandbox."""

    ecosystem: str
    env_var: str
    host_path: Path
    container_path: str
    read_only: bool = False


@dataclass(frozen=True)
class CacheEntry:
    ecosystem: str
    env_var: str
    lockfile_hash: str
    lockfiles: tuple[str, ...]
    host_path: Path
    container_path: str

    @property
    def entry_key(self) -> str:
        return f"{self.ecosystem}/{self.lockfile_hash}"


@dataclass(frozen=True)
class CacheLease:
    """Prepared cache directories for one test execution."""

    project_id: str
    project_key: str
    entries: tuple[CacheEntry, ...]

    @property
    def env(self) -> dict[str, str]:
        """Environment variables for local worktree test runs (host paths)."""

        return {entry.env_var: str(entry.host_path) for entry in self.entries}

    @property
    def sandbox_env(self) -> dict[str, str]:
        """Environment variables inside a Bubblewrap test sandbox (container paths)."""

        return {entry.env_var: entry.container_path for entry in self.entries}

    @property
    def sandbox_mounts(self) -> tuple[CacheMount, ...]:
        """Read-write bind mounts: ONLY the active leaf cache dirs, never any parent or other host path."""

        return tuple(
            CacheMount(
                ecosystem=entry.ecosystem,
                env_var=entry.env_var,
                host_path=entry.host_path,
                container_path=entry.container_path,
                read_only=False,
            )
            for entry in self.entries
        )

    @property
    def protected_keys(self) -> frozenset[str]:
        return frozenset(entry.entry_key for entry in self.entries)

    def bwrap_args(self) -> list[str]:
        """Bubblewrap ``--bind`` + ``--setenv`` arguments mounting ONLY the active cache leaf directories RW."""

        args: list[str] = []
        for mount in self.sandbox_mounts:
            _assert_private_dir(mount.host_path)
            args.extend(["--bind", str(mount.host_path), mount.container_path])
            args.extend(["--setenv", mount.env_var, mount.container_path])
        return args

    def to_summary(self) -> dict[str, Any]:
        return {
            "project_key": self.project_key,
            "entries": {
                entry.ecosystem: {
                    "env_var": entry.env_var,
                    "lockfile_hash": entry.lockfile_hash,
                    "lockfiles": list(entry.lockfiles),
                }
                for entry in self.entries
            },
        }


@dataclass(frozen=True)
class PruneReport:
    project_key: str
    max_bytes: int
    bytes_before: int
    bytes_after: int
    evicted: tuple[str, ...]


def project_cache_key(project_id: str) -> str:
    """Safe, collision-resistant directory name derived from ``project_id`` (never allows path traversal)."""

    digest = hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:12]
    slug = _PROJECT_SLUG_RE.sub("-", project_id).strip("-._")[:48] or "project"
    return f"{slug}-{digest}"


def lockfile_key(worktree: Path, ecosystem: str) -> tuple[str, tuple[str, ...]]:
    """Compute ``(lockfile_hash, matched_files)`` for ``ecosystem`` inside ``worktree``.

    Follows no symlinks and refuses files outside ``worktree`` or over ``MAX_LOCKFILE_BYTES``.
    Returns ``("default", ())`` when no lockfile or manifest is present.
    """

    if ecosystem not in ECOSYSTEM_LOCKFILES:
        raise DependencyCacheError(f"unsupported cache ecosystem {ecosystem!r}")
    root = worktree.resolve()
    primary, fallback = ECOSYSTEM_LOCKFILES[ecosystem]

    def collect(names: Sequence[str]) -> list[tuple[str, Path]]:
        found: list[tuple[str, Path]] = []
        for name in names:
            candidate = root / name
            try:
                info = candidate.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                continue
            resolved = candidate.resolve()
            if root not in resolved.parents:
                continue
            if info.st_size > MAX_LOCKFILE_BYTES:
                continue
            found.append((name, resolved))
        return found

    matched = collect(primary) or collect(fallback)
    if not matched:
        return "default", ()
    digest = hashlib.sha256()
    for name, file_path in sorted(matched):
        digest.update(name.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(file_path.read_bytes())
        digest.update(b"\x00")
    return digest.hexdigest()[:16], tuple(name for name, _ in sorted(matched))


def _ensure_private_dir(path: Path) -> Path:
    """Create ``path`` (mode 0700) if missing and verify it is a real, user-owned, private directory."""

    if not os.path.lexists(path):
        path.mkdir(mode=0o700)
        os.chmod(path, 0o700)
    return _assert_private_dir(path)


def _assert_private_dir(path: Path) -> Path:
    if not path.is_absolute():
        raise DependencyCacheError(f"cache path must be absolute: {path}")
    try:
        info = path.lstat()
    except OSError as error:
        raise DependencyCacheError(f"cache directory unavailable: {path} ({error})") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise DependencyCacheError(f"cache path must be a real directory (not a symlink): {path}")
    if info.st_uid != os.getuid():
        raise DependencyCacheError(f"cache directory is not owned by current user: {path}")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise DependencyCacheError(f"cache directory has unsafe permissions ({stat.S_IMODE(info.st_mode):04o}): {path}")
    return path


def _tree_bytes(directory: Path) -> int:
    """Total regular-file bytes under ``directory``, never following symlinks."""

    total = 0
    for root, _dirs, files in os.walk(directory, followlinks=False):
        root_path = Path(root)
        for name in files:
            try:
                info = (root_path / name).lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def bwrap_test_command(
    bwrap_binary: str | Path,
    worktree: Path,
    command: Sequence[str],
    lease: CacheLease,
    *,
    readonly_system_paths: Sequence[str] = ("/usr", "/lib", "/lib64", "/bin", "/sbin"),
) -> list[str]:
    """Build a Bubblewrap test command exposing ONLY read-only system dirs, ``worktree``, and the active cache leaves.

    Never binds ``$HOME``, ``cache_root``, another project's cache, or Orchid's durable state.
    """

    bwrap = Path(bwrap_binary)
    if not bwrap.is_absolute() or bwrap.is_symlink():
        raise DependencyCacheError("bwrap_binary must be an absolute non-symlink path")
    wt = worktree.resolve()
    if wt.is_symlink() or not wt.is_dir():
        raise DependencyCacheError("worktree must be an existing directory")
    argv: list[str] = [
        str(bwrap),
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "PATH",
        "/usr/local/bin:/usr/bin:/bin",
    ]
    for sys_path in readonly_system_paths:
        if os.path.exists(sys_path):
            argv.extend(["--ro-bind", sys_path, sys_path])
    argv.extend(["--bind", str(wt), str(wt)])
    argv.extend(lease.bwrap_args())
    argv.extend(["--chdir", str(wt), "--", *command])
    return argv


class DependencyCacheManager:
    """Manages per-project lockfile-keyed dependency caches under the durable root with bounded LRU cleanup.

    Lazy on disk: creating the manager does not create ``cache_root`` until ``prepare()`` is called.
    """

    def __init__(
        self,
        cache_root: str | Path,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        raw = Path(cache_root)
        # Do not resolve the final component so a symlinked cache_root is caught and refused by _assert_private_dir.
        if not raw.is_absolute():
            raw = Path.cwd() / raw
        self.cache_root = raw.parent.resolve() / raw.name
        self.clock = clock

    def prepare(
        self,
        project_id: str,
        worktree: Path,
        *,
        ecosystems: Sequence[str] = CACHE_ECOSYSTEMS,
        max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
    ) -> CacheLease:
        """Prepare (and touch LRU timestamps for) lockfile-keyed cache directories for ``worktree``."""

        chosen = tuple(dict.fromkeys(ecosystems))
        for eco in chosen:
            if eco not in ECOSYSTEM_ENV_VARS:
                raise DependencyCacheError(f"unknown dependency cache ecosystem {eco!r}")

        self.cache_root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _ensure_private_dir(self.cache_root)
        proj_key = project_cache_key(project_id)
        with self._lock():
            proj_dir = _ensure_private_dir(self.cache_root / proj_key)
            lru = self._read_lru(proj_dir)
            now = float(self.clock())
            entries: list[CacheEntry] = []
            for eco in chosen:
                lock_hash, lockfiles = lockfile_key(worktree, eco)
                eco_dir = _ensure_private_dir(proj_dir / eco)
                leaf = _ensure_private_dir(eco_dir / lock_hash)
                entry = CacheEntry(
                    ecosystem=eco,
                    env_var=ECOSYSTEM_ENV_VARS[eco],
                    lockfile_hash=lock_hash,
                    lockfiles=lockfiles,
                    host_path=leaf,
                    container_path=f"{CONTAINER_CACHE_ROOT}/{eco}",
                )
                lru[entry.entry_key] = now
                entries.append(entry)
            self._write_lru(proj_dir, lru)
            lease = CacheLease(project_id=project_id, project_key=proj_key, entries=tuple(entries))
            # Evict stale unprotected entries before launch if already over budget.
            self._prune_locked(proj_dir, proj_key, max_bytes=max_bytes, protect=lease.protected_keys)
            return lease

    def prune(
        self,
        project_id: str,
        *,
        max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
        protect: Sequence[str] | frozenset[str] = (),
    ) -> PruneReport:
        """Evict least-recently-used unprotected cache entries for ``project_id`` until total size <= ``max_bytes``."""

        proj_key = project_cache_key(project_id)
        if not os.path.lexists(self.cache_root):
            return PruneReport(proj_key, max_bytes, 0, 0, ())
        _assert_private_dir(self.cache_root)
        with self._lock():
            proj_dir = self.cache_root / proj_key
            if not os.path.lexists(proj_dir):
                return PruneReport(proj_key, max_bytes, 0, 0, ())
            _assert_private_dir(proj_dir)
            return self._prune_locked(proj_dir, proj_key, max_bytes=max_bytes, protect=frozenset(protect))

    def _prune_locked(
        self,
        proj_dir: Path,
        proj_key: str,
        *,
        max_bytes: int,
        protect: frozenset[str],
    ) -> PruneReport:
        lru = self._read_lru(proj_dir)
        discovered: list[tuple[float, str, Path, int]] = []
        total = 0
        for eco in CACHE_ECOSYSTEMS:
            eco_dir = proj_dir / eco
            if not os.path.lexists(eco_dir):
                continue
            _assert_private_dir(eco_dir)
            for child in sorted(eco_dir.iterdir(), key=lambda p: p.name):
                if not _LOCK_KEY_RE.fullmatch(child.name):
                    continue
                _assert_private_dir(child)
                key = f"{eco}/{child.name}"
                size = _tree_bytes(child)
                total += size
                last_used = float(lru.get(key, child.lstat().st_mtime))
                discovered.append((last_used, key, child, size))

        before = total
        evicted: list[str] = []
        if total > max_bytes:
            # Sort oldest first; deterministic tie-breaker on entry key.
            for _last_used, key, leaf_path, size in sorted(discovered, key=lambda item: (item[0], item[1])):
                if total <= max_bytes:
                    break
                if key in protect:
                    continue
                _assert_private_dir(leaf_path)
                if proj_dir not in leaf_path.resolve().parents:
                    raise DependencyCacheError(f"refusing to remove path outside project cache: {leaf_path}")
                shutil.rmtree(leaf_path)
                lru.pop(key, None)
                total -= size
                evicted.append(key)
        # Drop stale LRU entries whose directories no longer exist.
        live_keys = {key for _, key, _, _ in discovered} - set(evicted)
        cleaned_lru = {key: ts for key, ts in lru.items() if key in live_keys}
        self._write_lru(proj_dir, cleaned_lru)
        return PruneReport(proj_key, max_bytes, before, total, tuple(evicted))

    def _lock(self):
        return _FileLock(self.cache_root / _LOCK_FILENAME)

    @staticmethod
    def _read_lru(proj_dir: Path) -> dict[str, float]:
        path = proj_dir / _LRU_FILENAME
        if not os.path.lexists(path):
            return {}
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise DependencyCacheError(f"cache LRU index must be a regular file: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(k): float(v)
            for k, v in data.items()
            if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)
        }

    @staticmethod
    def _write_lru(proj_dir: Path, data: Mapping[str, float]) -> None:
        target = proj_dir / _LRU_FILENAME
        tmp = proj_dir / f"{_LRU_FILENAME}.{os.getpid()}.tmp"
        payload = json.dumps(dict(sorted(data.items())), sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        os.replace(tmp, target)


class _FileLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def __enter__(self) -> _FileLock:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        self._fd = os.open(self.path, flags, 0o600)
        fcntl.flock(self._fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
