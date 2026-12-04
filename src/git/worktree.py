"""Safe, recoverable Git worktree management.

This module deliberately keeps its small ownership journal in ``.git``.  The
journal is a recovery aid, not task state: callers must persist the returned
record before dispatching a worker.  Keeping it out of the checked-out tree
also means creating a worker worktree never edits the default branch.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path


class WorktreeError(RuntimeError):
    """Base error for an unsafe or failed Git worktree operation."""


class ActiveWorktreeOwnerError(WorktreeError):
    """Raised when another active owner already holds a task worktree."""


class WorktreeStaleError(WorktreeError):
    """Raised when a recovered mapping no longer matches Git reality."""


class UnsafeWorktreeDeletionError(WorktreeError):
    """Raised instead of deleting a dirty, stale, foreign, or main worktree."""


@dataclass(frozen=True)
class WorktreeRecord:
    """The recoverable identity of a worker's isolated checkout."""

    task_id: str
    owner_id: str
    domain: str
    branch: str
    path: Path
    base_sha: str
    created_at: str

    @classmethod
    def from_json(cls, value: dict[str, object]) -> "WorktreeRecord":
        return cls(
            task_id=str(value["task_id"]),
            owner_id=str(value["owner_id"]),
            domain=str(value["domain"]),
            branch=str(value["branch"]),
            path=Path(str(value["path"])),
            base_sha=str(value["base_sha"]),
            created_at=str(value["created_at"]),
        )


@dataclass(frozen=True)
class WorktreeInfo:
    """Git-observed condition of a managed worktree."""

    record: WorktreeRecord
    exists: bool
    registered: bool
    clean: bool | None
    stale: bool
    head_sha: str | None
    reason: str | None = None


@dataclass(frozen=True)
class _GitWorktree:
    path: Path
    head_sha: str | None
    branch_ref: str | None
    prunable: bool


_DOMAIN_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
_TASK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_EXECUTION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}\Z")
_EXECUTION_ROLES = frozenset({"implement", "revise", "review", "integration"})


class WorktreeManager:
    """Create and safely retire one predictable worktree per task.

    Branches are always ``agent/<domain>/<task-id>`` and paths are always
    ``<repo>/.worktrees/<task-id>``.  Neither is caller-configurable, which
    makes accidental operations on the default checkout impossible.
    """

    def __init__(
        self,
        repo_path: str | Path,
        *,
        default_branch: str = "main",
        worktree_root: str | Path | None = None,
    ) -> None:
        """``worktree_root`` is only for bare mirrors, which have no checkout to hold ``.worktrees``."""

        self.repo_path = Path(repo_path).resolve()
        self.default_branch = default_branch
        self._ensure_repository()
        self.git_dir = Path(self._git("rev-parse", "--git-dir").strip())
        if not self.git_dir.is_absolute():
            self.git_dir = (self.repo_path / self.git_dir).resolve()
        self.worktree_root = Path(worktree_root) if worktree_root is not None else self.repo_path / ".worktrees"
        self._journal_dir = self.git_dir / "orchid-worktrees"

    def create_worktree(
        self,
        *,
        task_id: str,
        owner_id: str,
        domain: str,
        base_sha: str,
    ) -> WorktreeRecord:
        """Create or idempotently recover the task's isolated worktree.

        The ownership record is reserved atomically before Git is asked to
        create the checkout.  A concurrent owner therefore receives a refusal
        instead of sharing a writable directory.
        """

        self._validate_identity(task_id=task_id, owner_id=owner_id, domain=domain)
        branch = self.branch_name(domain=domain, task_id=task_id)
        path = self.path_for(task_id)
        resolved_base = self._resolve_commit(base_sha)

        existing = self.recover_mapping(task_id)
        if existing is not None:
            if existing.owner_id != owner_id:
                raise ActiveWorktreeOwnerError(
                    f"task {task_id!r} is actively owned by {existing.owner_id!r}"
                )
            if (
                existing.branch != branch
                or existing.path != path
                or existing.base_sha != resolved_base
                or existing.domain != domain
            ):
                raise WorktreeStaleError(
                    f"task {task_id!r} has a conflicting recovered worktree mapping"
                )
            info = self.inspect(task_id)
            if info.stale:
                raise WorktreeStaleError(info.reason or f"task {task_id!r} is stale")
            return existing

        record = WorktreeRecord(
            task_id=task_id,
            owner_id=owner_id,
            domain=domain,
            branch=branch,
            path=path,
            base_sha=resolved_base,
            created_at=datetime.now(UTC).isoformat(),
        )
        self._reserve(record)
        try:
            if path.exists():
                raise WorktreeStaleError(
                    f"refusing to reuse unmanaged worktree path {path}"
                )
            if self._branch_exists(branch):
                raise WorktreeStaleError(
                    f"refusing to reuse unmanaged branch {branch!r}"
                )
            self.worktree_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._git("worktree", "add", "-b", branch, str(path), resolved_base)
            info = self.inspect(task_id)
            if info.stale or not info.registered:
                raise WorktreeStaleError(info.reason or "Git did not register new worktree")
            return record
        except Exception:
            # Only undo this process's reservation.  A Git operation that did
            # succeed before a crash remains visible as a stale mapping for an
            # operator to inspect rather than being silently destroyed.
            if not path.exists():
                self._journal_path(task_id).unlink(missing_ok=True)
            raise

    def create_execution_worktree(
        self,
        *,
        task_id: str,
        execution_id: str,
        role: str,
        base_sha: str,
    ) -> WorktreeRecord:
        """Create or recover one frozen-contract execution worktree.

        Unlike the legacy task-scoped helper, this method keys both branch and
        path by execution so implementation, revision, review, and integration
        checkouts can coexist for audit and restart recovery.
        """

        self._validate_task_id(task_id)
        self._validate_execution_id(execution_id)
        if role not in _EXECUTION_ROLES:
            raise WorktreeError(f"unsupported execution worktree role {role!r}")
        resolved_base = self._resolve_commit(base_sha)
        branch_prefix = "task" if role in {"implement", "revise"} else role
        branch = f"{branch_prefix}/{task_id}/{execution_id}"
        self._git("check-ref-format", "--branch", branch)
        path = self.execution_path_for(task_id, execution_id)
        journal_path = self._execution_journal_path(task_id, execution_id)

        existing = self.recover_execution_mapping(task_id, execution_id)
        if existing is not None:
            expected = (task_id, execution_id, role, branch, path, resolved_base)
            observed = (
                existing.task_id,
                existing.owner_id,
                existing.domain,
                existing.branch,
                existing.path,
                existing.base_sha,
            )
            if observed != expected:
                raise WorktreeStaleError(
                    f"execution {execution_id!r} has a conflicting recovered mapping"
                )
            info = self.inspect_execution(task_id, execution_id)
            if info.stale:
                raise WorktreeStaleError(info.reason or f"execution {execution_id!r} is stale")
            return existing

        record = WorktreeRecord(
            task_id=task_id,
            owner_id=execution_id,
            domain=role,
            branch=branch,
            path=path,
            base_sha=resolved_base,
            created_at=datetime.now(UTC).isoformat(),
        )
        self._reserve_at(record, journal_path)
        try:
            if path.exists():
                raise WorktreeStaleError(f"refusing to reuse unmanaged worktree path {path}")
            if self._branch_exists(branch):
                raise WorktreeStaleError(f"refusing to reuse unmanaged branch {branch!r}")
            self.worktree_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._git("worktree", "add", "-b", branch, str(path), resolved_base)
            info = self.inspect_execution(task_id, execution_id)
            if info.stale or not info.registered:
                raise WorktreeStaleError(info.reason or "Git did not register new worktree")
            return record
        except Exception:
            if not path.exists():
                journal_path.unlink(missing_ok=True)
            raise

    def recover_execution_mapping(
        self, task_id: str, execution_id: str
    ) -> WorktreeRecord | None:
        """Recover one execution-scoped worktree journal after restart."""

        self._validate_task_id(task_id)
        self._validate_execution_id(execution_id)
        journal_path = self._execution_journal_path(task_id, execution_id)
        if not journal_path.exists():
            return None
        try:
            record = WorktreeRecord.from_json(
                json.loads(journal_path.read_text(encoding="utf-8"))
            )
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise WorktreeStaleError(
                f"cannot recover worktree journal {journal_path}: {error}"
            ) from error
        if record.task_id != task_id or record.owner_id != execution_id:
            raise WorktreeStaleError(f"journal identity mismatch for execution {execution_id!r}")
        if record.path != self.execution_path_for(task_id, execution_id):
            raise WorktreeStaleError(
                f"journal path escapes managed worktree root for execution {execution_id!r}"
            )
        return record

    def inspect_execution(self, task_id: str, execution_id: str) -> WorktreeInfo:
        """Inspect Git and filesystem reality for an execution-scoped checkout."""

        record = self.recover_execution_mapping(task_id, execution_id)
        if record is None:
            raise WorktreeError(f"no managed worktree mapping for execution {execution_id!r}")
        return self._inspect_record(record)

    def make_execution_read_only(self, task_id: str, execution_id: str) -> WorktreeRecord:
        """Remove write bits from a review checkout's repository contents."""

        record = self.recover_execution_mapping(task_id, execution_id)
        if record is None:
            raise WorktreeError(f"no managed worktree mapping for execution {execution_id!r}")
        if record.domain != "review":
            raise WorktreeError("read-only policy is reserved for review worktrees")
        info = self._inspect_record(record)
        if info.stale:
            raise WorktreeStaleError(info.reason or f"execution {execution_id!r} is stale")
        paths = sorted(record.path.rglob("*"), key=lambda item: len(item.parts), reverse=True)
        for child in paths:
            relative = child.relative_to(record.path)
            if relative.parts and relative.parts[0] == ".orchid":
                continue
            # chmod follows symlinks on supported platforms. A candidate may
            # legitimately contain a symlink, but making a review checkout
            # read-only must never mutate its out-of-worktree target.
            if child.is_symlink():
                continue
            mode = child.stat().st_mode
            child.chmod(mode & ~0o222)
        record.path.chmod(record.path.stat().st_mode & ~0o222)
        return record

    def execution_path_for(self, task_id: str, execution_id: str) -> Path:
        self._validate_task_id(task_id)
        self._validate_execution_id(execution_id)
        path = (self.worktree_root / f"{task_id}-{execution_id}").resolve(strict=False)
        if path.parent != self.worktree_root.resolve(strict=False):
            raise WorktreeError("execution path escapes .worktrees")
        return path

    def recover_mapping(self, task_id: str) -> WorktreeRecord | None:
        """Recover one task-to-worktree mapping after a process restart."""

        self._validate_task_id(task_id)
        journal_path = self._journal_path(task_id)
        if not journal_path.exists():
            return None
        try:
            value = json.loads(journal_path.read_text(encoding="utf-8"))
            record = WorktreeRecord.from_json(value)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise WorktreeStaleError(
                f"cannot recover worktree journal {journal_path}: {error}"
            ) from error
        if record.task_id != task_id:
            raise WorktreeStaleError(f"journal task mismatch for {task_id!r}")
        if record.path != self.path_for(task_id):
            raise WorktreeStaleError(f"journal path escapes managed worktree root for {task_id!r}")
        return record

    def recover_mappings(self) -> tuple[WorktreeRecord, ...]:
        """Return all recoverable records without declaring their state healthy."""

        if not self._journal_dir.exists():
            return ()
        records: list[WorktreeRecord] = []
        for journal_path in sorted(self._journal_dir.glob("*.json")):
            if journal_path.name.startswith("execution-"):
                continue
            try:
                value = json.loads(journal_path.read_text(encoding="utf-8"))
                record = WorktreeRecord.from_json(value)
                if journal_path != self._journal_path(record.task_id):
                    raise WorktreeStaleError("journal file name does not match task id")
                records.append(record)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise WorktreeStaleError(
                    f"cannot recover worktree journal {journal_path}: {error}"
                ) from error
        return tuple(records)

    def inspect(self, task_id: str) -> WorktreeInfo:
        """Inspect Git and filesystem reality for one recovered task mapping."""

        record = self.recover_mapping(task_id)
        if record is None:
            raise WorktreeError(f"no managed worktree mapping for task {task_id!r}")

        return self._inspect_record(record)

    def _inspect_record(self, record: WorktreeRecord) -> WorktreeInfo:
        entries = {entry.path: entry for entry in self._list_worktrees()}
        expected_path = record.path.resolve(strict=False)
        entry = entries.get(expected_path)
        exists = record.path.is_dir()
        if entry is None:
            return WorktreeInfo(
                record=record,
                exists=exists,
                registered=False,
                clean=None,
                stale=True,
                head_sha=None,
                reason="worktree is absent from Git's registered worktree list",
            )
        if entry.prunable:
            return WorktreeInfo(
                record=record,
                exists=exists,
                registered=True,
                clean=None,
                stale=True,
                head_sha=entry.head_sha,
                reason="Git marks the worktree as prunable",
            )
        expected_ref = f"refs/heads/{record.branch}"
        if entry.branch_ref != expected_ref:
            return WorktreeInfo(
                record=record,
                exists=exists,
                registered=True,
                clean=None,
                stale=True,
                head_sha=entry.head_sha,
                reason=f"worktree is not attached to {expected_ref}",
            )
        if not exists:
            return WorktreeInfo(
                record=record,
                exists=False,
                registered=True,
                clean=None,
                stale=True,
                head_sha=entry.head_sha,
                reason="registered worktree path is missing",
            )

        dirty = self._git("-C", str(record.path), "status", "--porcelain=v1", "--untracked-files=all")
        return WorktreeInfo(
            record=record,
            exists=True,
            registered=True,
            clean=not bool(dirty.strip()),
            stale=False,
            head_sha=entry.head_sha,
        )

    def diff(self, task_id: str) -> str:
        """Return the complete base-to-current-tree diff for a managed task."""

        info = self.inspect(task_id)
        if info.stale:
            raise WorktreeStaleError(info.reason or f"task {task_id!r} is stale")
        # Comparing against the base includes committed, staged, and unstaged
        # changes without consulting or modifying the default branch.
        return self._git(
            "-C",
            str(info.record.path),
            "diff",
            "--binary",
            info.record.base_sha,
        )

    def clean_tree(self, task_id: str) -> bool:
        """Return whether the worker checkout has no tracked or untracked changes."""

        info = self.inspect(task_id)
        if info.stale:
            raise WorktreeStaleError(info.reason or f"task {task_id!r} is stale")
        return bool(info.clean)

    def delete_worktree(
        self,
        *,
        task_id: str,
        owner_id: str,
        allow_dirty: bool = False,
    ) -> WorktreeRecord:
        """Remove only the caller's isolated checkout and preserve its branch.

        The branch is intentionally retained for forensic inspection.  Branch
        deletion is a separate explicit operation and uses Git's non-forcing
        safety check.
        """

        record = self._owned_record(task_id, owner_id)
        info = self.inspect(task_id)
        if info.stale:
            raise UnsafeWorktreeDeletionError(
                f"refusing to delete stale worktree: {info.reason}"
            )
        if not info.clean and not allow_dirty:
            raise UnsafeWorktreeDeletionError(
                "refusing to delete a dirty worktree without allow_dirty=True"
            )
        args = ["worktree", "remove"]
        if allow_dirty:
            args.append("--force")
        args.append(str(record.path))
        self._git(*args)
        self._journal_path(task_id).unlink(missing_ok=True)
        return record

    def retire_execution(
        self, task_id: str, execution_id: str, path: str | Path, *, allow_dirty: bool = False
    ) -> str:
        """Dispose of an execution checkout that no running attempt owns any more; keep its branch.

        ``path`` is the checkout recorded for the execution. Returns ``"removed"``, ``"absent"`` (the
        directory was already gone; Git's stale registration is pruned), ``"dirty"`` (uncommitted work
        and ``allow_dirty`` is false; nothing touched) or ``"unmanaged"`` (Git does not list the
        directory as a worktree of this repository; nothing touched).
        """

        self._validate_task_id(task_id)
        self._validate_execution_id(execution_id)
        target = Path(path).resolve(strict=False)
        entry = {item.path: item for item in self._list_worktrees()}.get(target)
        journal = self._execution_journal_path(task_id, execution_id)
        if entry is None:
            return "absent" if not target.exists() else "unmanaged"
        if not target.is_dir():
            self._git("worktree", "prune")
            journal.unlink(missing_ok=True)
            return "absent"
        dirty = self._git("-C", str(target), "status", "--porcelain=v1", "--untracked-files=all").strip()
        if dirty and not allow_dirty:
            return "dirty"
        args = ["worktree", "remove"] + (["--force"] if dirty or allow_dirty else []) + [str(target)]
        self._git(*args)
        journal.unlink(missing_ok=True)
        return "removed"

    def delete_branch(self, *, branch: str) -> None:
        """Delete an already-retired worker branch only when Git says it is safe."""

        if branch == self.default_branch or branch == "HEAD":
            raise UnsafeWorktreeDeletionError("refusing to delete the default branch")
        if not branch.startswith("agent/"):
            raise UnsafeWorktreeDeletionError("refusing to delete a non-worker branch")
        self._git("branch", "-d", branch)

    def stale_worktrees(self) -> tuple[WorktreeInfo, ...]:
        """Return managed mappings that need operator disposition; never prune them."""

        stale: list[WorktreeInfo] = []
        for record in self.recover_mappings():
            info = self.inspect(record.task_id)
            if info.stale:
                stale.append(info)
        return tuple(stale)

    def branch_name(self, *, domain: str, task_id: str) -> str:
        self._validate_domain(domain)
        self._validate_task_id(task_id)
        branch = f"agent/{domain}/{task_id}"
        self._git("check-ref-format", "--branch", branch)
        if branch == self.default_branch:
            raise WorktreeError("worker branch cannot be the default branch")
        return branch

    def path_for(self, task_id: str) -> Path:
        self._validate_task_id(task_id)
        path = (self.worktree_root / task_id).resolve(strict=False)
        if path.parent != self.worktree_root.resolve(strict=False):
            raise WorktreeError("task path escapes .worktrees")
        return path

    def _owned_record(self, task_id: str, owner_id: str) -> WorktreeRecord:
        record = self.recover_mapping(task_id)
        if record is None:
            raise WorktreeError(f"no managed worktree mapping for task {task_id!r}")
        if record.owner_id != owner_id:
            raise ActiveWorktreeOwnerError(
                f"task {task_id!r} is owned by {record.owner_id!r}, not {owner_id!r}"
            )
        return record

    def _reserve(self, record: WorktreeRecord) -> None:
        self._reserve_at(record, self._journal_path(record.task_id))

    def _reserve_at(self, record: WorktreeRecord, journal_path: Path) -> None:
        self._journal_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = json.dumps(
            {**asdict(record), "path": str(record.path)}, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        try:
            descriptor = os.open(journal_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            try:
                existing = WorktreeRecord.from_json(
                    json.loads(journal_path.read_text(encoding="utf-8"))
                )
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise WorktreeStaleError(
                    f"cannot recover existing reservation {journal_path}: {error}"
                ) from error
            if existing.owner_id != record.owner_id:
                raise ActiveWorktreeOwnerError(
                    f"task {record.task_id!r} is actively owned by {existing.owner_id!r}"
                )
            raise WorktreeStaleError(f"cannot reserve existing mapping for {record.task_id!r}")
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            journal_path.unlink(missing_ok=True)
            raise

    def _journal_path(self, task_id: str) -> Path:
        digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:16]
        return self._journal_dir / f"{digest}.json"

    def _execution_journal_path(self, task_id: str, execution_id: str) -> Path:
        digest = hashlib.sha256(f"execution:{task_id}:{execution_id}".encode("utf-8")).hexdigest()[:24]
        return self._journal_dir / f"execution-{digest}.json"

    def _list_worktrees(self) -> tuple[_GitWorktree, ...]:
        output = self._git("worktree", "list", "--porcelain")
        blocks = [block for block in output.split("\n\n") if block.strip()]
        entries: list[_GitWorktree] = []
        for block in blocks:
            fields: dict[str, str] = {}
            prunable = False
            for line in block.splitlines():
                key, _, value = line.partition(" ")
                if key == "prunable":
                    prunable = True
                elif value:
                    fields[key] = value
            raw_path = fields.get("worktree")
            if raw_path is None:
                continue
            entries.append(
                _GitWorktree(
                    path=Path(raw_path).resolve(strict=False),
                    head_sha=fields.get("HEAD"),
                    branch_ref=fields.get("branch"),
                    prunable=prunable,
                )
            )
        return tuple(entries)

    def _resolve_commit(self, revision: str) -> str:
        return self._git("rev-parse", "--verify", f"{revision}^{{commit}}").strip()

    def _branch_exists(self, branch: str) -> bool:
        result = self._run_git("show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
        return result.returncode == 0

    def _ensure_repository(self) -> None:
        if self._git("rev-parse", "--is-bare-repository").strip() == "true":
            git_dir = Path(self._git("rev-parse", "--absolute-git-dir").strip())
            if git_dir.resolve() != self.repo_path:
                raise WorktreeError(f"{self.repo_path} is not the bare repository root")
            return
        output = self._git("rev-parse", "--show-toplevel").strip()
        if Path(output).resolve() != self.repo_path:
            raise WorktreeError(f"{self.repo_path} is not the repository top level")

    def _validate_identity(self, *, task_id: str, owner_id: str, domain: str) -> None:
        self._validate_task_id(task_id)
        self._validate_domain(domain)
        if not owner_id or any(character.isspace() for character in owner_id):
            raise WorktreeError("owner_id must be a non-empty whitespace-free string")

    @staticmethod
    def _validate_task_id(task_id: str) -> None:
        if not _TASK_ID_RE.fullmatch(task_id) or ".." in task_id:
            raise WorktreeError("task_id must be a safe single path component")

    @staticmethod
    def _validate_execution_id(execution_id: str) -> None:
        if not _EXECUTION_ID_RE.fullmatch(execution_id) or ".." in execution_id:
            raise WorktreeError("execution_id must be a safe single path component")

    @staticmethod
    def _validate_domain(domain: str) -> None:
        if not _DOMAIN_RE.fullmatch(domain):
            raise WorktreeError("domain must use lowercase letters, digits, and hyphens")

    def _git(self, *args: str) -> str:
        return self._run_git(*args).stdout

    def _run_git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", "-C", str(self.repo_path), *args],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if check and result.returncode != 0:
            raise WorktreeError(
                f"git {' '.join(args)} failed ({result.returncode}): {result.stderr.strip()}"
            )
        return result
