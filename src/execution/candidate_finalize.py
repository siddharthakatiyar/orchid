"""Trusted offline commit construction, CAS publication, and object verification.

No worker contract bridge, model dispatch, review, integration, or task transition
lives here. Captured bytes and durable intents are the only finalization inputs.
"""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import canonical_json_bytes
from config.snapshot import sha256_hex
from execution.candidate import (
    AdmissionDecision, CandidateError, CandidateInputs, CapturedCandidate, SourceView,
    _identity, _inventory, read_trusted_file,
)
from git.candidate import object_id


class FinalizationInterrupted(RuntimeError):
    """Deterministic fixture interruption; restart using the original verified inputs."""


@dataclass(frozen=True)
class CommitIdentity:
    name: str
    email: str
    timestamp: int

    def __post_init__(self) -> None:
        if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}", self.name) is None
                or self.name != self.name.strip()
                or re.fullmatch(r"[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+", self.email) is None
                or not isinstance(self.timestamp, int) or isinstance(self.timestamp, bool)
                or not 0 <= self.timestamp < 2**40):
            raise CandidateError("candidate_commit_identity_invalid")

    @property
    def git_line(self) -> str:
        return f"{self.name} <{self.email}> {self.timestamp} +0000"


@dataclass(frozen=True)
class FinalizationIntent:
    operation_id: str
    task_id: str
    repository: str
    object_format: str
    base_sha: str
    source_sha256: str
    capture_sha256: str
    admission_sha256: str
    candidate_ref: str
    expected_old_sha: str | None
    message: str
    author: CommitIdentity
    committer: CommitIdentity
    protected_sha256: str
    git_binary: str
    git_binary_sha256: str
    version: str = "candidate-finalization-intent/v1"

    @property
    def sha256(self) -> str:
        return sha256_hex(canonical_json_bytes(self))


@dataclass(frozen=True)
class FinalizationReceipt:
    operation_id: str
    task_id: str
    intent_sha256: str
    admission_sha256: str
    base_sha: str
    tree_id: str
    commit_id: str
    candidate_ref: str
    provenance: str = "orchid_trusted_finalizer"
    version: str = "candidate-finalization-receipt/v1"


@dataclass(frozen=True)
class ObjectVerification:
    operation_id: str
    candidate_sha: str
    tree_id: str
    admission_sha256: str
    changed_paths: tuple[str, ...]
    checks: tuple[str, ...]
    verified: bool = True
    version: str = "candidate-object-verification/v1"


class CandidateFinalizer:
    def __init__(self, inputs: CandidateInputs) -> None:
        self.inputs = inputs
        self.git = inputs.git

    def candidate_ref(self, operation_id: str) -> str:
        self.inputs._artifact_id(operation_id, "finalization")
        return f"refs/orchid/candidates/{self.inputs.task['task_id']}/{operation_id}"

    def _validate_ref(self, operation_id: str, candidate_ref: str) -> None:
        if candidate_ref != self.candidate_ref(operation_id):
            raise CandidateError("candidate_ref_not_authorized")
        self.git.run("check-ref-format", candidate_ref)

    def _current_ref(self, candidate_ref: str) -> str | None:
        # The initial files-ref backend may not alias namespace directories or
        # hard-link a ref into protected storage. Git-level symrefs are checked next.
        current = self.git.git_dir
        components = candidate_ref.split("/")
        for index, component in enumerate(components):
            current = current / component
            if not os.path.lexists(current):
                break
            info = current.lstat()
            if index < len(components) - 1:
                if not stat.S_ISDIR(info.st_mode):
                    raise CandidateError("candidate_ref_aliased")
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise CandidateError("candidate_ref_aliased")
        symbolic = self.git.run("symbolic-ref", "-q", candidate_ref, check=False)
        if symbolic.returncode == 0:
            raise CandidateError("candidate_ref_symbolic")
        if symbolic.returncode != 1:
            raise CandidateError("candidate_ref_uncertain")
        exists = self.git.run("show-ref", "--exists", candidate_ref, check=False)
        if exists.returncode == 2:
            return None
        if exists.returncode != 0:
            raise CandidateError("candidate_ref_uncertain")
        result = self.git.run("show-ref", "--verify", "--hash", candidate_ref, check=False)
        if result.returncode != 0:
            raise CandidateError("candidate_ref_uncertain")
        value = result.stdout.decode("ascii").strip()
        if not self.git.valid_oid(value):
            raise CandidateError("candidate_ref_uncertain")
        return value

    def _message(self, operation_id: str) -> str:
        requirement = self.inputs.task["required_commit"]
        if requirement["minimum_count"] != 1:
            raise CandidateError("candidate_commit_count_unsupported")
        subject = requirement["message_subject"]
        trailers = {key: value.replace("${execution_id}", operation_id)
                    for key, value in requirement["trailers"].items()}
        if (trailers.get("Orchid-Task") != self.inputs.task["task_id"]
                or trailers.get("Orchid-Execution") != operation_id):
            raise CandidateError("candidate_commit_trailer_identity_invalid")
        if (subject != subject.strip() or any(c in subject for c in "\r\n\0")
                or any(re.fullmatch(r"[A-Za-z0-9-]+", key) is None for key in trailers)
                or any(any(c in value for c in "\r\n\0") or value != value.strip()
                       for value in trailers.values())):
            raise CandidateError("candidate_commit_message_invalid")
        return subject + "\n\n" + "".join(f"{key}: {trailers[key]}\n" for key in sorted(trailers))

    def _protected_state(self, candidate_ref: str) -> dict[str, Any]:
        # .git is excluded only in this trusted checkout-preservation inventory.
        # Candidate capture never ignores any name.
        files, directories, _, identities = _inventory(self.git.repository, self.inputs.limits,
                                                       self.git.object_format, trusted_checkout=True)
        metadata = {}
        for name in ("HEAD", "index"):
            path = self.git.git_dir / name
            if os.path.lexists(path):
                data = read_trusted_file(path, self.inputs.limits.manifest_bytes)
                metadata[name] = {"sha256": sha256_hex(data), "identity": _identity(path.lstat())}
            else:
                metadata[name] = None
        lines = self.git.text("for-each-ref", f"--count={self.inputs.limits.max_entries + 1}",
                              "--format=%(refname)%00%(objectname)%00%(symref)").splitlines()
        if len(lines) > self.inputs.limits.max_entries:
            raise CandidateError("candidate_ref_count_exceeded")
        refs = []
        for line in lines:
            name, oid, symbolic = line.split("\0")
            if name != candidate_ref:
                refs.append((name, oid, symbolic))
        return {"files": files, "directories": directories, "identities": identities,
                "metadata": metadata, "protected_refs": tuple(sorted(refs))}

    def _load_record(self, operation: str, stage: str) -> dict[str, Any] | None:
        row = self.inputs.store.get_artifact(self.inputs._artifact_id(operation, stage))
        if row is None:
            return None
        self.inputs.verify_record(operation, stage, row["payload"])
        return row["payload"]

    def _protected_matches(self, operation: str, candidate_ref: str, expected_hash: str,
                           handoff_intent_sha256: str | None = None) -> None:
        recorded = self._load_record(operation, "protected")
        if recorded is None or sha256_hex(canonical_json_bytes(recorded)) != expected_hash:
            raise CandidateError("candidate_protected_checkout_changed")
        expected = recorded
        if handoff_intent_sha256 is not None:
            transition = self._load_record(operation, "handoff-intent")
            assignment = self._load_record(operation, "assignment")
            receipt = self._load_record(operation, "receipt")
            if (transition is None or assignment is None or receipt is None
                    or sha256_hex(canonical_json_bytes(transition)) != handoff_intent_sha256
                    or transition['assignment_sha256'] != sha256_hex(canonical_json_bytes(assignment))
                    or transition['candidate_ref'] != candidate_ref
                    or transition['candidate_sha'] != receipt['commit_id']
                    or transition['expected_old_sha'] != receipt['base_sha']
                    or transition['branch'] != assignment['branch']
                    or transition['branch'] != f"refs/heads/task/{self.inputs.task['task_id']}/{operation}"
                    or transition['execution_id'] != operation
                    or assignment['execution_id'] != operation
                    or assignment['base_sha'] != receipt['base_sha']):
                raise CandidateError('candidate_handoff_transition_invalid')
            current = self._current_ref(transition['branch'])
            old = [transition['branch'], transition['expected_old_sha'], '']
            if old not in recorded['protected_refs'] or current not in {old[1], transition['candidate_sha']}:
                raise CandidateError('candidate_handoff_transition_conflict')
            expected = {**recorded, 'protected_refs': [
                [item[0], current, ''] if item == old else item for item in recorded['protected_refs']]}
            if self._load_record(operation, 'supervisor-route') is not None:
                from supervisor.candidate_execution import authorized_protected_state
                expected = authorized_protected_state(self.inputs, operation, expected,
                    inspect_blocked=getattr(self, "inspect_blocked", False))
        if canonical_json_bytes(self._protected_state(candidate_ref)) != canonical_json_bytes(expected):
            raise CandidateError("candidate_protected_checkout_changed")

    def _tree(self, view: SourceView, capture: CapturedCandidate, decision: AdmissionDecision,
              *, write: bool) -> str:
        """Rewrite only affected raw base trees, preserving every other entry byte-for-byte.

        Equivalent explicit tree construction avoids either a worktree staging area
        or an index. Even unexposed/empty subtrees retain their original object IDs.
        """
        files = {item.path: item for item in capture.files}
        replacements = {path: files[path] for path in decision.changed_paths}
        base = self.git.read_object(view.base_sha, "commit", limit=self.inputs.limits.manifest_bytes)
        tree = base.split(b"\n", 1)[0][5:].decode("ascii")
        width = 20 if self.git.object_format == "sha1" else 32
        visited: set[str] = set()

        def rewrite(oid: str, prefix: str) -> str:
            raw = self.git.read_object(oid, "tree", limit=self.inputs.limits.manifest_bytes)
            offset = 0
            chunks = []
            while offset < len(raw):
                end = raw.index(b"\0", offset)
                entry = raw[offset:end]
                mode, name = entry.decode("ascii").split(" ", 1)
                old_oid = raw[end + 1:end + 1 + width].hex()
                path = f"{prefix}/{name}" if prefix else name
                new_oid = old_oid
                if mode == "40000" and any(item.startswith(path + "/") for item in replacements):
                    new_oid = rewrite(old_oid, path)
                elif path in replacements:
                    replacement = replacements[path]
                    if mode != replacement.mode:
                        raise CandidateError("candidate_tree_mode_mismatch")
                    new_oid = replacement.object_id
                    visited.add(path)
                chunks.append(entry + b"\0" + bytes.fromhex(new_oid))
                offset = end + 1 + width
            content = b"".join(chunks)
            expected = object_id("tree", content, self.git.object_format)
            if write and content != raw:
                actual = self.git.run("hash-object", "-w", "-t", "tree", "--stdin", "--no-filters", data=content).stdout.decode().strip()
                if actual != expected:
                    raise CandidateError("candidate_tree_identity_mismatch")
            return expected

        result = rewrite(tree, "")
        if visited != set(replacements):
            raise CandidateError("candidate_tree_changes_missing")
        return result

    def _commit_bytes(self, intent: FinalizationIntent, tree: str) -> bytes:
        return (f"tree {tree}\nparent {intent.base_sha}\nauthor {intent.author.git_line}\n"
                f"committer {intent.committer.git_line}\n\n{intent.message}").encode("utf-8")

    def finalize(self, view: SourceView, capture: CapturedCandidate, decision: AdmissionDecision, *,
                 candidate_ref: str, expected_old_sha: str | None,
                 author: CommitIdentity, committer: CommitIdentity,
                 interrupt_after: str | None = None) -> FinalizationReceipt:
        if interrupt_after not in {None, "objects", "publication"}:
            raise CandidateError("candidate_interruption_point_invalid")
        contents = self.inputs.admitted_bytes(view, capture, decision)
        operation = view.operation_id
        self._validate_ref(operation, candidate_ref)
        if expected_old_sha is not None:
            self.git.read_object(expected_old_sha, "commit", limit=self.inputs.limits.manifest_bytes)
        existing_intent = self._load_record(operation, "intent")
        current_ref = self._current_ref(candidate_ref)
        if existing_intent is None and current_ref != expected_old_sha:
            raise CandidateError("candidate_ref_conflict")
        protected = self._load_record(operation, "protected")
        if protected is None:
            protected = self._protected_state(candidate_ref)
            self.inputs.persist(operation, "protected", protected)
        intent = FinalizationIntent(operation, view.task_id, view.repository, view.object_format,
                                    view.base_sha, view.sha256, capture.sha256, decision.sha256,
                                    candidate_ref, expected_old_sha, self._message(operation), author,
                                    committer, sha256_hex(canonical_json_bytes(protected)),
                                    str(self.git.binary), self.git.binary_sha256)
        self.inputs.persist(operation, "intent", intent)
        self._protected_matches(operation, candidate_ref, intent.protected_sha256)
        tree = self._tree(view, capture, decision, write=False)
        expected_commit_bytes = self._commit_bytes(intent, tree)
        expected_commit = object_id("commit", expected_commit_bytes, self.git.object_format)
        receipt = FinalizationReceipt(operation, view.task_id, intent.sha256, decision.sha256,
                                      view.base_sha, tree, expected_commit, candidate_ref)
        recorded_objects = self._load_record(operation, "objects")
        completed = self._load_record(operation, "receipt")
        for stage, record in (("objects", recorded_objects), ("receipt", completed)):
            if record is not None:
                self.inputs.verify_record(operation, stage, receipt)
        object_exists = self.git.run("cat-file", "-e", expected_commit, check=False).returncode == 0
        if recorded_objects is not None or completed is not None or object_exists:
            # Recorded objects are evidence, not permission to silently recreate missing
            # or corrupt objects. An unreceipted object can be reconciled from the intent.
            self._verify_actual_objects(view, capture, decision, receipt, intent)
        else:
            for path in decision.changed_paths:
                expected = next(item.object_id for item in capture.files if item.path == path)
                actual = self.git.run("hash-object", "-w", "--stdin", "--no-filters", data=contents[path]).stdout.decode().strip()
                if actual != expected:
                    raise CandidateError("candidate_blob_identity_mismatch")
            if self._tree(view, capture, decision, write=True) != tree:
                raise CandidateError("candidate_tree_identity_mismatch")
            environment = {}
            for role, identity in (("AUTHOR", author), ("COMMITTER", committer)):
                environment.update({f"GIT_{role}_NAME": identity.name, f"GIT_{role}_EMAIL": identity.email,
                                    f"GIT_{role}_DATE": f"@{identity.timestamp} +0000"})
            actual_commit = self.git.run("commit-tree", "--no-gpg-sign", tree, "-p", view.base_sha,
                                         data=intent.message.encode(), extra_environment=environment).stdout.decode().strip()
            if (actual_commit != expected_commit or self.git.read_object(actual_commit, "commit",
                    limit=self.inputs.limits.manifest_bytes) != expected_commit_bytes):
                raise CandidateError("candidate_commit_identity_mismatch")
        if completed is not None:
            self.verify(view, capture, decision, receipt, intent=intent)
            return receipt
        if interrupt_after == "objects":
            raise FinalizationInterrupted("after_commit_object_before_publication")
        self.inputs.persist(operation, "objects", receipt)
        # Verify sealed bytes and protected state again before the only ref side effect.
        self.inputs.admitted_bytes(view, capture, decision)
        self._protected_matches(operation, candidate_ref, intent.protected_sha256)
        current_ref = self._current_ref(candidate_ref)
        if current_ref != expected_commit:
            if current_ref != expected_old_sha:
                raise CandidateError("candidate_ref_conflict")
            old = expected_old_sha or "0" * len(expected_commit)
            # --no-deref prevents a concurrent symbolic ref from redirecting the write.
            # The expected old ID still supplies CAS; protected refs are checked afterwards.
            result = self.git.run("update-ref", "--no-deref", candidate_ref, expected_commit, old, check=False)
            if result.returncode:
                raise CandidateError("candidate_ref_conflict")
        if interrupt_after == "publication":
            raise FinalizationInterrupted("after_publication_before_completion")
        self.verify(view, capture, decision, receipt, intent=intent)
        self.inputs.persist(operation, "receipt", receipt)
        return receipt

    def verify(self, view: SourceView, capture: CapturedCandidate, decision: AdmissionDecision,
               receipt: FinalizationReceipt, *, intent: FinalizationIntent | None = None,
               handoff_intent_sha256: str | None = None) -> ObjectVerification:
        self.inputs.admitted_bytes(view, capture, decision)
        stored = self._load_record(view.operation_id, "intent")
        if stored is None:
            raise CandidateError("candidate_finalization_intent_missing")
        if intent is None:
            payload = dict(stored)
            payload["author"] = CommitIdentity(**payload["author"])
            payload["committer"] = CommitIdentity(**payload["committer"])
            intent = FinalizationIntent(**payload)
        self.inputs.verify_record(view.operation_id, "intent", intent)
        self.inputs.verify_record(view.operation_id, "objects", receipt)
        self._validate_ref(view.operation_id, receipt.candidate_ref)
        if (receipt.intent_sha256 != intent.sha256 or receipt.admission_sha256 != decision.sha256
                or receipt.base_sha != view.base_sha or receipt.task_id != view.task_id
                or receipt.operation_id != view.operation_id or intent.admission_sha256 != decision.sha256):
            raise CandidateError("candidate_receipt_identity_mismatch")
        actual_changes = self._verify_actual_objects(view, capture, decision, receipt, intent)
        expected_tree = receipt.tree_id
        if self._current_ref(receipt.candidate_ref) != receipt.commit_id:
            raise CandidateError("candidate_ref_conflict")
        self._protected_matches(view.operation_id, receipt.candidate_ref, intent.protected_sha256,
                                handoff_intent_sha256)
        evidence = ObjectVerification(view.operation_id, receipt.commit_id, expected_tree, decision.sha256,
                                      actual_changes, ("exact_parent", "exact_tree", "source_blobs_and_modes",
                                      "owned_prohibited_and_unexposed_scope", "subject_and_trailers",
                                      "explicit_commit_identity", "candidate_ref", "protected_checkout_and_refs"))
        self.inputs.persist(view.operation_id, "object-verification", evidence)
        return evidence

    def _verify_actual_objects(self, view: SourceView, capture: CapturedCandidate,
                               decision: AdmissionDecision, receipt: FinalizationReceipt,
                               intent: FinalizationIntent) -> tuple[str, ...]:
        raw = self.git.read_object(receipt.commit_id, "commit", limit=self.inputs.limits.manifest_bytes)
        expected_tree = self._tree(view, capture, decision, write=False)
        if receipt.tree_id != expected_tree or raw != self._commit_bytes(intent, expected_tree):
            raise CandidateError("candidate_actual_commit_mismatch")
        # Independent full Git-object inventory: compare all blobs/modes, not a finalizer summary.
        original = self.inputs.base_files()
        if original != view.base_entries:
            raise CandidateError("candidate_original_base_mismatch")
        expected_files = {item.path: item for item in original}
        captured_files = {item.path: item for item in capture.files}
        for path in decision.changed_paths:
            expected_files[path] = captured_files[path]
        actual_files = self.inputs.revision_files(receipt.commit_id)
        if actual_files != tuple(sorted(expected_files.values(), key=lambda item: item.path)):
            raise CandidateError("candidate_actual_tree_mismatch")
        actual_by_path = {item.path: item for item in actual_files}
        actual_changes = tuple(sorted(item.path for item in original if actual_by_path.get(item.path) != item))
        if actual_changes != decision.changed_paths:
            raise CandidateError("candidate_actual_scope_mismatch")
        return actual_changes
