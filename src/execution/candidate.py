"""Offline source exposure, terminal-editor capture, and edits-only admission.

These records are proposals and trusted decisions, never WorkerOutput v1. The
caller controls the repository, StateStore, task, process evidence, and staging
root. A future sandbox must keep those outside editor authority. Same-user file
permissions alone are not containment; hostile control-plane writers are out of
scope. Detected source races fail closed and finalized bytes come from staging.
"""
from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from config import canonical_json_bytes
from config.snapshot import sha256_hex
from contracts.task import _safe_relative_pattern, path_matches, validate_task_contract
from execution.process import (
    LocalProcessRunner, ProcessRecoveryState, ProcessResult, ProcessState,
    live_process_group_members, reconcile_process_journal,
)
from git.candidate import CandidateGit, object_id, real_directory
from state import StateStore


class CandidateError(ValueError):
    """A candidate boundary failed closed; the message is a stable safe code."""


@dataclass(frozen=True)
class CandidateLimits:
    max_entries: int = 256
    max_file_bytes: int = 1024 * 1024
    max_total_bytes: int = 8 * 1024 * 1024
    max_depth: int = 16
    max_path_bytes: int = 512

    def __post_init__(self) -> None:
        for name, ceiling in (("max_entries", 4096), ("max_file_bytes", 16 * 1024 * 1024),
                              ("max_total_bytes", 64 * 1024 * 1024), ("max_depth", 32),
                              ("max_path_bytes", 1024)):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or not 0 < value <= ceiling:
                raise CandidateError("candidate_limits_invalid")

    @property
    def manifest_bytes(self) -> int:
        return 65536 + self.max_entries * (self.max_path_bytes + 1024) * 4


def source_path(value: str, limits: CandidateLimits) -> str:
    _safe_relative_pattern("candidate path", value)
    path = PurePosixPath(value)
    if (path.as_posix() != value or not path.parts or len(path.parts) > limits.max_depth
            or len(value.encode()) > limits.max_path_bytes
            or any(part in {".", ".."} for part in value.split("/"))
            or re.fullmatch(r"[A-Za-z0-9_./-]+", value) is None):
        raise CandidateError("candidate_path_unsupported")
    return value


def control_path(value: str) -> bool:
    """Explicit v1 source exclusions; these bytes are never loaded as configuration."""
    for part in value.lower().split("/"):
        if (part in {".git", ".codex", ".orchid", ".claude", ".cursor", ".config",
                     ".ssh", ".aws", ".netrc", ".npmrc", ".pythonrc", ".gitattributes",
                     ".gitmodules", "agents.md", "claude.md", "gemini.md",
                     "sitecustomize.py", "usercustomize.py"}
                or part == ".env" or part.startswith(".env.") or part.endswith(".env")):
            return True
    return False


@dataclass(frozen=True)
class CandidateFile:
    path: str
    mode: str
    object_id: str
    sha256: str
    size: int


@dataclass(frozen=True)
class SourceView:
    operation_id: str
    task_id: str
    project_id: str
    repository: str
    base_sha: str
    object_format: str
    read_scope: tuple[str, ...]
    task_sha256: str
    files: tuple[CandidateFile, ...]
    base_entries: tuple[CandidateFile, ...]
    omissions: tuple[str, ...]
    directory: str
    limits: CandidateLimits
    version: str = "candidate-source/v1"

    @property
    def sha256(self) -> str:
        return sha256_hex(canonical_json_bytes(self))


@dataclass(frozen=True)
class CapturedCandidate:
    operation_id: str
    task_id: str
    source_sha256: str
    files: tuple[CandidateFile, ...]
    directories: tuple[str, ...]
    claimed_changes: tuple[str, ...] | None
    terminal_journal_sha256: str
    staging: str
    version: str = "candidate-capture/v1"

    @property
    def sha256(self) -> str:
        return sha256_hex(canonical_json_bytes(self))


@dataclass(frozen=True)
class AdmissionDecision:
    operation_id: str
    task_id: str
    source_sha256: str
    capture_sha256: str
    accepted: bool
    changed_paths: tuple[str, ...]
    violations: tuple[str, ...]
    version: str = "candidate-admission/v1"

    @property
    def sha256(self) -> str:
        return sha256_hex(canonical_json_bytes(self))


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _directory_fd(path: Path) -> int:
    """Open every absolute component relative to the previous no-follow descriptor."""
    if not path.is_absolute() or str(path) != os.path.abspath(path):
        raise CandidateError("candidate_directory_unsafe")
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parts[1:]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _read_file(parent: int, name: str, limit: int) -> tuple[bytes, os.stat_result]:
    before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise CandidateError("candidate_file_type_or_link_invalid")
    if before.st_size > limit:
        raise CandidateError("candidate_size_exceeded")
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        if _identity(os.fstat(descriptor)) != _identity(before):
            raise CandidateError("candidate_capture_race")
        chunks = []
        remaining = limit + 1
        while remaining:
            chunk = os.read(descriptor, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > limit:
            raise CandidateError("candidate_size_exceeded")
        if (len(data) != before.st_size or _identity(os.fstat(descriptor)) != _identity(before)
                or _identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) != _identity(before)):
            raise CandidateError("candidate_capture_race")
        return data, before
    finally:
        os.close(descriptor)


def read_trusted_file(path: Path, limit: int) -> bytes:
    descriptor = _directory_fd(path.parent)
    try:
        return _read_file(descriptor, path.name, limit)[0]
    finally:
        os.close(descriptor)


def _inventory(directory: Path, limits: CandidateLimits, object_format: str, *, trusted_checkout: bool = False, layout=None):
    files: list[CandidateFile] = []
    directories: list[str] = []
    contents: dict[str, bytes] = {}
    identities: dict[str, tuple[int, ...]] = {}
    count = total = 0
    root = _directory_fd(directory)
    if layout is not None:
        from .candidate_layout import identity, PATHS, POLICY
        if (layout["version"] != POLICY or set(layout["entries"]) != set(PATHS)
                or layout["source_directory"] != str(directory)
                or identity(os.fstat(root)) != layout["root"]):
            os.close(root)
            raise CandidateError("candidate_layout_root_changed")

    def walk(descriptor: int, prefix: str) -> None:
        nonlocal count, total
        before = os.fstat(descriptor)
        identities[prefix] = _identity(before)
        names = []
        with os.scandir(descriptor) as entries:
            for entry in entries:
                if trusted_checkout and not prefix and entry.name == ".git":
                    continue
                count += 1
                if count > limits.max_entries:
                    raise CandidateError("candidate_count_exceeded")
                names.append(entry.name)
        if not prefix and layout is not None and not set(layout['entries']).issubset(names):
            raise CandidateError('candidate_scaffold_missing')
        for name in sorted(names):
            if not prefix and layout is not None and name in layout['entries']:
                from .candidate_layout import verify_directory, identity
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                try:
                    verify_directory(child, layout['entries'][name])
                    if identity(os.stat(name, dir_fd=descriptor, follow_symlinks=False), timestamps=True) != layout['entries'][name]:
                        raise CandidateError('candidate_scaffold_identity_changed')
                    identities[name] = _identity(os.fstat(child))
                finally:
                    os.close(child)
                continue
            relative = source_path(f"{prefix}/{name}" if prefix else name, limits)
            info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if not trusted_checkout and stat.S_IMODE(info.st_mode) not in {0o700, 0o755}:
                    raise CandidateError("candidate_mode_unsupported")
                directories.append(relative)
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                try:
                    if _identity(os.fstat(child)) != _identity(info):
                        raise CandidateError("candidate_capture_race")
                    walk(child, relative)
                    if _identity(os.stat(name, dir_fd=descriptor, follow_symlinks=False)) != _identity(info):
                        raise CandidateError("candidate_capture_race")
                finally:
                    os.close(child)
            else:
                data, info = _read_file(descriptor, name, min(limits.max_file_bytes, limits.max_total_bytes - total))
                if not trusted_checkout and stat.S_IMODE(info.st_mode) not in {0o644, 0o755}:
                    raise CandidateError("candidate_mode_unsupported")
                total += len(data)
                digest = sha256_hex(data)
                files.append(CandidateFile(relative, "100755" if info.st_mode & 0o111 else "100644",
                                           object_id("blob", data, object_format), digest, len(data)))
                identities[relative] = _identity(info)
                contents[relative] = data
        if _identity(os.fstat(descriptor)) != _identity(before):
            raise CandidateError("candidate_capture_race")

    try:
        walk(root, "")
        reopened = _directory_fd(directory)
        try:
            if _identity(os.fstat(reopened)) != identities[""]:
                raise CandidateError("candidate_capture_race")
        finally:
            os.close(reopened)
    finally:
        os.close(root)
    return tuple(sorted(files, key=lambda item: item.path)), tuple(sorted(directories)), contents, identities


class CandidateInputs:
    """One trusted task's offline operations, persisted through existing artifacts."""

    def __init__(self, *, task: Mapping[str, Any], store: StateStore, git: CandidateGit,
                 authority: Path, limits: CandidateLimits = CandidateLimits()) -> None:
        self._task_bytes = canonical_json_bytes(validate_task_contract(task))
        self.store, self.git, self.limits = store, git, limits
        stored = store.get_task(self.task["task_id"])
        if (canonical_json_bytes(stored["contract"]) != self._task_bytes
                or stored["base_sha"] != self.task["base_sha"]):
            raise CandidateError("candidate_task_authority_mismatch")
        self.authority = real_directory(authority)
        if Path(self.task["repo_path"]) != git.repository:
            raise CandidateError("candidate_repository_mismatch")
        if self.authority == git.repository or git.repository in self.authority.parents:
            raise CandidateError("candidate_authority_inside_repository")
        if len(self._task_bytes) > limits.manifest_bytes:
            raise CandidateError("candidate_task_size_exceeded")
        for name in ("manifests", "captures"):
            (self.authority / name).mkdir(mode=0o700, exist_ok=True)
            real_directory(self.authority / name)

    @property
    def task(self) -> dict[str, Any]:
        return json.loads(self._task_bytes)

    def _artifact_id(self, operation: str, stage: str) -> str:
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", operation) is None:
            raise CandidateError("candidate_operation_id_invalid")
        return f"candidate-v1-{operation}-{stage}"

    def persist(self, operation: str, stage: str, record: Any) -> None:
        """Canonical files and the existing immutable artifact row must agree."""
        if getattr(self, 'verify_only', False):
            return self.verify_record(operation, stage, record)
        artifact_id = self._artifact_id(operation, stage)
        data = canonical_json_bytes(record)
        if len(data) > self.limits.manifest_bytes:
            raise CandidateError("candidate_manifest_size_exceeded")
        path = self.authority / "manifests" / f"{artifact_id}.json"
        if os.path.lexists(path):
            if read_trusted_file(path, self.limits.manifest_bytes) != data:
                raise CandidateError("candidate_operation_conflict")
        else:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            directory_fd = _directory_fd(path.parent)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        self.store.record_artifact(artifact_id=artifact_id, task_id=self.task["task_id"],
                                   kind=f"candidate_{stage}", stage="offline_candidate",
                                   sha256=sha256_hex(data), path=str(path), payload=json.loads(data))

    def verify_record(self, operation: str, stage: str, record: Any) -> None:
        artifact_id = self._artifact_id(operation, stage)
        expected = canonical_json_bytes(record)
        artifact = self.store.get_artifact(artifact_id)
        path = self.authority / "manifests" / f"{artifact_id}.json"
        if (artifact is None or artifact["task_id"] != self.task["task_id"]
                or artifact["sha256"] != sha256_hex(expected)
                or canonical_json_bytes(artifact["payload"]) != expected
                or artifact["path"] != str(path)
                or read_trusted_file(path, self.limits.manifest_bytes) != expected):
            raise CandidateError("candidate_manifest_mismatch")

    def base_files(self) -> tuple[CandidateFile, ...]:
        return self.revision_files(self.task["base_sha"])

    def revision_files(self, base: str) -> tuple[CandidateFile, ...]:
        """Read a full pinned revision for independent post-finalization inspection."""
        commit = self.git.read_object(base, "commit", limit=self.limits.manifest_bytes)
        first = commit.split(b"\n", 1)[0]
        if not first.startswith(b"tree "):
            raise CandidateError("candidate_base_commit_invalid")
        files: list[CandidateFile] = []
        count = total = 0
        width = 20 if self.git.object_format == "sha1" else 32

        def visit(tree: str, prefix: str) -> None:
            nonlocal count, total
            raw = self.git.read_object(tree, "tree", limit=self.limits.manifest_bytes)
            offset = 0
            names: set[str] = set()
            while offset < len(raw):
                end = raw.index(b"\0", offset)
                mode, name = raw[offset:end].decode("ascii").split(" ", 1)
                oid_bytes = raw[end + 1:end + 1 + width]
                if len(oid_bytes) != width or "/" in name or name in names:
                    raise CandidateError("candidate_tree_entry_invalid")
                names.add(name)
                oid = oid_bytes.hex()
                offset = end + 1 + width
                path = source_path(f"{prefix}/{name}" if prefix else name, self.limits)
                count += 1
                if count > self.limits.max_entries:
                    raise CandidateError("candidate_count_exceeded")
                if mode == "40000":
                    visit(oid, path)
                elif mode in {"100644", "100755"}:
                    content = self.git.read_object(oid, "blob", limit=min(
                        self.limits.max_file_bytes, self.limits.max_total_bytes - total))
                    total += len(content)
                    files.append(CandidateFile(path, mode, oid, sha256_hex(content), len(content)))
                else:
                    raise CandidateError("candidate_base_type_unsupported")
        visit(first[5:].decode("ascii"), "")
        return tuple(sorted(files, key=lambda item: item.path))

    def prepare(self, *, operation_id: str, directory: Path, read_scope: tuple[str, ...],
                mount_scaffolds: bool = False) -> SourceView:
        self._artifact_id(operation_id, "source")
        directory = Path(directory)
        real_directory(directory.parent)
        # Reject overlap in either direction with every known trusted store/root.
        protected = (self.authority, self.git.repository, self.git.control, Path(os.path.abspath(self.store.database_path)).parent)
        for root in protected:
            if directory == root or directory in root.parents or root in directory.parents:
                raise CandidateError("candidate_directory_overlaps_authority")
        if not read_scope or len(read_scope) > self.limits.max_entries:
            raise CandidateError("candidate_read_scope_invalid")
        for pattern in read_scope:
            _safe_relative_pattern("candidate read scope", pattern)
        base = self.base_files()
        selected = tuple(item for item in base if path_matches(item.path, read_scope))
        if not selected or any(control_path(item.path) for item in selected):
            raise CandidateError("candidate_read_scope_unsupported")
        view = SourceView(operation_id, self.task["task_id"], self.task["project_id"],
                          str(self.git.repository), self.task["base_sha"], self.git.object_format,
                          tuple(read_scope), sha256_hex(self._task_bytes), selected, base,
                          tuple(item.path for item in base if item not in selected), str(directory), self.limits)
        if self.store.get_artifact(self._artifact_id(operation_id, "source")) is not None:
            raise CandidateError("candidate_source_already_prepared")
        self.persist(operation_id, "source", view)
        directory.mkdir(mode=0o700)
        for item in selected:
            target = directory / item.path
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            content = self.git.read_object(item.object_id, "blob", limit=self.limits.max_file_bytes)
            with target.open("xb") as stream:
                stream.write(content)
            target.chmod(0o755 if item.mode == "100755" else 0o644)
        if _inventory(directory, self.limits, self.git.object_format)[0] != selected:
            raise CandidateError("candidate_materialization_mismatch")
        if mount_scaffolds:
            from .candidate_layout import create
            create(self, view)
        return view

    def source_inventory(self, view):
        from .candidate_layout import load
        layout = load(self, view)
        return _inventory(Path(view.directory), self.limits, self.git.object_format, layout=layout)

    def load_source(self, operation_id: str) -> SourceView:
        artifact = self.store.get_artifact(self._artifact_id(operation_id, "source"))
        if artifact is None:
            raise CandidateError("candidate_source_missing")
        payload = dict(artifact["payload"])
        for key in ("files", "base_entries"):
            payload[key] = tuple(CandidateFile(**item) for item in payload[key])
        for key in ("read_scope", "omissions"):
            payload[key] = tuple(payload[key])
        payload["limits"] = CandidateLimits(**payload["limits"])
        view = SourceView(**payload)
        self.verify_source(view)
        return view

    def verify_source(self, view: SourceView) -> None:
        self.verify_record(view.operation_id, "source", view)
        if (canonical_json_bytes(self.store.get_task(view.task_id)["contract"]) != self._task_bytes
                or view.task_sha256 != sha256_hex(self._task_bytes) or view.limits != self.limits
                or view.repository != str(self.git.repository) or view.base_sha != self.task["base_sha"]
                or view.object_format != self.git.object_format):
            raise CandidateError("candidate_source_authority_mismatch")

    def _terminal(self, view: SourceView, result: ProcessResult) -> str:
        if result.state is not ProcessState.SUCCEEDED or result.exit_code != 0:
            raise CandidateError("candidate_editor_not_successful_terminal")
        path = result.metadata_path
        for root in (Path(view.directory),):
            if path == root or root in path.parents:
                raise CandidateError("candidate_editor_evidence_exposed")
        if self.authority not in path.parents:
            raise CandidateError("candidate_editor_evidence_outside_authority")
        raw = read_trusted_file(path, 65536)
        journal = json.loads(raw)
        recovered = reconcile_process_journal(path)
        snapshot_id = view.sha256  # Historical deterministic editor evidence only.
        proposal_intent = self.store.get_artifact(self._artifact_id(view.operation_id, "proposal-intent"))
        runtime = self.store.get_artifact(self._artifact_id(view.operation_id, 'native-runtime-binding'))
        runtime_path = self.authority / 'manifests' / f"{self._artifact_id(view.operation_id, 'native-runtime-binding')}.json"
        if os.path.lexists(runtime_path) and runtime is None:
            raise CandidateError('candidate_runtime_binding_missing')
        if runtime is not None and proposal_intent is None:
            raise CandidateError('candidate_proposal_intent_missing')
        if proposal_intent is not None:
            from providers.proposal import verify_proposal_link
            snapshot_id = verify_proposal_link(self, view)
            intent = proposal_intent["payload"]
            proposal_result = self.store.get_artifact(self._artifact_id(view.operation_id, "proposal-result"))["payload"]
            if (proposal_result["process_result"] != LocalProcessRunner._result_json(result)
                    or journal.get("command_sha256") != intent["command_sha256"]):
                raise CandidateError("candidate_proposal_process_mismatch")
        managed = self.store.get_artifact(self._artifact_id(view.operation_id, "managed-job-intent"))
        if (proposal_intent is not None and proposal_intent['payload'].get('managed_required')
                and managed is None):
            raise CandidateError("candidate_managed_intent_missing")
        if managed is not None:
            from execution.process.managed import (validate_completion, read_record, digest,
                                                    ManagedJobError)
            try:
                binding = managed["payload"]
                self.verify_record(view.operation_id, "managed-job-intent", binding)
                root = Path(binding["root"])
                if self.authority not in root.parents or Path(view.directory) in root.parents:
                    raise CandidateError("candidate_managed_evidence_exposed")
                completion = self.store.get_artifact(self._artifact_id(view.operation_id, "managed-job-completion"))
                if completion is None:
                    raise CandidateError("candidate_managed_completion_missing")
                expected = completion["payload"]
                self.verify_record(view.operation_id, "managed-job-completion", expected)
                receipt = validate_completion(root, operation_id=view.operation_id,
                    receipt_sha256=expected["receipt_sha256"], snapshot_id=snapshot_id,
                    source_manifest_sha256=view.sha256)
                intent = read_record(root / "intent.json")
                if (receipt["intent_sha256"] != binding["intent_sha256"]
                        or receipt["identity"]["pid"] != result.pid
                        or intent["launch"]["cwd"] != view.directory
                        or LocalProcessRunner._command_sha256(intent["launch"]["command"]) != journal["command_sha256"]
                        or journal.get("managed_job_receipt_sha256") != digest(receipt)):
                    raise CandidateError("candidate_managed_process_mismatch")
            except CandidateError:
                raise
            except (ManagedJobError, KeyError, OSError, ValueError, TypeError) as error:
                raise CandidateError("candidate_managed_completion_invalid") from error
        elif journal.get("managed_job_receipt_sha256") is not None:
            raise CandidateError("candidate_managed_intent_missing")
        if (recovered.state is not ProcessRecoveryState.TERMINAL_RECORDED
                or journal["control_plane_invocation_id"] != view.operation_id
                or journal["selected_snapshot_id"] != snapshot_id
                or journal["cwd"] != view.directory
                or journal["state"] != result.state.value
                or recovered.pid != result.pid or (managed is None and recovered.pgid != result.pid)
                or journal["result"] != LocalProcessRunner._result_json(result)
                or result.run_id != view.operation_id):
            raise CandidateError("candidate_editor_evidence_uncertain")
        if managed is None and live_process_group_members(recovered.pgid):
            raise CandidateError("candidate_editor_still_active")
        if read_trusted_file(path, 65536) != raw:
            raise CandidateError("candidate_editor_evidence_changed")
        return sha256_hex(raw)

    def capture(self, view: SourceView, result: ProcessResult, *,
                claimed_changes: tuple[str, ...] | None = None) -> CapturedCandidate:
        self.verify_source(view)
        if self.store.get_artifact(self._artifact_id(view.operation_id, "rejection")):
            raise CandidateError("candidate_operation_rejected")
        terminal = self._terminal(view, result)
        from .candidate_layout import load, sha
        layout = load(self, view)
        self.persist(view.operation_id, "editor-terminal", {
            **({'layout_sha256':sha(layout)} if layout is not None else {}),
            "journal_path": str(result.metadata_path), "journal_sha256": terminal,
            "process_result": LocalProcessRunner._result_json(result),
        })
        staging = self.authority / "captures" / view.operation_id
        staging.mkdir(mode=0o700)
        try:
            first = self.source_inventory(view)
            second = self.source_inventory(view)
            if first != second:
                raise CandidateError("candidate_capture_race")
            if self._terminal(view, result) != terminal:
                raise CandidateError("candidate_editor_evidence_changed")
            files, directories, contents, _ = first
            if claimed_changes is not None:
                if len(claimed_changes) > self.limits.max_entries or len(set(claimed_changes)) != len(claimed_changes):
                    raise CandidateError("candidate_claims_invalid")
                for name in claimed_changes:
                    source_path(name, self.limits)
            for item in files:
                target = staging / item.sha256
                if not target.exists():
                    with target.open("xb") as stream:
                        stream.write(contents[item.path])
                        stream.flush()
                        os.fsync(stream.fileno())
                    target.chmod(0o600)
            directory_fd = _directory_fd(staging)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            capture = CapturedCandidate(view.operation_id, view.task_id, view.sha256, files,
                                        directories, claimed_changes, terminal, str(staging))
            self.persist(view.operation_id, "capture", capture)
            if layout is not None:
                self.persist(view.operation_id, 'source-projection', {
                    'version':'candidate-source-projection/v1', 'source_sha256':view.sha256,
                    'capture_sha256':capture.sha256, 'layout_sha256':sha(layout),
                    'raw_entries':{k:list(v) for k,v in first[3].items() if k},
                    'excluded_scaffolds':list(layout['entries']),
                    'payload_paths':sorted([f.path for f in files]+list(directories))})
            self.verify_capture(view, capture)
            return capture
        except (ValueError, OSError) as error:
            code = str(error) if isinstance(error, CandidateError) else "candidate_capture_invalid"
            self.persist(view.operation_id, "rejection", {"operation_id": view.operation_id,
                         "source_sha256": view.sha256, "stage": "capture", "reason": code})
            raise

    def verify_editor(self, view: SourceView, capture: CapturedCandidate) -> None:
        artifact = self.store.get_artifact(self._artifact_id(view.operation_id, "editor-terminal"))
        if artifact is None:
            raise CandidateError("candidate_editor_evidence_missing")
        evidence = artifact["payload"]
        self.verify_record(view.operation_id, "editor-terminal", evidence)
        if 'layout_sha256' in evidence:
            from .candidate_layout import load, sha
            if sha(load(self, view, required=True)) != evidence['layout_sha256']:
                raise CandidateError('candidate_layout_capture_mismatch')
        payload = dict(evidence["process_result"])
        for name in ("stdout_path", "stderr_path", "metadata_path"):
            payload[name] = Path(payload[name])
        payload["state"] = ProcessState(payload["state"])
        result = ProcessResult(**payload)
        if (str(result.metadata_path) != evidence["journal_path"]
                or evidence["journal_sha256"] != capture.terminal_journal_sha256
                or self._terminal(view, result) != capture.terminal_journal_sha256):
            raise CandidateError("candidate_editor_evidence_changed")

    def verify_capture(self, view: SourceView, capture: CapturedCandidate) -> dict[str, bytes]:
        if self.store.get_artifact(self._artifact_id(view.operation_id, "rejection")) is not None:
            raise CandidateError("candidate_operation_rejected")
        self.verify_source(view)
        self.verify_record(view.operation_id, "capture", capture)
        self.verify_editor(view, capture)
        terminal_record = self.store.get_artifact(self._artifact_id(view.operation_id,'editor-terminal'))['payload']
        if 'layout_sha256' in terminal_record:
            from .candidate_layout import PATHS
            artifact = self.store.get_artifact(self._artifact_id(view.operation_id,'source-projection'))
            if artifact is None:
                raise CandidateError('candidate_projection_missing')
            projection = artifact['payload']
            self.verify_record(view.operation_id,'source-projection',projection)
            paths = sorted([f.path for f in capture.files]+list(capture.directories))
            if (projection['version'] != 'candidate-source-projection/v1'
                    or projection['source_sha256'] != view.sha256 or projection['capture_sha256'] != capture.sha256
                    or projection['layout_sha256'] != terminal_record['layout_sha256']
                    or projection['excluded_scaffolds'] != list(PATHS) or projection['payload_paths'] != paths
                    or set(projection['raw_entries']) != set(paths)|set(PATHS)):
                raise CandidateError('candidate_projection_invalid')
        if (capture.operation_id != view.operation_id or capture.task_id != view.task_id
                or capture.source_sha256 != view.sha256
                or capture.staging != str(self.authority / "captures" / view.operation_id)):
            raise CandidateError("candidate_capture_identity_mismatch")
        staging = real_directory(Path(capture.staging))
        expected = {item.sha256 for item in capture.files}
        if set(os.listdir(staging)) != expected:
            raise CandidateError("candidate_capture_inventory_mismatch")
        contents = {}
        for item in capture.files:
            if re.fullmatch(r"[0-9a-f]{64}", item.sha256) is None:
                raise CandidateError("candidate_capture_hash_invalid")
            data = read_trusted_file(staging / item.sha256, self.limits.max_file_bytes)
            if (len(data) != item.size or sha256_hex(data) != item.sha256
                    or object_id("blob", data, self.git.object_format) != item.object_id):
                raise CandidateError("candidate_capture_content_mismatch")
            contents[item.path] = data
        return contents

    def load_capture(self, view: SourceView) -> CapturedCandidate:
        artifact = self.store.get_artifact(self._artifact_id(view.operation_id, "capture"))
        if artifact is None:
            raise CandidateError("candidate_capture_missing")
        payload = dict(artifact["payload"])
        payload["files"] = tuple(CandidateFile(**item) for item in payload["files"])
        payload["directories"] = tuple(payload["directories"])
        if payload["claimed_changes"] is not None:
            payload["claimed_changes"] = tuple(payload["claimed_changes"])
        capture = CapturedCandidate(**payload)
        self.verify_capture(view, capture)
        return capture

    def admit(self, view: SourceView, capture: CapturedCandidate) -> AdmissionDecision:
        self.verify_capture(view, capture)
        before = {item.path: item for item in view.files}
        after = {item.path: item for item in capture.files}
        changed = tuple(sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path)))
        violations = []
        allowed_directories = {str(parent) for item in view.files
                               for parent in PurePosixPath(item.path).parents if str(parent) != "."}
        for directory in capture.directories:
            if directory not in allowed_directories or control_path(directory):
                violations.append(f"unexpected_directory:{directory}")
        frozen = tuple(location for interface in self.task["frozen_interfaces"] for location in interface["locations"])
        for path in changed:
            if control_path(path):
                violations.append(f"control_path:{path}")
            if not path_matches(path, self.task["owned_files"]) or path_matches(path, self.task["prohibited_files"]):
                violations.append(f"outside_owned_scope:{path}")
            if path_matches(path, frozen):
                violations.append(f"frozen_interface:{path}")
            if path not in before:
                violations.append(f"addition_not_authorized:{path}")
            elif path not in after:
                violations.append(f"deletion_not_authorized:{path}")
            elif before[path].mode != after[path].mode:
                violations.append(f"mode_change_unsupported:{path}")
        if capture.claimed_changes is not None and tuple(sorted(capture.claimed_changes)) != changed:
            violations.append("change_claim_mismatch")
        if not changed:
            violations.append("candidate_has_no_changes")
        decision = AdmissionDecision(view.operation_id, view.task_id, view.sha256, capture.sha256,
                                     not violations, changed, tuple(sorted(violations)))
        self.persist(view.operation_id, "admission", decision)
        return decision

    def admitted_bytes(self, view: SourceView, capture: CapturedCandidate,
                       decision: AdmissionDecision) -> dict[str, bytes]:
        contents = self.verify_capture(view, capture)
        self.verify_record(view.operation_id, "admission", decision)
        if not decision.accepted or decision != self.admit(view, capture):
            raise CandidateError("candidate_not_admitted")
        return contents
