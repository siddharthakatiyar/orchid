"""Per-project, stage-isolated shared dependency caches for worktree test runs.

Each project gets isolated, private (``0700``) cache directories under the durable root
(``<root>/caches/<project_key>/<stage>/<ecosystem>/<lockfile_hash>``), keyed by verification stage
(``candidate`` vs ``integration``) and the SHA-256 of the worktree's lockfiles. Keying by stage ensures
untrusted candidate-stage test runs never share a writable cache leaf with ``INTEGRATION``.

The cache paths are exposed to local worktree test processes via standard environment variables:

* ``uv``  -> ``UV_CACHE_DIR``
* ``pip`` -> ``PIP_CACHE_DIR``
* ``npm`` -> ``npm_config_cache``

Cache size per project is bounded by ``max_bytes`` with LRU eviction. Active runs hold per-project lease files
under ``<project_key>/.leases/`` (guarded by an ``flock`` lock) so concurrent pruning skips actively leased
leaves; leases left behind by crashed processes are reaped via PID liveness and TTL/mtime staleness checks.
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
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from policy.dependency_cache import CACHE_ECOSYSTEMS, DEFAULT_CACHE_MAX_BYTES

CACHE_STAGES = ("candidate", "integration")
DEFAULT_LEASE_TTL_SECONDS = 7200.0  # 2 hours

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

MAX_LOCKFILE_BYTES = 16 * 1024 * 1024  # 16 MiB safety cap when hashing lockfiles
_PROJECT_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_LOCK_KEY_RE = re.compile(r"^[0-9a-f]{16}$|^default$")
_LEASE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_LRU_FILENAME = ".lru.json"
_LOCK_FILENAME = ".cache.lock"
_LEASES_DIRNAME = ".leases"


class DependencyCacheError(RuntimeError):
    """Fail-closed error when a cache directory fails ownership, permission, or symlink checks."""


@dataclass(frozen=True)
class CacheEntry:
    stage: str
    ecosystem: str
    env_var: str
    lockfile_hash: str
    lockfiles: tuple[str, ...]
    host_path: Path

    @property
    def entry_key(self) -> str:
        return f"{self.stage}/{self.ecosystem}/{self.lockfile_hash}"


@dataclass(frozen=True)
class CacheLease:
    """Prepared cache directories and active lease token for one test execution."""

    project_id: str
    project_key: str
    stage: str
    entries: tuple[CacheEntry, ...]
    lease_id: str = ""

    @property
    def env(self) -> dict[str, str]:
        """Environment variables for local worktree test runs (host paths)."""

        return {entry.env_var: str(entry.host_path) for entry in self.entries}

    @property
    def protected_keys(self) -> frozenset[str]:
        return frozenset(entry.entry_key for entry in self.entries)

    def to_summary(self) -> dict[str, Any]:
        return {
            "project_key": self.project_key,
            "stage": self.stage,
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


def _force_rmtree(path: Path, *, expected_parent: Path) -> None:
    """Remove a real, user-owned leaf directory without following symlinks, even if its permissions were altered."""

    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise DependencyCacheError(f"refusing to rmtree non-directory or symlink: {path}")
    if info.st_uid != os.getuid():
        raise DependencyCacheError(f"refusing to rmtree foreign-owned directory: {path}")
    resolved_parent = expected_parent.resolve()
    if path.parent.resolve() != resolved_parent or resolved_parent not in path.resolve().parents:
        raise DependencyCacheError(f"refusing to remove path outside expected parent: {path}")
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    for root, dirs, _files in os.walk(path, topdown=True, followlinks=False):
        root_path = Path(root)
        for name in dirs:
            sub = root_path / name
            try:
                sub_info = sub.lstat()
                if stat.S_ISDIR(sub_info.st_mode) and not stat.S_ISLNK(sub_info.st_mode) and sub_info.st_uid == os.getuid():
                    os.chmod(sub, 0o700)
            except OSError:
                pass
    shutil.rmtree(path)


def _ensure_private_leaf(leaf: Path, *, eco_dir: Path) -> Path:
    """Ensure ``leaf`` is a private 0700 directory; self-heal user-owned permission tampering by rebuilding it."""

    if not os.path.lexists(leaf):
        leaf.mkdir(mode=0o700)
        os.chmod(leaf, 0o700)
        return _assert_private_dir(leaf)
    try:
        info = leaf.lstat()
    except OSError as error:
        raise DependencyCacheError(f"cache leaf unavailable: {leaf} ({error})") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise DependencyCacheError(f"cache path must be a real directory (not a symlink): {leaf}")
    if info.st_uid != os.getuid():
        raise DependencyCacheError(f"cache directory is not owned by current user: {leaf}")
    if stat.S_IMODE(info.st_mode) != 0o700:
        _force_rmtree(leaf, expected_parent=eco_dir)
        leaf.mkdir(mode=0o700)
        os.chmod(leaf, 0o700)
    return _assert_private_dir(leaf)


def _pid_alive(pid: int) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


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


class DependencyCacheManager:
    """Manages per-project, stage-isolated dependency caches under the durable root with bounded LRU cleanup.

    Lazy on disk: creating the manager does not create ``cache_root`` until ``prepare()`` is called.
    """

    def __init__(
        self,
        cache_root: str | Path,
        *,
        clock: Callable[[], float] = time.time,
        lease_ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
    ) -> None:
        raw = Path(cache_root)
        # Do not resolve the final component so a symlinked cache_root is caught and refused by _assert_private_dir.
        if not raw.is_absolute():
            raw = Path.cwd() / raw
        self.cache_root = raw.parent.resolve() / raw.name
        self.clock = clock
        self.lease_ttl_seconds = float(lease_ttl_seconds)

    def prepare(
        self,
        project_id: str,
        worktree: Path,
        *,
        stage: str = "candidate",
        ecosystems: Sequence[str] = CACHE_ECOSYSTEMS,
        max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
    ) -> CacheLease:
        """Prepare (and acquire an active lease on) stage- and lockfile-keyed cache directories for ``worktree``."""

        if stage not in CACHE_STAGES:
            raise DependencyCacheError(f"unknown dependency cache stage {stage!r}")
        chosen = tuple(dict.fromkeys(ecosystems))
        for eco in chosen:
            if eco not in ECOSYSTEM_ENV_VARS:
                raise DependencyCacheError(f"unknown dependency cache ecosystem {eco!r}")

        self.cache_root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _ensure_private_dir(self.cache_root)
        proj_key = project_cache_key(project_id)
        with self._lock():
            proj_dir = _ensure_private_dir(self.cache_root / proj_key)
            stage_dir = _ensure_private_dir(proj_dir / stage)
            lru = self._read_lru(proj_dir)
            now = float(self.clock())
            entries: list[CacheEntry] = []
            for eco in chosen:
                lock_hash, lockfiles = lockfile_key(worktree, eco)
                eco_dir = _ensure_private_dir(stage_dir / eco)
                leaf = _ensure_private_leaf(eco_dir / lock_hash, eco_dir=eco_dir)
                entry = CacheEntry(
                    stage=stage,
                    ecosystem=eco,
                    env_var=ECOSYSTEM_ENV_VARS[eco],
                    lockfile_hash=lock_hash,
                    lockfiles=lockfiles,
                    host_path=leaf,
                )
                lru[entry.entry_key] = now
                entries.append(entry)
            self._write_lru(proj_dir, lru)
            lease_id = f"{os.getpid()}-{uuid.uuid4().hex[:12]}"
            lease = CacheLease(
                project_id=project_id,
                project_key=proj_key,
                stage=stage,
                entries=tuple(entries),
                lease_id=lease_id,
            )
            self._write_lease_locked(proj_dir, lease, now)
            # Evict stale unprotected/unleased entries before launch if already over budget.
            self._prune_locked(proj_dir, proj_key, max_bytes=max_bytes, protect=lease.protected_keys)
            return lease

    def release(self, lease: CacheLease) -> None:
        """Release a previously acquired ``CacheLease`` so its leaves can be evicted when no longer used."""

        if not lease.lease_id or not _LEASE_ID_RE.fullmatch(lease.lease_id):
            return
        if not os.path.lexists(self.cache_root):
            return
        _assert_private_dir(self.cache_root)
        with self._lock():
            leases_dir = self.cache_root / lease.project_key / _LEASES_DIRNAME
            if not os.path.lexists(leases_dir):
                return
            target = leases_dir / f"{lease.lease_id}.json"
            try:
                info = target.lstat()
            except OSError:
                return
            if stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode):
                try:
                    target.unlink()
                except OSError:
                    pass

    def prune(
        self,
        project_id: str,
        *,
        max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
        protect: Sequence[str] | frozenset[str] = (),
    ) -> PruneReport:
        """Evict least-recently-used unprotected and unleased cache entries until total size <= ``max_bytes``."""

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
        now = float(self.clock())
        active_leased = self._active_lease_keys_locked(proj_dir, now)
        effective_protect = protect | active_leased
        lru = self._read_lru(proj_dir)
        discovered: list[tuple[float, str, Path, Path, int]] = []
        evicted: list[str] = []
        total = 0

        for stage in CACHE_STAGES:
            stage_dir = proj_dir / stage
            if not os.path.lexists(stage_dir):
                continue
            _assert_private_dir(stage_dir)
            for eco in CACHE_ECOSYSTEMS:
                eco_dir = stage_dir / eco
                if not os.path.lexists(eco_dir):
                    continue
                _assert_private_dir(eco_dir)
                for child in sorted(eco_dir.iterdir(), key=lambda p: p.name):
                    if not _LOCK_KEY_RE.fullmatch(child.name):
                        continue
                    key = f"{stage}/{eco}/{child.name}"
                    try:
                        info = child.lstat()
                    except OSError:
                        continue
                    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                        # Never follow symlinks or touch foreign entries, and never let one bad leaf brick pruning.
                        continue
                    if stat.S_IMODE(info.st_mode) != 0o700:
                        if key in effective_protect:
                            # Self-heal permissions on an active leaf in place rather than aborting.
                            try:
                                os.chmod(child, 0o700)
                            except OSError:
                                continue
                        else:
                            # Self-heal an inactive tampered leaf by removing it cleanly.
                            try:
                                _force_rmtree(child, expected_parent=eco_dir)
                                lru.pop(key, None)
                                evicted.append(key)
                            except (DependencyCacheError, OSError):
                                pass
                            continue
                    size = _tree_bytes(child)
                    total += size
                    last_used = float(lru.get(key, info.st_mtime))
                    discovered.append((last_used, key, child, eco_dir, size))

        before = total
        if total > max_bytes:
            # Sort oldest first; deterministic tie-breaker on entry key.
            for _last_used, key, leaf_path, eco_dir, size in sorted(discovered, key=lambda item: (item[0], item[1])):
                if total <= max_bytes:
                    break
                if key in effective_protect:
                    continue
                if proj_dir not in leaf_path.resolve().parents:
                    raise DependencyCacheError(f"refusing to remove path outside project cache: {leaf_path}")
                _force_rmtree(leaf_path, expected_parent=eco_dir)
                lru.pop(key, None)
                total -= size
                evicted.append(key)
        # Drop stale LRU entries whose directories no longer exist.
        live_keys = {key for _, key, _, _, _ in discovered} - set(evicted)
        cleaned_lru = {key: ts for key, ts in lru.items() if key in live_keys}
        self._write_lru(proj_dir, cleaned_lru)
        return PruneReport(proj_key, max_bytes, before, total, tuple(evicted))

    def _write_lease_locked(self, proj_dir: Path, lease: CacheLease, now: float) -> None:
        leases_dir = _ensure_private_dir(proj_dir / _LEASES_DIRNAME)
        target = leases_dir / f"{lease.lease_id}.json"
        tmp = leases_dir / f"{lease.lease_id}.tmp"
        payload = (
            json.dumps(
                {
                    "lease_id": lease.lease_id,
                    "pid": os.getpid(),
                    "created_at": now,
                    "keys": sorted(lease.protected_keys),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        os.replace(tmp, target)

    def _active_lease_keys_locked(self, proj_dir: Path, now: float) -> frozenset[str]:
        leases_dir = proj_dir / _LEASES_DIRNAME
        if not os.path.lexists(leases_dir):
            return frozenset()
        try:
            _assert_private_dir(leases_dir)
        except DependencyCacheError:
            return frozenset()
        active: set[str] = set()
        use_mtime = self.clock is time.time
        for entry in sorted(leases_dir.iterdir(), key=lambda p: p.name):
            if not entry.name.endswith(".json"):
                continue
            try:
                info = entry.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                continue
            stale = False
            keys: list[str] = []
            try:
                doc = json.loads(entry.read_text(encoding="utf-8"))
                if not isinstance(doc, dict):
                    stale = True
                else:
                    pid = doc.get("pid")
                    created_at = doc.get("created_at")
                    raw_keys = doc.get("keys")
                    if (
                        not isinstance(pid, int)
                        or isinstance(pid, bool)
                        or not _pid_alive(pid)
                        or not isinstance(created_at, (int, float))
                        or isinstance(created_at, bool)
                        or not isinstance(raw_keys, list)
                        or not all(isinstance(k, str) for k in raw_keys)
                    ):
                        stale = True
                    elif (now - float(created_at)) > self.lease_ttl_seconds:
                        stale = True
                    elif use_mtime and (now - float(info.st_mtime)) > self.lease_ttl_seconds:
                        stale = True
                    else:
                        keys = list(raw_keys)
            except (OSError, ValueError):
                stale = True
            if stale:
                try:
                    entry.unlink()
                except OSError:
                    pass
            else:
                active.update(keys)
        return frozenset(active)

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
