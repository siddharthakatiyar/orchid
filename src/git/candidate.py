"""Narrow, configuration-isolated Git object access for offline candidates.

The repository and this control directory are trusted inputs, never editor output.
Only ordinary non-bare repositories with their own .git directory are supported.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from pathlib import Path


class CandidateGitError(ValueError):
    """Unsafe repository identity, object, or plumbing operation."""


def real_directory(path: Path) -> Path:
    """Reject symlink components instead of resolving them into new authority."""
    path = Path(path)
    if not path.is_absolute() or path != Path(os.path.abspath(path)):
        raise CandidateGitError("candidate_directory_not_absolute_normalized")
    for component in (*reversed(path.parents), path):
        if not stat.S_ISDIR(component.lstat().st_mode):
            raise CandidateGitError("candidate_directory_not_real")
    return path


def object_id(kind: str, content: bytes, object_format: str) -> str:
    if object_format not in {"sha1", "sha256"}:
        raise CandidateGitError("candidate_object_format_unsupported")
    return hashlib.new(object_format, f"{kind} {len(content)}\0".encode() + content).hexdigest()


class CandidateGit:
    """Use installed plumbing against trusted metadata, with no ambient Git authority.

    Object sizes are checked before reading exact immutable Git objects. This is not
    a boundary against an attacker who can concurrently replace the trusted database.
    """

    def __init__(self, repository: Path, control: Path) -> None:
        self.repository = real_directory(repository)
        self.git_dir = real_directory(self.repository / ".git")
        self.control = real_directory(control)
        if self.control == self.repository or self.repository in self.control.parents:
            raise CandidateGitError("candidate_git_control_inside_repository")
        self.binary = Path("/usr/bin/git")
        info = self.binary.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o6022:
            raise CandidateGitError("candidate_git_executable_untrusted")
        self.binary_sha256 = hashlib.sha256(self.binary.read_bytes()).hexdigest()
        self.hooks = self.control / "empty-hooks"
        self.hooks.mkdir(mode=0o700, exist_ok=True)
        real_directory(self.hooks)
        self.home = self.control / "git-home"
        self.home.mkdir(mode=0o700, exist_ok=True)
        real_directory(self.home)
        if self.text("rev-parse", "--show-ref-format") != "files":
            raise CandidateGitError("candidate_ref_storage_unsupported")
        self.object_format = self.text("rev-parse", "--show-object-format")
        if self.object_format not in {"sha1", "sha256"}:
            raise CandidateGitError("candidate_object_format_unsupported")

    def environment(self) -> dict[str, str]:
        real_directory(self.git_dir)
        real_directory(self.hooks)
        if any(self.hooks.iterdir()):
            raise CandidateGitError("candidate_hooks_directory_not_empty")
        # Unsupported object indirection would expand the approved repository boundary.
        for name in ("objects/info/alternates", "info/grafts", "shallow"):
            if os.path.lexists(self.git_dir / name):
                raise CandidateGitError("candidate_git_indirection_unsupported")
        return {
            "PATH": "/usr/bin:/bin", "HOME": str(self.home), "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_ATTR_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
        }

    def run(self, *args: str, data: bytes | None = None,
            extra_environment: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess:
        # Deliberately not a general repository-command interface.
        if not args or args[0] not in {
            "rev-parse", "cat-file", "hash-object", "read-tree", "update-index",
            "write-tree", "commit-tree", "update-ref", "show-ref", "symbolic-ref",
            "check-ref-format", "for-each-ref",
        }:
            raise CandidateGitError("candidate_git_command_not_allowed")
        environment = self.environment()
        extras = extra_environment or {}
        if set(extras) - {"GIT_INDEX_FILE", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                          "GIT_AUTHOR_DATE", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                          "GIT_COMMITTER_DATE"}:
            raise CandidateGitError("candidate_git_environment_not_allowed")
        environment.update(extras)
        command = [str(self.binary), "--no-replace-objects", f"--git-dir={self.git_dir}",
                   f"--work-tree={self.repository}"]
        for setting in (f"core.hooksPath={self.hooks}", "commit.gpgSign=false",
                        "tag.gpgSign=false", "core.fsmonitor=false", "gc.auto=0",
                        "maintenance.auto=false", "credential.helper=", "diff.external=",
                        "core.attributesFile=/dev/null", "i18n.commitEncoding=UTF-8"):
            command.extend(("-c", setting))
        result = subprocess.run(command + list(args), input=data, capture_output=True,
                                env=environment, cwd=self.control, timeout=15, check=False)
        if check and result.returncode:
            raise CandidateGitError("candidate_git_operation_failed")
        return result

    def text(self, *args: str) -> str:
        return self.run(*args).stdout.decode("ascii").strip()

    def text_with_index(self, index: Path, *args: str) -> str:
        """Read plumbing results for an explicitly verified trusted worktree index."""
        real_directory(index.parent)
        info = index.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise CandidateGitError("candidate_index_aliased")
        return self.run(*args, extra_environment={"GIT_INDEX_FILE": str(index)}).stdout.decode("ascii").strip()

    def valid_oid(self, value: str) -> bool:
        width = 40 if self.object_format == "sha1" else 64
        return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{width}}}", value) is not None

    def read_object(self, oid: str, kind: str, *, limit: int) -> bytes:
        if not self.valid_oid(oid) or kind not in {"blob", "tree", "commit"}:
            raise CandidateGitError("candidate_object_identity_invalid")
        if self.text("cat-file", "-t", oid) != kind:
            raise CandidateGitError("candidate_object_type_invalid")
        size = int(self.text("cat-file", "-s", oid))
        if size < 0 or size > limit:
            raise CandidateGitError("candidate_object_size_exceeded")
        content = self.run("cat-file", kind, oid).stdout
        if len(content) != size or object_id(kind, content, self.object_format) != oid:
            raise CandidateGitError("candidate_object_content_mismatch")
        return content
