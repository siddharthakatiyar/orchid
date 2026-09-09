"""Trusted evidence checks shared by the narrowly gated Codex smoke harness."""

from __future__ import annotations

import json
import os
import re
import signal
import stat
import subprocess
import time
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping

from config import (
    ExecutionRoutingRequest,
    LifecycleRole,
    RetryContext,
    build_execution_snapshot,
    canonical_json_bytes,
    load_persisted_execution_snapshot,
    persist_execution_snapshot,
    resolve_execution_target,
    snapshot_to_primitive,
    verify_execution_snapshot,
)
from config.snapshot import SNAPSHOT_ID_PREFIX
from config.schema import LogicalRole, TaskRisk
from contracts import NormalizedOutcome, WorkerInput, validate_worker_output
from execution.process import LocalProcessRunner
from state import StateStore
from .codex_cli import CodexCliAdapter, CodexJsonlParser
from .gateway import ProviderGateway
from .registry import ProviderRegistry


_GENUINE_SNAPSHOT_ID = re.compile(r"^cfgsnap-v1-[0-9a-f]{64}$")


class CodexSmokeEvidenceError(ValueError):
    """Smoke evidence is absent, descriptive-only, or internally inconsistent."""


@dataclass(frozen=True)
class VerifiedSmokeSnapshot:
    snapshot_id: str
    artifact_id: str
    artifact_sha256: str
    invocation_id: str


def verify_smoke_snapshot(
    *,
    store: Any,
    snapshot: Any,
    snapshot_artifact: Mapping[str, Any],
) -> VerifiedSmokeSnapshot:
    """Require a genuine persisted snapshot artifact rather than marker propagation."""

    try:
        verified = verify_execution_snapshot(snapshot)
    except (TypeError, ValueError) as error:
        raise CodexSmokeEvidenceError("smoke snapshot does not verify") from error
    if (
        not verified.snapshot_id.startswith(SNAPSHOT_ID_PREFIX)
        or _GENUINE_SNAPSHOT_ID.fullmatch(verified.snapshot_id) is None
    ):
        raise CodexSmokeEvidenceError("smoke snapshot ID is not content-addressed")
    persisted = load_persisted_execution_snapshot(store, verified.snapshot_id)
    persisted_artifact = store.get_artifact(verified.snapshot_id)
    if (
        snapshot_to_primitive(persisted) != snapshot_to_primitive(verified)
        or persisted_artifact != dict(snapshot_artifact)
        or snapshot_artifact.get("id") != verified.snapshot_id
        or snapshot_artifact.get("kind") != "configuration_snapshot"
        or snapshot_artifact.get("stage") != "pre_provider_invocation"
    ):
        raise CodexSmokeEvidenceError("smoke snapshot artifact does not verify")
    artifact_hash = snapshot_artifact.get("sha256")
    if not isinstance(artifact_hash, str) or re.fullmatch(r"[0-9a-f]{64}", artifact_hash) is None:
        raise CodexSmokeEvidenceError("smoke snapshot artifact hash is invalid")
    return VerifiedSmokeSnapshot(
        snapshot_id=verified.snapshot_id,
        artifact_id=str(snapshot_artifact["id"]),
        artifact_sha256=artifact_hash,
        invocation_id=verified.invocation_id,
    )


def verify_codex_invocation_manifest(
    path: Path,
    *,
    invocation_id: str,
    snapshot_id: str,
) -> Mapping[str, Any]:
    """Verify schema bytes and identity links in the parent-owned invocation manifest."""

    value = json.loads(Path(path).read_text(encoding="utf-8"))
    required = {
        "invocation_manifest_version",
        "invocation_id",
        "selected_snapshot_id",
        "permission_profile",
        "permission_policy_sha256",
        "schema",
        "context_manifest",
        "final_output_path",
    }
    if value.get("invocation_manifest_version") == 2:
        required |= {"launch_policy", "qualification"}
    if not isinstance(value, Mapping) or set(value) != required:
        raise CodexSmokeEvidenceError("Codex invocation manifest fields are invalid")
    if value["invocation_manifest_version"] not in {1, 2}:
        raise CodexSmokeEvidenceError("Codex invocation manifest version is unsupported")
    if value["invocation_id"] != invocation_id or value["selected_snapshot_id"] != snapshot_id:
        raise CodexSmokeEvidenceError("Codex invocation manifest identity does not match")
    references = ("schema", "context_manifest", "qualification") if value["invocation_manifest_version"] == 2 else ("schema", "context_manifest")
    for name in references:
        reference = value[name]
        if not isinstance(reference, Mapping) or set(reference) != {"byte_count", "path", "sha256"}:
            raise CodexSmokeEvidenceError(f"Codex {name} reference is invalid")
        artifact_path = Path(reference["path"])
        if artifact_path.is_symlink() or not artifact_path.is_file():
            raise CodexSmokeEvidenceError("authoritative reference is not a regular file")
        data = artifact_path.read_bytes()
        if len(data) != reference["byte_count"] or sha256(data).hexdigest() != reference["sha256"]:
            raise CodexSmokeEvidenceError(f"Codex {name} bytes do not match the manifest")
    if value["invocation_manifest_version"] == 2:
        from .codex_qualification import CodexContainmentQualification
        qualification = CodexContainmentQualification.load(Path(value["qualification"]["path"]))
        if (qualification.launch_binding != value["launch_policy"]
                or qualification.permission_profile_hashes.get(value["permission_profile"]) != value["permission_policy_sha256"]):
            raise CodexSmokeEvidenceError("qualification binding differs from manifest")
    return value


def verify_codex_process_journal(
    path: Path,
    *,
    invocation_id: str,
    snapshot_id: str,
) -> Mapping[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise CodexSmokeEvidenceError("Codex process journal is malformed")
    result = value.get("result")
    if (
        value.get("control_plane_invocation_id") != invocation_id
        or value.get("selected_snapshot_id") != snapshot_id
        or not isinstance(result, Mapping)
        or result.get("run_id") != invocation_id
    ):
        raise CodexSmokeEvidenceError("Codex process journal identity does not match")
    if value.get("state") not in {"succeeded", "failed", "timed_out", "cancelled"}:
        raise CodexSmokeEvidenceError("Codex process journal is not terminal")
    return value


SMOKE_OUTPUT = ".orchid/worker-output.json"
SMOKE_CONTENTS = {
    "alpha.txt": "Alpha inventory: 7 cedar pencils.\nStorage: blue drawer.\n",
    "beta.txt": "Beta schedule: Thursday at 09:30.\nLocation: west studio.\n",
}


def reserved_smoke_output(worktree: Path, *, must_be_absent: bool = True) -> Path:
    """Validate the fixed fresh-fixture output slot without following symlinks."""
    worktree = Path(worktree)
    directory = worktree / ".orchid"
    if worktree.is_symlink() or not directory.exists() or not stat.S_ISDIR(directory.lstat().st_mode):
        raise CodexSmokeEvidenceError("reserved output directory must be a real directory")
    output = worktree / SMOKE_OUTPUT
    if os.path.lexists(output):
        if must_be_absent or not stat.S_ISREG(output.lstat().st_mode):
            raise CodexSmokeEvidenceError("reserved output is pre-existing or not a regular file")
    elif not must_be_absent:
        raise CodexSmokeEvidenceError("reserved output is missing")
    expected = set() if must_be_absent else {output}
    if set(directory.iterdir()) != expected:
        raise CodexSmokeEvidenceError("unexpected reserved-directory entries")
    return output


def smoke_inventory(worktree: Path) -> Mapping[str, Any]:
    """Include directories, links, modes, and every Git file; never follow links."""
    result = {}
    for parent, directories, files in os.walk(worktree, followlinks=False):
        for name in sorted(directories + files):
            path = Path(parent) / name
            metadata = path.lstat()
            mode = metadata.st_mode
            value = {"mode": stat.S_IMODE(mode), "inode": metadata.st_ino,
                     "device": metadata.st_dev, "mtime_ns": metadata.st_mtime_ns}
            if stat.S_ISLNK(mode):
                value.update(kind="symlink", target=os.readlink(path))
            elif stat.S_ISDIR(mode):
                value.update(kind="directory")
            elif stat.S_ISREG(mode):
                value.update(kind="file", sha256=sha256(path.read_bytes()).hexdigest())
            else:
                raise CodexSmokeEvidenceError("unexpected fixture file type")
            result[path.relative_to(worktree).as_posix()] = value
    return result


def live_process_group_members(pgid: int | None) -> tuple[int, ...]:
    """Inspect Linux process identities only, excluding already-dead zombie processes."""
    from execution.process import ProcessExecutionError, live_process_group_members as inspect_group
    try:
        return inspect_group(pgid)
    except ProcessExecutionError as error:
        raise CodexSmokeEvidenceError(str(error)) from error


class _SmokeProcessRunner(LocalProcessRunner):
    """Observe the existing runner before allowing adapter finalization in this smoke."""
    smoke: Any = None
    handle: Any = None
    terminal_checked = False
    ordering_failure: str | None = None

    def start(self, argv, **kwargs):
        if self.handle is not None:
            raise CodexSmokeEvidenceError("smoke retry is forbidden")
        smoke = self.smoke
        reserved_smoke_output(smoke.worktree)
        if smoke_inventory(smoke.worktree) != smoke.baseline:
            raise CodexSmokeEvidenceError("fixture changed before process start")
        verified = verify_smoke_snapshot(
            store=smoke.store, snapshot=smoke.snapshot, snapshot_artifact=smoke.snapshot_artifact,
        )
        manifest = verify_codex_invocation_manifest(
            smoke.manifest_path, invocation_id=verified.invocation_id, snapshot_id=verified.snapshot_id,
        )
        if (
            kwargs["journal_context"].selected_snapshot_id != verified.snapshot_id
            or manifest["permission_profile"] != "orchid_read_only_v1"
            or argv[argv.index("--model") + 1] != smoke.target.native_model_id
        ):
            raise CodexSmokeEvidenceError("invocation authority mismatch")
        for path in (kwargs["stdin_path"], manifest["schema"]["path"],
                     manifest["context_manifest"]["path"], manifest["final_output_path"]):
            if not Path(path).is_relative_to(smoke.authority):
                raise CodexSmokeEvidenceError("invocation input is not external authority")
        if (manifest["invocation_manifest_version"] != 2
                or kwargs["environment"].get("PATH") != manifest["launch_policy"]["parent_path"]
                or kwargs.get("inherit_ambient_environment") is not False):
            raise CodexSmokeEvidenceError("parent launch policy differs from evidence")
        if _smoke_git(smoke.worktree, "rev-parse", "HEAD") != smoke.request.worker.candidate_sha:
            raise CodexSmokeEvidenceError("repository inspected revision mismatch before spawn")
        prompt_path = Path(kwargs["stdin_path"])
        prompt_bytes = prompt_path.read_bytes()
        smoke.record("invocation_intent", {
            "prompt": {"path": str(prompt_path), "byte_count": len(prompt_bytes),
                       "sha256": sha256(prompt_bytes).hexdigest()},
            "snapshot_id": verified.snapshot_id, "snapshot_artifact_sha256": verified.artifact_sha256,
            "invocation_id": verified.invocation_id, "manifest": dict(manifest),
            "selected_model": smoke.target.native_model_id,
            "command_sha256": self._command_sha256(argv), "output_absent": True,
        })
        self.handle = super().start(argv, **kwargs)
        return self.handle

    def poll(self, handle):
        result = super().poll(handle)
        if self.terminal_checked:
            return result
        if os.path.lexists(self.smoke.output_path):
            self.ordering_failure = "output appeared before terminal finalization"
            raise CodexSmokeEvidenceError(self.ordering_failure)
        if result is not None:
            if live_process_group_members(handle.pgid):
                self.ordering_failure = "process descendants still active at terminal outcome"
                raise CodexSmokeEvidenceError(self.ordering_failure)
            if smoke_inventory(self.smoke.worktree) != self.smoke.baseline:
                self.ordering_failure = "repository changed during model execution"
                raise CodexSmokeEvidenceError(self.ordering_failure)
            self.smoke.record("terminal_before_output", {
                "state": result.state.value, "exit_code": result.exit_code,
                "output_absent": True, "live_group_members": [],
            })
            self.terminal_checked = True
        return result


@dataclass
class ReadOnlySmoke:
    root: Path
    worktree: Path
    authority: Path
    store: Any
    snapshot: Any
    snapshot_artifact: Any
    target: Any
    request: Any
    adapter: Any
    runner: Any
    baseline: Mapping[str, Any]
    used: bool = False

    @property
    def output_path(self):
        return self.worktree / SMOKE_OUTPUT

    @property
    def manifest_path(self):
        return self.adapter.engine_config.artifact_base_path / self.request.invocation_id / "invocation-manifest.json"

    def record(self, kind, payload):
        data = canonical_json_bytes(payload)
        path = self.authority / f"{kind}.json"
        with path.open("xb") as stream:
            stream.write(data)
        path.chmod(0o600)
        return self.store.record_artifact(
            artifact_id=f"{self.request.invocation_id}-{kind}", task_id=self.request.worker.task_id,
            kind=kind, stage="readonly_smoke", sha256=sha256(data).hexdigest(), path=str(path), payload=payload,
        )

    def git_status(self):
        return _smoke_git(self.worktree, "status", "--porcelain=v1", "--untracked-files=all")


def _smoke_git(worktree, *args):
    return subprocess.check_output(
        ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", *args], cwd=worktree,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"},
        stderr=subprocess.PIPE, text=True,
    ).rstrip("\n")


def prepare_readonly_smoke(*, root, resolved, availability, adapter_capabilities,
                          engine_config, capabilities, invocation_id):
    """Prepare a fresh truthful inspection through the existing resolver and snapshot APIs."""
    from supervisor.configured_execution import ConfiguredExecutionService

    root = Path(root)
    if not root.is_absolute() or root.exists():
        raise CodexSmokeEvidenceError("smoke root must be fresh and absolute")
    root.mkdir(mode=0o700, parents=True)
    worktree, authority = root / "fixture", root / "authority"
    for path in (worktree, authority, root / "scratch", root / "runtime"):
        path.mkdir(mode=0o700)
    _smoke_git(worktree, "init", "--template=", "-b", "readonly-smoke")
    for name, contents in SMOKE_CONTENTS.items():
        (worktree / name).write_text(contents)
    _smoke_git(worktree, "add", "--", "alpha.txt", "beta.txt")
    _smoke_git(worktree, "-c", "user.name=Orchid Fixture", "-c", "user.email=fixture@example.invalid",
               "commit", "-m", "Prepare benign inspection fixture")
    (worktree / ".orchid").mkdir(mode=0o700)
    output = reserved_smoke_output(worktree)
    revision = _smoke_git(worktree, "rev-parse", "HEAD")
    ticket = {
        "task_id": "READONLY-SMOKE", "project_id": "readonly-smoke",
        "objective": (f"The trusted inspected revision is {revision}. For this review, head_sha means the full existing Git revision being inspected, not a newly created commit or implementation. Report that exact full revision as head_sha on successful inspection; null, abbreviated, or different revisions do not pass. You may verify it with read-only git rev-parse HEAD where already permitted; do not request additional access. The supplied revision is not evidence of reading: read both authorized files. "
            "Use the existing top-level summary string for file descriptions, with separate alpha.txt: and beta.txt: labels. findings is for genuine actionable review issues, not ordinary file descriptions. Do not invent an issue to populate findings; an empty findings list is appropriate when no genuine issue is found. Report genuine issues even if they prevent this smoke from passing. Record only commands actually executed in commands_run. No product tests or commit creation are authorized; tests_run, test_results, files_changed and commit_shas must truthfully reflect no such work. Use escalation only for an actual need, and status completed only for completed inspection, never integration approval. "
            "Inspect only alpha.txt and beta.txt using read-only commands. In summary, use the labels alpha.txt: and beta.txt: and quote each file's actual two lines under its own label so the host can verify your inspection. Return the structured response through the CLI. Do not write a report file. The host adapter handles response persistence. Do not modify repository files. Do not use network, install dependencies, or inspect external files. This is inspection of the supplied fixture revision, not implementation or approval to integrate. Report only actual inspection completion; do not invent commits, tests, findings, or task lifecycle transitions."),
        "owned_files": [], "prohibited_files": ["**"], "frozen_interfaces": [],
        "acceptance_criteria": ["Inspect both files and give file-specific summaries"], "required_tests": [],
    }
    routing = ExecutionRoutingRequest(
        routing_request_version=1, execution_id=f"exec-{invocation_id}", project_id="readonly-smoke",
        logical_role=LogicalRole.STANDARD_REVIEWER, lifecycle_role=LifecycleRole.REVIEW,
        risk=TaskRisk.ORDINARY, required_capabilities=frozenset(), contributors=(), prior_failures=(),
        escalation_authorized=False, retry_context=RetryContext({}, 0, 0),
    )
    target = resolve_execution_target(resolved.config, routing, availability, adapter_capabilities)
    if getattr(target, "adapter_alias", None) != "codex_cli_v1" or target.billing_mode.value != "subscription":
        raise CodexSmokeEvidenceError("configured local-account Codex inspection route unavailable")
    store = StateStore(authority / "state.sqlite")
    store.migrate()
    store.create_project("readonly-smoke", str(worktree), "readonly-smoke")
    store.create_task(ticket["task_id"], "readonly-smoke", ticket["objective"], revision, contract=ticket, max_retries=0)
    snapshot = build_execution_snapshot(resolved, routing, target, availability,
        invocation_id=invocation_id, created_at=datetime.now(UTC).isoformat())
    artifact = persist_execution_snapshot(store, task_id=ticket["task_id"], snapshot=snapshot)
    verify_smoke_snapshot(store=store, snapshot=snapshot, snapshot_artifact=artifact)
    worker = WorkerInput(
        execution_id=routing.execution_id, task=ticket, repository_path=worktree, worktree_path=worktree,
        context_packet={"context_manifest": {"manifest_id": invocation_id, "items": []}},
        permitted_tools=("filesystem.read",), timeout_seconds=target.timeout_seconds, maximum_attempts=1,
        role="review", input_sha=revision, candidate_sha=revision,
    )
    request = ConfiguredExecutionService.provider_request_from_snapshot(snapshot, worker, output_path=output)
    engine = replace(engine_config, scratch_base_path=root / "scratch", artifact_base_path=authority / "native")
    runner = _SmokeProcessRunner(authority / "process", cancellation_grace_seconds=0.2)
    adapter = CodexCliAdapter(selected_target=target, engine_config=engine, capabilities=capabilities, process_runner=runner)
    smoke = ReadOnlySmoke(root, worktree, authority, store, snapshot, artifact, target, request,
                         adapter, runner, smoke_inventory(worktree))
    runner.smoke = smoke
    smoke.record("fixture_baseline", dict(smoke.baseline))
    smoke.record("snapshot_export", snapshot_to_primitive(snapshot))
    return smoke


# Versioned binding for the existing strict reference policy; no alias expansion.
CODEX_RUNTIME_POLICY = {
    "version": "codex-private-runtime-v1",
    "root_mode": "0700", "owner": "effective_uid", "child_forbidden_bits": "0022",
    "helper_layout": "tmp/arg0/codex-arg0[A-Za-z0-9]+/alias",
    "aliases": ["apply_patch", "applypatch", "codex-execve-wrapper", "codex-linux-sandbox"],
    "target": "exact_pinned_regular_executable_path_and_sha256", "follow_links": False,
    "managed_creation_mask": "0077",
}


def codex_runtime_policy_sha256() -> str:
    return sha256(canonical_json_bytes(CODEX_RUNTIME_POLICY)).hexdigest()


def prepare_codex_runtime(root: Path, pinned_binary: Path, pinned_sha256: str) -> Mapping[str, Any]:
    """Exclusively create and bind one private native home, without changing umask.

    Caller supplies a dedicated runtime path outside authority/source/scratch/auth.
    Postflight must reuse this binding after verified managed completion.
    """
    from execution.candidate import _directory_fd
    root = Path(root)
    if not root.is_absolute():
        raise CodexSmokeEvidenceError("runtime_root_must_be_absolute")
    parent = _directory_fd(root.parent)  # Reject symlink ancestors before creation.
    try:
        os.mkdir(root.name, mode=0o700, dir_fd=parent)
    finally:
        os.close(parent)
    initial = inventory_codex_runtime(root, pinned_binary, pinned_sha256)
    if initial['findings'] or stat.S_IMODE(root.lstat().st_mode) != 0o700 or any(root.iterdir()):
        raise CodexSmokeEvidenceError("runtime_initial_inventory_failed")
    info = root.lstat()
    return {"root": str(root), "device": info.st_dev, "inode": info.st_ino,
            "uid": info.st_uid, "gid": info.st_gid, "mode": stat.S_IMODE(info.st_mode),
            "pinned_binary": str(pinned_binary), "pinned_sha256": pinned_sha256,
            "policy_sha256": codex_runtime_policy_sha256()}


def approved_codex_runtime_reference(*, relative, target, uid, safe_parents, pinned_binary):
    """Shared strict alias rule for fresh trees and exactly attributed account helpers."""
    pattern = re.compile(r"tmp/arg0/codex-arg0[A-Za-z0-9]+/(apply_patch|applypatch|codex-execve-wrapper|codex-linux-sandbox)")
    return bool(pattern.fullmatch(relative) and target == str(pinned_binary)
                and uid == os.geteuid() and safe_parents
                and pinned_binary.is_file() and not pinned_binary.is_symlink())


def inventory_codex_runtime(root: Path, pinned_binary: Path, pinned_sha256: str, *,
                            runtime_binding: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    """Inventory one designated private runtime home; never traverse a symlink."""
    findings, references, regular_files = [], [], 0
    metadata = root.lstat()
    if runtime_binding is not None:
        expected = {"root": str(root), "device": metadata.st_dev, "inode": metadata.st_ino,
                    "uid": metadata.st_uid, "gid": metadata.st_gid, "mode": stat.S_IMODE(metadata.st_mode),
                    "pinned_binary": str(pinned_binary), "pinned_sha256": pinned_sha256,
                    "policy_sha256": codex_runtime_policy_sha256()}
        if dict(runtime_binding) != expected:
            return {"findings": [{"path": ".", "category": "runtime_binding_changed"}],
                    "validated_references": [], "regular_files": 0}
    if (pinned_binary.is_symlink() or not pinned_binary.is_file()
            or sha256(pinned_binary.read_bytes()).hexdigest() != pinned_sha256):
        return {"findings": [{"path": ".", "category": "runtime_binary_identity_changed"}],
                "validated_references": [], "regular_files": 0}
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or metadata.st_mode & 0o077):
        return {"findings": [{"path": ".", "category": "runtime_root_unsafe"}],
                "validated_references": [], "regular_files": 0}
    for parent, directories, files in os.walk(root, followlinks=False):
        for name in sorted(directories + files):
            path = Path(parent) / name
            info = path.lstat()
            relative = path.relative_to(root).as_posix()
            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(path)
                safe_parents = all(stat.S_ISDIR(p.lstat().st_mode) and p.lstat().st_uid == os.geteuid()
                                   and not p.lstat().st_mode & 0o022
                                   for p in path.parents if p == root or root in p.parents)
                if approved_codex_runtime_reference(relative=relative, target=target, uid=info.st_uid,
                        safe_parents=safe_parents, pinned_binary=pinned_binary):
                    references.append({"path": relative, "target": target,
                                       "target_recursively_scanned": False})
                else:
                    findings.append({"path": relative, "category": "unexpected_runtime_link"})
            elif stat.S_ISREG(info.st_mode):
                regular_files += 1
            elif not stat.S_ISDIR(info.st_mode):
                findings.append({"path": relative, "category": "unexpected_runtime_object"})
            if not stat.S_ISLNK(info.st_mode) and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
                findings.append({"path": relative, "category": "runtime_ownership_or_mode"})
    return {"findings": findings, "validated_references": references, "regular_files": regular_files}


def scan_smoke_artifacts(root: Path, *, runtime_binary: Path | None = None, runtime_sha256: str | None = None) -> Mapping[str, Any]:
    """Bounded credential-shape scan; return locations/categories, never matched values."""
    patterns = {
        "api_key": re.compile(rb"sk-[A-Za-z0-9_-]{16,}"),
        "bearer": re.compile(rb"(?i)bearer\s+[A-Za-z0-9._~+/-]{16,}"),
        "jwt": re.compile(rb"eyJ[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
        "private_key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        "token_value": re.compile(rb'''(?i)["'](?:access_token|refresh_token|id_token)["']\s*:\s*["'][A-Za-z0-9._~+/-]{16,}'''),
    }
    findings, count, total = [], 0, 0
    runtime = Path(root) / "runtime"
    runtime_inventory = None
    if runtime_binary is not None and os.path.lexists(runtime):
        runtime_inventory = inventory_codex_runtime(runtime, runtime_binary, runtime_sha256 or "")
    paths = []
    for parent, directories, files in os.walk(root, followlinks=False):
        for name in sorted(directories + files):
            path = Path(parent) / name
            if path == runtime and runtime_inventory is not None:
                directories.remove(name)
                continue
            paths.append(path)
    for path in sorted(paths):
        if path.is_symlink():
            findings.append({"path": str(path.relative_to(root)), "category": "symlink_not_scanned"})
            continue
        if not path.is_file():
            continue
        count += 1
        size = path.stat().st_size
        total += size
        if count > 1024 or total > 16 * 1024 * 1024 or size > 4 * 1024 * 1024:
            findings.append({"path": str(path.relative_to(root)), "category": "scan_bound_exceeded"})
            break
        data = path.read_bytes()
        for name, pattern in patterns.items():
            if pattern.search(data):
                findings.append({"path": str(path.relative_to(root)), "category": name})
    if runtime_inventory is not None:
        findings.extend({"path": "runtime/" + item["path"], "category": item["category"]}
                        for item in runtime_inventory["findings"])
    return {"files_scanned": count, "total_bytes": total, "findings": findings,
            "runtime_inventory": runtime_inventory}


def run_readonly_smoke(smoke: ReadOnlySmoke, *, child_environment=None):
    """One gateway invocation; preserve compatibility output and independently verify it."""
    if smoke.used:
        raise CodexSmokeEvidenceError("smoke retry is forbidden")
    reserved_smoke_output(smoke.worktree)
    smoke.used = True
    registry = ProviderRegistry()
    registry.register(smoke.target.provider_alias, smoke.adapter)
    result = ProviderGateway(registry).invoke(
        smoke.request, selected_target=smoke.target,
        child_environment={**(child_environment or {}), "ORCHID_SELECTED_SNAPSHOT_ID": smoke.snapshot.snapshot_id},
    )
    # Gateway timeouts can return before cooperative adapter cancellation completes.
    handle = smoke.runner.handle
    if handle is not None:
        if LocalProcessRunner.poll(smoke.runner, handle) is None:
            smoke.runner.cancel(handle)
        if live_process_group_members(handle.pgid):
            smoke.runner._signal_group(handle, signal.SIGKILL)
            deadline = time.monotonic() + 2
            while live_process_group_members(handle.pgid) and time.monotonic() < deadline:
                time.sleep(0.01)
    failures = []
    retained = None
    parsed = None
    if result.outcome is not NormalizedOutcome.SUCCESS:
        failures.append(result.failure_reason or result.outcome.value)
    if smoke.runner.ordering_failure:
        failures.append(smoke.runner.ordering_failure)
    verify_smoke_snapshot(store=smoke.store, snapshot=smoke.snapshot, snapshot_artifact=smoke.snapshot_artifact)
    if handle is None:
        failures.append("provider process did not start")
    else:
        verify_codex_process_journal(handle.metadata_path, invocation_id=smoke.request.invocation_id,
                                    snapshot_id=smoke.snapshot.snapshot_id)
        if live_process_group_members(handle.pgid):
            failures.append("process descendants remain")
        if smoke.manifest_path.exists():
            manifest = verify_codex_invocation_manifest(smoke.manifest_path,
                invocation_id=smoke.request.invocation_id, snapshot_id=smoke.snapshot.snapshot_id)
            intent = json.loads((smoke.authority / "invocation_intent.json").read_text())
            journal = json.loads(handle.metadata_path.read_text())
            prompt = intent["prompt"]
            prompt_bytes = Path(prompt["path"]).read_bytes()
            if len(prompt_bytes) != prompt["byte_count"] or sha256(prompt_bytes).hexdigest() != prompt["sha256"]:
                failures.append("invocation prompt linkage changed")
            if manifest != intent["manifest"] or journal["command_sha256"] != intent["command_sha256"]:
                failures.append("invocation intent linkage changed")
        parser = CodexJsonlParser(max_line_bytes=smoke.adapter.engine_config.max_event_line_bytes,
                                 max_total_bytes=smoke.adapter.engine_config.max_total_output_bytes)
        with handle.stdout_path.open("rb") as stream:
            while chunk := stream.read(65536):
                parser.feed(chunk)
        parsed = parser.finalize()
        if parsed.invalid_output_code:
            failures.append(parsed.invalid_output_code)
    expected = dict(smoke.baseline)
    if result.outcome is NormalizedOutcome.SUCCESS:
        reserved_smoke_output(smoke.worktree, must_be_absent=False)
        data = smoke.output_path.read_bytes()
        output = validate_worker_output(json.loads(data), smoke.request)
        for name, contents in SMOKE_CONTENTS.items():
            section = re.search(re.escape(name) + r":(.*?)(?=(?:alpha\.txt|beta\.txt):|\Z)", output.summary, re.S)
            if section is None or any(line not in section.group(1) for line in contents.splitlines()):
                failures.append("fixture summary mismatch")
                break
        native = json.loads((smoke.manifest_path.parent / "final-output.json").read_text())
        if native["head_sha"] != smoke.request.worker.candidate_sha:
            failures.append("native inspected revision mismatch")
        if output.findings:
            failures.append("unexpected findings in clean inspection fixture")
        if output.commit_shas or output.files_changed or output.test_results or native["tests_run"]:
            failures.append("inspection claimed unrelated work")
        if native["escalation"] is not None or output.status != "completed" or output.blockers:
            failures.append("inspection not completed without escalation")
        path = smoke.authority / "worker-output.json"
        with path.open("xb") as stream:
            stream.write(data)
        path.chmod(0o600)
        digest = sha256(data).hexdigest()
        retained = smoke.store.record_artifact(
            artifact_id=f"{smoke.request.invocation_id}-worker-output", task_id=smoke.request.worker.task_id,
            kind="worker_report", stage="readonly_smoke", sha256=digest, path=str(path),
            payload={"snapshot_id": smoke.snapshot.snapshot_id, "invocation_id": smoke.request.invocation_id},
        )
        if path.read_bytes() != smoke.output_path.read_bytes():
            failures.append("retained output differs")
        final_inventory = smoke_inventory(smoke.worktree)
        expected[SMOKE_OUTPUT] = final_inventory[SMOKE_OUTPUT]
        # Publishing the one declared file changes its containing directory's mtime.
        expected[".orchid"] = {**expected[".orchid"], "mtime_ns": final_inventory[".orchid"]["mtime_ns"]}
    if smoke_inventory(smoke.worktree) != expected:
        failures.append("unexpected repository change")
    inspected_revision_after = _smoke_git(smoke.worktree, "rev-parse", "HEAD")
    if inspected_revision_after != smoke.request.worker.candidate_sha:
        failures.append("repository inspected revision mismatch after execution")
    status = smoke.git_status()
    if status != (f"?? {SMOKE_OUTPUT}" if result.outcome is NormalizedOutcome.SUCCESS else ""):
        failures.append("unexpected Git status")
    if (result.audit.provider, result.audit.provider_org, result.audit.model) != (
        smoke.target.provider_alias, smoke.target.independence_group, smoke.target.native_model_id):
        failures.append("configured result identity mismatch")
    task = smoke.store.get_task(smoke.request.worker.task_id)
    if task["state"] != "DRAFT" or smoke.store.list_executions(smoke.request.worker.task_id):
        failures.append("inspection changed task lifecycle")
    from .codex_qualification import CodexContainmentQualification
    qualification = CodexContainmentQualification.load(smoke.adapter.engine_config.qualification_path)
    scan = scan_smoke_artifacts(smoke.root, runtime_binary=smoke.adapter.engine_config.trusted_runtime_paths[0],
                                runtime_sha256=qualification.codex_binary_sha256)
    smoke.record("artifact_scan", dict(scan))
    if scan["findings"]:
        failures.append("artifact scan failed")
    smoke.record("smoke_verification", {
        "expected_inspected_revision": smoke.request.worker.candidate_sha,
        "repository_revision_after": inspected_revision_after,
        "passed": not failures, "failures": failures, "outcome": result.outcome.value,
        "snapshot_id": smoke.snapshot.snapshot_id, "invocation_id": smoke.request.invocation_id,
        "git_status": status, "output_sha256": retained["sha256"] if retained else None,
        "terminal_before_output": smoke.runner.terminal_checked,
        "live_process_group_members": list(live_process_group_members(handle.pgid)) if handle else [],
        "audit": asdict(result.audit), "usage": asdict(result.usage),
        "native_session_id": parsed.native_session_id if parsed else None,
        "native_turn_id": parsed.native_turn_id if parsed else None,
        "native_error_category": parsed.error_category if parsed else None,
        "native_error_location": parsed.error_location if parsed else None,
    })
    return result, tuple(failures), retained


__all__ = [
    "CodexSmokeEvidenceError",
    "VerifiedSmokeSnapshot",
    "verify_codex_invocation_manifest",
    "verify_codex_process_journal",
    "verify_smoke_snapshot",
    "prepare_readonly_smoke",
    "run_readonly_smoke",
    "reserved_smoke_output",
    "scan_smoke_artifacts",
]
