"""Fail-closed Codex native permission-profile capability primitives.

The capability detector is deliberately pure.  It consumes sanitized output already observed
from the installed CLI and never discovers configuration, authentication, or credentials itself.
Runtime profile rendering and host qualification are added in later checkpoints.
"""

from __future__ import annotations

from .codex_launch import APPROVED_BWRAP

import json
import os
import shutil
import stat
from dataclasses import dataclass, replace
from glob import has_magic
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Sequence


PERMISSION_CAPABILITY_FIELDS = (
    "supports_permission_profiles",
    "supports_default_permissions",
    "supports_permission_profile_extends",
    "supports_root_deny",
    "supports_minimal_read",
    "supports_workspace_root_rules",
    "supports_tmpdir_deny",
    "supports_slash_tmp_deny",
    "supports_filesystem_permission_rules",
    "supports_network_disable",
    "supports_permission_selection",
    "supports_shell_environment_none",
    "supports_shell_environment_set",
    "supports_execution_scoped_permission_config",
    "supports_local_account_with_execution_scoped_permissions",
)

ORCHID_WORKSPACE_PROFILE = "orchid_workspace_only_v1"
ORCHID_READ_ONLY_PROFILE = "orchid_read_only_v1"
MODEL_SHELL_PATH = "/usr/bin:/bin"
MODEL_SHELL_LOCALE = "C.UTF-8"
PERMISSION_GLOB_SCAN_MAX_DEPTH = 64
MAX_REPOSITORY_ENTRIES = 100_000
MAX_AUTHORIZED_WRITE_FILES = 4_096


class CodexPermissionError(ValueError):
    """A permission profile or repository boundary cannot be built safely."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class CodexInvocationScratch:
    root: Path
    home: Path
    tmp: Path
    cache: Path
    config: Path
    parent_tmp: Path | None = None
    protected_roots: tuple[Path, ...] = ()
    directory_identities: tuple[tuple[str, int, int, int, int], ...] = ()

    @classmethod
    def create(
        cls,
        *,
        scratch_base: Path,
        invocation_id: str,
        worktree_path: Path,
        parent_tmp: Path | None = None,
        protected_roots: Sequence[Path] = (),
    ) -> "CodexInvocationScratch":
        base = Path(scratch_base)
        worktree = Path(worktree_path).resolve(strict=True)
        if not base.is_absolute():
            raise CodexPermissionError(
                "codex_scratch_base_invalid", "scratch base must be absolute"
            )
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        if parent_tmp is not None and base != base.resolve(strict=True):
            raise CodexPermissionError("codex_temp_path_invalid", "scratch base must be canonical and unlinked")
        base = base.resolve(strict=True)
        stat = base.stat()
        if stat.st_uid != os.geteuid() or stat.st_mode & 0o077:
            raise CodexPermissionError(
                "codex_scratch_base_unsafe",
                "scratch base must be control-plane-owned and private",
            )
        if base == worktree or worktree in base.parents:
            raise CodexPermissionError(
                "codex_scratch_inside_worktree",
                "execution scratch must remain outside the assigned worktree",
            )
        if not invocation_id or any(value in invocation_id for value in ("/", "\\")):
            raise CodexPermissionError(
                "codex_scratch_invocation_invalid", "scratch invocation name is unsafe"
            )
        root = base / invocation_id
        parent = None
        protected = ()
        if parent_tmp is not None:
            parent = Path(parent_tmp)
            _private_directory_identity(parent)
            protected = tuple(Path(p).resolve(strict=True) for p in (worktree, *protected_roots))
            if (any(_inside(root, p) or _inside(p, root) for p in (parent, *protected))
                    or any(_inside(parent, p) or _inside(p, parent) for p in protected)):
                raise CodexPermissionError("codex_temp_overlap", "parent temp, protected storage and worker scratch must be separate")
        try:
            root.mkdir(mode=0o700)
            children = {
                name: root / name for name in ("home", "tmp", "cache", "config")
            }
            for path in children.values():
                path.mkdir(mode=0o700)
        except OSError as error:
            raise CodexPermissionError(
                "codex_scratch_create_failed", "fresh invocation scratch is unavailable"
            ) from error
        scratch = cls(root=root, **children)
        if parent_tmp is not None:
            assert parent is not None
            paths = (parent, base, root, *children.values())
            identities = tuple(_private_directory_identity(p) for p in paths)
            scratch = replace(scratch, parent_tmp=parent, protected_roots=protected,
                              directory_identities=identities)
        return scratch

    def validate_temp_mapping(self) -> None:
        if self.parent_tmp is None:
            return
        if self.tmp != self.root / "tmp" or any(
            getattr(self, name) != self.root / name for name in ("home", "cache", "config")
        ):
            raise CodexPermissionError("codex_temp_path_invalid", "worker temp must be the prepared scratch child")
        paths = (self.parent_tmp, self.root.parent, self.root, self.home, self.tmp, self.cache, self.config)
        if tuple(_private_directory_identity(p) for p in paths) != self.directory_identities:
            raise CodexPermissionError("codex_temp_identity_changed", "prepared temporary directory was substituted")
        if (any(_inside(self.root, p) or _inside(p, self.root) for p in (self.parent_tmp, *self.protected_roots))
                or any(_inside(self.parent_tmp, p) or _inside(p, self.parent_tmp) for p in self.protected_roots)):
            raise CodexPermissionError("codex_temp_overlap", "temporary mapping overlaps protected storage")

    def cleanup(self) -> None:
        shutil.rmtree(self.root)


def _private_directory_identity(path: Path) -> tuple[str, int, int, int, int]:
    try:
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise ValueError("noncanonical")
        for ancestor in (path, *path.parents):
            if ancestor.is_symlink():
                raise ValueError("linked")
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("not private")
        return str(path), info.st_dev, info.st_ino, info.st_uid, info.st_mode
    except (OSError, ValueError, RuntimeError) as error:
        raise CodexPermissionError("codex_temp_path_invalid", "temporary directories must be prepared, canonical, owned and mode 0700") from error


@dataclass(frozen=True)
class CodexPermissionProfile:
    name: str
    lifecycle_role: str
    worktree_path: Path
    scratch: CodexInvocationScratch
    filesystem: Mapping[str, Any]
    network: Mapping[str, Any]
    shell_environment: Mapping[str, str]
    extends: str | None
    config_overrides: tuple[str, ...]
    canonical_config: str
    canonical_sha256: str
    policy_sha256: str
    temp_binding_sha256: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "worktree_path", Path(self.worktree_path))
        object.__setattr__(self, "filesystem", MappingProxyType(dict(self.filesystem)))
        object.__setattr__(self, "network", MappingProxyType(dict(self.network)))
        object.__setattr__(
            self, "shell_environment", MappingProxyType(dict(self.shell_environment))
        )
        object.__setattr__(self, "config_overrides", tuple(self.config_overrides))


def temp_mapping_record(profile: CodexPermissionProfile) -> dict[str, Any]:
    scratch = profile.scratch
    return {"parent_tmp": str(scratch.parent_tmp), "worker_root": str(scratch.root),
            "worker_tmp": str(scratch.tmp), "directories": scratch.directory_identities,
            "protected_roots": tuple(map(str, scratch.protected_roots)),
            "shell_environment": dict(profile.shell_environment),
            "canonical_sha256": profile.canonical_sha256, "policy_sha256": profile.policy_sha256}


def bind_temp_profile(profile: CodexPermissionProfile) -> CodexPermissionProfile:
    if profile.scratch.parent_tmp is None:
        return profile
    binding = sha256(json.dumps(temp_mapping_record(profile), sort_keys=True).encode()).hexdigest()
    return replace(profile, temp_binding_sha256=binding)


def validate_temp_profile(profile: CodexPermissionProfile) -> None:
    if profile.scratch.parent_tmp is None:
        if profile.temp_binding_sha256 is not None or profile.scratch.directory_identities:
            raise CodexPermissionError("codex_temp_binding_invalid", "prepared mapping was removed")
        return
    scratch = profile.scratch
    scratch.validate_temp_mapping()
    filesystem = profile.filesystem
    if (profile.extends is not None or ":tmpdir" in filesystem
            or filesystem.get(str(scratch.tmp)) != "write"
            or filesystem.get(str(scratch.parent_tmp)) != "deny"
            or filesystem.get(":root") != "deny" or filesystem.get(":slash_tmp") != "deny"
            or profile.shell_environment.get("TMPDIR") != str(scratch.tmp)
            or any(profile.shell_environment.get(k, str(scratch.tmp)) != str(scratch.tmp) for k in ("TMP", "TEMP"))):
        raise CodexPermissionError("codex_temp_mapping_mismatch", "environment and concrete temporary permissions disagree")
    table = {"filesystem": dict(filesystem), "network": dict(profile.network)}
    expected = (f"default_permissions={_toml_string(profile.name)}",
                f"permissions.{profile.name}={_toml_value(table)}",
                'shell_environment_policy.inherit="none"',
                f"shell_environment_policy.set={_toml_value(profile.shell_environment)}",
                'web_search="disabled"')
    canonical = "\n".join(expected) + "\n"
    if (profile.config_overrides != expected or profile.canonical_config != canonical
            or profile.canonical_sha256 != sha256(canonical.encode()).hexdigest()
            or profile.temp_binding_sha256 != bind_temp_profile(profile).temp_binding_sha256):
        raise CodexPermissionError("codex_temp_binding_invalid", "stale temporary policy/environment binding")


def _toml_string(value: str) -> str:
    if "\x00" in value:
        raise CodexPermissionError(
            "codex_permission_value_invalid", "permission config cannot contain NUL"
        )
    return json.dumps(value, ensure_ascii=True)


def _toml_value(value: Any) -> str:
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if type(value) is int and value >= 0:
        return str(value)
    if isinstance(value, Mapping):
        return "{" + ",".join(
            f"{_toml_string(str(key))}={_toml_value(value[key])}"
            for key in sorted(value)
        ) + "}"
    raise CodexPermissionError(
        "codex_permission_value_invalid", "permission config has an unsupported value"
    )


def _path_rule(path: Path) -> str:
    resolved = Path(path).resolve(strict=True)
    if not resolved.is_absolute():
        raise CodexPermissionError(
            "codex_permission_path_invalid", "permission paths must be absolute"
        )
    return str(resolved)


def _workspace_rules(lifecycle_role: str) -> dict[str, str]:
    writable = lifecycle_role in {"implement", "revise"}
    rules = {
        ".": "read",
        ".codex/**": "deny",
        ".env": "deny",
        ".env.*": "deny",
        "**/.codex": "deny",
        "**/.codex/**": "deny",
        "**/.env": "deny",
        "**/.env.*": "deny",
    }
    if writable:
        rules[".git"] = "read"
        rules["**/.git"] = "deny"
        rules["**/.git/**"] = "deny"
    return rules


def _network_rules() -> dict[str, Any]:
    return {
        "dangerously_allow_all_unix_sockets": False,
        "enabled": False,
        "unix_sockets": {},
    }


def permission_policy_sha256(
    *,
    lifecycle_role: str,
    trusted_runtime_paths: Sequence[Path],
    git_read_path_count: int = 0,
    prepared_temp: bool = False,
) -> str:
    """Hash stable policy semantics while abstracting per-invocation authorized paths."""

    if lifecycle_role not in {"implement", "revise", "review"}:
        raise CodexPermissionError(
            "codex_permission_role_invalid", "unsupported lifecycle role"
        )
    if git_read_path_count < 0:
        raise CodexPermissionError(
            "codex_git_path_count_invalid", "Git read path count cannot be negative"
        )
    writable = lifecycle_role in {"implement", "revise"}
    name = ORCHID_WORKSPACE_PROFILE if writable else ORCHID_READ_ONLY_PROFILE
    workspace_rules = _workspace_rules(lifecycle_role)
    if writable:
        workspace_rules["<authorized_existing_regular_files>"] = "write"
    filesystem: dict[str, Any] = {
        ":root": "deny",
        ":minimal": "read",
        APPROVED_BWRAP: "read",
        ":tmpdir": "deny",
        ":slash_tmp": "deny",
        ":workspace_roots": workspace_rules,
        "glob_scan_max_depth": PERMISSION_GLOB_SCAN_MAX_DEPTH,
        "<scratch_root>": "write",
    }
    runtime_paths = tuple(trusted_runtime_paths)
    if not runtime_paths:
        raise CodexPermissionError(
            "codex_runtime_paths_missing", "an exact Codex runtime path is required"
        )
    for path in runtime_paths:
        filesystem[_path_rule(path)] = "read"
    # Validated linked-worktree metadata paths are invocation-specific and always constrained
    # beneath the authoritative repository's .git tree, so they do not alter the policy hash.
    profile_table: dict[str, Any] = {
        "filesystem": filesystem,
        "network": _network_rules(),
    }
    if writable:
        profile_table["extends"] = ":workspace"
    shell = {
        "HOME": "<scratch_root>/home",
        "LANG": MODEL_SHELL_LOCALE,
        "LC_ALL": MODEL_SHELL_LOCALE,
        "PATH": MODEL_SHELL_PATH,
        "TMPDIR": "<scratch_root>/tmp",
        "XDG_CACHE_HOME": "<scratch_root>/cache",
        "XDG_CONFIG_HOME": "<scratch_root>/config",
    }
    canonical = "\n".join(
        (
            f"default_permissions={_toml_string(name)}",
            f"permissions.{name}={_toml_value(profile_table)}",
            'shell_environment_policy.inherit="none"',
            f"shell_environment_policy.set={_toml_value(shell)}",
            'web_search="disabled"',
        )
    ) + "\n"
    baseline = sha256(canonical.encode("utf-8")).hexdigest()
    if prepared_temp:
        return sha256(json.dumps({"baseline": baseline, "temp_mapping": "prepared-concrete-v1",
                                  "protected_runtime_projection": "root-deny-exact-files-v1",
                                  "extends": None}, sort_keys=True).encode()).hexdigest()
    return baseline


def build_permission_profile(
    *,
    lifecycle_role: str,
    worktree_path: Path,
    scratch: CodexInvocationScratch,
    trusted_runtime_paths: Sequence[Path],
    git_read_paths: Sequence[Path] = (),
    authorized_write_paths: Sequence[Path] = (),
) -> CodexPermissionProfile:
    """Render the exact deterministic installed-Codex permission config for one run."""

    if lifecycle_role not in {"implement", "revise", "review"}:
        raise CodexPermissionError(
            "codex_permission_role_invalid", "unsupported lifecycle role"
        )
    worktree = Path(worktree_path).resolve(strict=True)
    writable = lifecycle_role in {"implement", "revise"}
    name = ORCHID_WORKSPACE_PROFILE if writable else ORCHID_READ_ONLY_PROFILE
    extends = ":workspace" if writable else None
    workspace_rules = _workspace_rules(lifecycle_role)
    if not writable and authorized_write_paths:
        raise CodexPermissionError(
            "codex_review_write_paths_forbidden",
            "review profiles cannot receive repository write paths",
        )
    for path in sorted(set(Path(item) for item in authorized_write_paths)):
        resolved = Path(path).resolve(strict=True)
        if (
            not resolved.is_file()
            or resolved.is_symlink()
            or not _inside(resolved, worktree)
        ):
            raise CodexPermissionError(
                "codex_authorized_write_path_invalid",
                "authorized writes require existing regular worktree files",
            )
        workspace_rules[resolved.relative_to(worktree).as_posix()] = "write"
    filesystem: dict[str, Any] = {
        ":root": "deny",
        ":minimal": "read",
        APPROVED_BWRAP: "read",
        ":tmpdir": "deny",
        ":slash_tmp": "deny",
        ":workspace_roots": workspace_rules,
        "glob_scan_max_depth": PERMISSION_GLOB_SCAN_MAX_DEPTH,
        _path_rule(scratch.root): "write",
    }
    runtime_paths = tuple(trusted_runtime_paths)
    if not runtime_paths:
        raise CodexPermissionError(
            "codex_runtime_paths_missing", "an exact Codex runtime path is required"
        )
    for path in (*runtime_paths, *tuple(git_read_paths)):
        filesystem[_path_rule(path)] = "read"
    if scratch.parent_tmp is not None:
        scratch.validate_temp_mapping()
        if any(_inside(Path(p).resolve(), temporary) or _inside(temporary, Path(p).resolve())
               for p in (worktree, *runtime_paths, *git_read_paths)
               for temporary in (scratch.root, scratch.parent_tmp)):
            raise CodexPermissionError("codex_temp_overlap", "temporary storage overlaps source or runtime")
        del filesystem[":tmpdir"]
        filesystem[str(scratch.parent_tmp)] = "deny"
        filesystem[str(scratch.tmp)] = "write"
        for protected in scratch.protected_roots:
            if protected == worktree:
                continue
            nested_runtime = [Path(p) for p in runtime_paths if protected in Path(p).parents]
            if nested_runtime:
                # The pinned renderer applies explicit deny masks AFTER read-only
                # mounts. Masking HOME would hide the exact approved executable.
                # Keep this ancestor unmounted under :root=deny instead: only the
                # already-authorized individual runtime files are projected.
                # Never use this for a broad read, a system root, or a Git root.
                system_roots = tuple(Path(p) for p in (
                    '/bin', '/sbin', '/usr', '/etc', '/lib', '/lib64',
                    '/nix/store', '/run/current-system/sw'))
                if (any(not p.is_file() or p.is_symlink() for p in nested_runtime)
                        or any(_inside(p, protected) or _inside(protected, p)
                               for p in (*system_roots, *map(Path, git_read_paths)))
                        or any(_inside(protected, Path(p)) for p in runtime_paths)):
                    raise CodexPermissionError('codex_protected_runtime_overlap',
                        'protected ancestor cannot safely project the exact runtime')
                continue
            filesystem[str(protected)] = "deny"
        # A retained parent deny already covers its descendants. The pinned
        # renderer cannot install another mask beneath that sealed mount.
        masked = [p for p in scratch.protected_roots if filesystem.get(str(p)) == "deny"]
        for protected in masked:
            if any(parent in protected.parents for parent in masked):
                del filesystem[str(protected)]
        extends = None
    network = _network_rules()
    shell_environment = {
        "HOME": str(scratch.home),
        "LANG": MODEL_SHELL_LOCALE,
        "LC_ALL": MODEL_SHELL_LOCALE,
        "PATH": MODEL_SHELL_PATH,
        "TMPDIR": str(scratch.tmp),
        "XDG_CACHE_HOME": str(scratch.cache),
        "XDG_CONFIG_HOME": str(scratch.config),
    }
    profile_table: dict[str, Any] = {
        "filesystem": filesystem,
        "network": network,
    }
    if extends is not None:
        profile_table["extends"] = extends
    overrides = (
        f"default_permissions={_toml_string(name)}",
        f"permissions.{name}={_toml_value(profile_table)}",
        'shell_environment_policy.inherit="none"',
        f"shell_environment_policy.set={_toml_value(shell_environment)}",
        'web_search="disabled"',
    )
    canonical = "\n".join(overrides) + "\n"
    result = CodexPermissionProfile(
        name=name,
        lifecycle_role=lifecycle_role,
        worktree_path=worktree,
        scratch=scratch,
        filesystem=filesystem,
        network=network,
        shell_environment=shell_environment,
        extends=extends,
        config_overrides=overrides,
        canonical_config=canonical,
        canonical_sha256=sha256(canonical.encode("utf-8")).hexdigest(),
        policy_sha256=permission_policy_sha256(
            lifecycle_role=lifecycle_role,
            trusted_runtime_paths=runtime_paths,
            git_read_path_count=len(tuple(git_read_paths)),
            prepared_temp=scratch.parent_tmp is not None,
        ),
    )

    if scratch.parent_tmp is not None:
        result = bind_temp_profile(result)
        validate_temp_profile(result)
    return result


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _validate_relative_policy_path(value: str, *, field: str) -> None:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise CodexPermissionError(
            "codex_repository_path_escape",
            f"{field} contains a path outside the assigned worktree",
        )


def _context_paths(value: Any, *, key: str | None = None):
    if isinstance(value, Mapping):
        for child_key, child in value.items():
            yield from _context_paths(child, key=str(child_key))
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from _context_paths(child, key=key)
    elif isinstance(value, str) and key is not None:
        normalized = key.lower().replace("-", "_")
        if normalized in {"path", "paths", "file", "files"} or normalized.endswith(
            ("_path", "_paths", "_file", "_files")
        ):
            yield value


def _git_read_paths(worktree: Path, repository: Path) -> tuple[Path, ...]:
    dot_git = worktree / ".git"
    if not dot_git.exists():
        return ()
    if dot_git.is_symlink():
        raise CodexPermissionError(
            "codex_git_control_path_unsafe", ".git cannot be a symlink"
        )
    if dot_git.is_dir():
        return ()
    try:
        text = dot_git.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise CodexPermissionError(
            "codex_git_control_path_unsafe", "Git control file cannot be validated"
        ) from error
    if len(text) > 4096 or not text.startswith("gitdir: "):
        raise CodexPermissionError(
            "codex_git_control_path_unsafe", "Git control file is malformed"
        )
    raw = text.splitlines()[0][len("gitdir: ") :]
    git_dir = Path(raw)
    if not git_dir.is_absolute():
        git_dir = dot_git.parent / git_dir
    git_dir = git_dir.resolve(strict=True)
    allowed_git_root = (repository / ".git").resolve(strict=True)
    if not _inside(git_dir, allowed_git_root):
        raise CodexPermissionError(
            "codex_git_control_path_escape",
            "Git control path is outside repository metadata",
        )
    paths = [git_dir]
    common_file = git_dir / "commondir"
    if common_file.is_file():
        raw_common = common_file.read_text(encoding="utf-8").strip()
        common = Path(raw_common)
        if not common.is_absolute():
            common = git_dir / common
        common = common.resolve(strict=True)
        if not _inside(common, allowed_git_root):
            raise CodexPermissionError(
                "codex_git_control_path_escape",
                "Git common metadata is outside repository metadata",
            )
        paths.append(common)
    return tuple(paths)


def validate_repository_boundary(request: Any) -> tuple[Path, ...]:
    """Reject repository-controlled paths that could escape the assigned worktree."""

    worktree = Path(request.worker.worktree_path).resolve(strict=True)
    repository = Path(request.worker.repository_path).resolve(strict=True)
    if not worktree.is_dir() or not repository.is_dir():
        raise CodexPermissionError(
            "codex_worktree_invalid", "repository and worktree must be directories"
        )
    for field in ("owned_files", "prohibited_files"):
        values = request.worker.task.get(field, ())
        if isinstance(values, str) or not isinstance(values, (tuple, list)):
            raise CodexPermissionError(
                "codex_repository_path_invalid", f"{field} must be a path sequence"
            )
        for value in values:
            if not isinstance(value, str):
                raise CodexPermissionError(
                    "codex_repository_path_invalid", f"{field} contains a non-text path"
                )
            _validate_relative_policy_path(value, field=field)
    entry_count = 0
    for root, directories, files in os.walk(worktree, followlinks=False):
        for name in (*directories, *files):
            candidate = Path(root) / name
            entry_count += 1
            if entry_count > MAX_REPOSITORY_ENTRIES:
                raise CodexPermissionError(
                    "codex_repository_entry_limit_exceeded",
                    "repository exceeds the bounded permission scan entry limit",
                )
            if len(candidate.relative_to(worktree).parts) > PERMISSION_GLOB_SCAN_MAX_DEPTH:
                raise CodexPermissionError(
                    "codex_repository_depth_exceeded",
                    "repository exceeds the qualified permission glob depth",
                )
            if not candidate.is_symlink():
                continue
            try:
                target = candidate.resolve(strict=False)
            except RuntimeError as error:
                raise CodexPermissionError(
                    "codex_repository_symlink_escape", "repository symlink is cyclic"
                ) from error
            if not _inside(target, worktree):
                raise CodexPermissionError(
                    "codex_repository_symlink_escape",
                    "repository symlink resolves outside the assigned worktree",
                )
    for value in _context_paths(request.worker.context_packet):
        path = Path(value)
        if ".." in path.parts:
            raise CodexPermissionError(
                "codex_context_path_escape", "context packet contains parent traversal"
            )
        resolved = (path if path.is_absolute() else worktree / path).resolve(
            strict=False
        )
        if not _inside(resolved, worktree):
            raise CodexPermissionError(
                "codex_context_path_escape",
                "context packet path resolves outside the assigned worktree",
            )
    output = Path(request.output_path).resolve(strict=False)
    if output == worktree or not _inside(output, worktree):
        raise CodexPermissionError(
            "codex_output_path_escape", "provider output escapes the assigned worktree"
        )
    return _git_read_paths(worktree, repository)


def authorized_worktree_write_paths(request: Any) -> tuple[Path, ...]:
    """Resolve owned-file patterns to existing regular files without granting creation rights."""

    if request.worker.role not in {"implement", "revise"}:
        return ()
    worktree = Path(request.worker.worktree_path).resolve(strict=True)
    selected: set[Path] = set()
    for raw in request.worker.task.get("owned_files", ()):
        # On Python 3.11 and 3.12 a terminal ** only enumerates directories.
        # Spell out the final component so recursive file ownership is portable.
        pattern = raw + "/*" if raw == "**" or raw.endswith("/**") else raw
        candidates = worktree.glob(pattern) if has_magic(pattern) else (worktree / pattern,)
        for candidate in candidates:
            if (
                not candidate.exists()
                or candidate.is_symlink()
                or not candidate.is_file()
            ):
                continue
            relative = candidate.relative_to(worktree)
            if any(
                part == ".git"
                or part == ".codex"
                or part == ".env"
                or part.startswith(".env.")
                for part in relative.parts
            ):
                raise CodexPermissionError(
                    "codex_owned_protected_path",
                    "owned files cannot include Git, Codex, or environment controls",
                )
            selected.add(candidate.resolve(strict=True))
            if len(selected) > MAX_AUTHORIZED_WRITE_FILES:
                raise CodexPermissionError(
                    "codex_authorized_write_limit_exceeded",
                    "owned files exceed the bounded exact-write limit",
                )
    return tuple(sorted(selected))


@dataclass(frozen=True)
class CodexPermissionCapabilityObservations:
    """Sanitized installed-output slice used to decide permission support."""

    version_output: str
    exec_help: str
    sandbox_help: str
    protocol_schema: str
    resolved_session_config: Mapping[str, Any]
    profile_name: str
    named_profile_probe_succeeded: bool
    external_read_denied: bool
    workspace_read_succeeded: bool
    slash_tmp_denied: bool
    observed_auth_mode: str
    session_overrides_observed: bool


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else MappingProxyType({})


def detect_permission_capabilities(
    observations: CodexPermissionCapabilityObservations,
) -> Mapping[str, bool]:
    """Derive capability booleans only from explicit installed observations.

    Every feature has independent positive evidence.  An absent marker, malformed config slice,
    or failed non-model probe leaves the corresponding result false.
    """

    config = _mapping(observations.resolved_session_config)
    profile = _mapping(_mapping(config.get("permissions")).get(observations.profile_name))
    filesystem = _mapping(profile.get("filesystem"))
    workspace_roots = _mapping(filesystem.get(":workspace_roots"))
    network = _mapping(profile.get("network"))
    shell_environment = _mapping(config.get("shell_environment_policy"))
    shell_set = _mapping(shell_environment.get("set"))

    exec_help = observations.exec_help
    sandbox_help = observations.sandbox_help
    schema = observations.protocol_schema
    profile_probe = observations.named_profile_probe_succeeded

    supports_permission_profiles = all(
        (
            profile_probe,
            observations.version_output.startswith("codex-cli "),
            "--permission-profile <NAME>" in sandbox_help,
            "permissionProfile" in schema,
            observations.profile_name in _mapping(config.get("permissions")),
        )
    )
    supports_default_permissions = all(
        (
            config.get("default_permissions") == observations.profile_name,
            "default_permissions" in schema,
        )
    )
    supports_permission_profile_extends = all(
        (
            profile.get("extends") == ":workspace",
            '"extends"' in schema,
        )
    )
    supports_root_deny = all(
        (
            filesystem.get(":root") == "deny",
            observations.external_read_denied,
        )
    )
    supports_minimal_read = all(
        (
            filesystem.get(":minimal") == "read",
            profile_probe,
        )
    )
    supports_workspace_root_rules = all(
        (
            workspace_roots.get(".") in {"read", "write"},
            observations.workspace_read_succeeded,
            ":workspace_roots" in schema,
        )
    )
    supports_tmpdir_deny = filesystem.get(":tmpdir") == "deny"
    supports_slash_tmp_deny = all(
        (
            filesystem.get(":slash_tmp") == "deny",
            observations.slash_tmp_denied,
        )
    )
    supports_filesystem_rules = all(
        (
            supports_root_deny,
            supports_minimal_read,
            supports_workspace_root_rules,
            supports_tmpdir_deny,
            supports_slash_tmp_deny,
        )
    )
    supports_network_disable = all(
        (
            network.get("enabled") is False,
            "network" in schema,
            "enabled" in schema,
        )
    )
    supports_permission_selection = all(
        (
            supports_permission_profiles,
            "-P, --permission-profile <NAME>" in sandbox_help,
            supports_default_permissions,
        )
    )
    supports_shell_environment_none = shell_environment.get("inherit") == "none"
    supports_shell_environment_set = all(
        (
            isinstance(shell_set.get("HOME"), str),
            isinstance(shell_set.get("TMPDIR"), str),
            isinstance(shell_set.get("PATH"), str),
        )
    )
    supports_execution_scoped_permission_config = all(
        (
            supports_permission_profiles,
            supports_default_permissions,
            "--config <key=value>" in exec_help,
            "--ignore-user-config" in exec_help,
            "auth still uses `CODEX_HOME`" in exec_help,
            observations.session_overrides_observed,
        )
    )
    supports_local_account = all(
        (
            observations.observed_auth_mode == "local_account",
            supports_execution_scoped_permission_config,
        )
    )
    return MappingProxyType(
        {
            "supports_permission_profiles": supports_permission_profiles,
            "supports_default_permissions": supports_default_permissions,
            "supports_permission_profile_extends": supports_permission_profile_extends,
            "supports_root_deny": supports_root_deny,
            "supports_minimal_read": supports_minimal_read,
            "supports_workspace_root_rules": supports_workspace_root_rules,
            "supports_tmpdir_deny": supports_tmpdir_deny,
            "supports_slash_tmp_deny": supports_slash_tmp_deny,
            "supports_filesystem_permission_rules": supports_filesystem_rules,
            "supports_network_disable": supports_network_disable,
            "supports_permission_selection": supports_permission_selection,
            "supports_shell_environment_none": supports_shell_environment_none,
            "supports_shell_environment_set": supports_shell_environment_set,
            "supports_execution_scoped_permission_config": (
                supports_execution_scoped_permission_config
            ),
            "supports_local_account_with_execution_scoped_permissions": (
                supports_local_account
            ),
        }
    )


def required_permission_capabilities_present(capabilities: Mapping[str, Any]) -> bool:
    """Return true only when every mandatory native-profile fact is exactly true."""

    return all(capabilities.get(name) is True for name in PERMISSION_CAPABILITY_FIELDS)


def validate_permission_mechanism(
    *,
    permission_profile: str | None,
    sandbox_policy: str | None,
    config_overrides: Sequence[str] = (),
) -> None:
    """Reject mixing native permission profiles with the legacy sandbox mechanism."""

    sandbox_overrides = tuple(
        value
        for value in config_overrides
        if value.startswith("sandbox_mode=")
        or value.startswith("sandbox_workspace_write.")
    )
    permission_overrides = tuple(
        value
        for value in config_overrides
        if value.startswith("default_permissions=")
        or value.startswith("permissions.")
        or value.startswith("permissions=")
    )
    if permission_profile is not None and (sandbox_policy is not None or sandbox_overrides):
        raise ValueError("Codex permission profiles cannot be combined with legacy sandbox policy")
    if sandbox_policy is not None and permission_overrides:
        raise ValueError("Codex legacy sandbox cannot be combined with permission profiles")
    if permission_profile is None and sandbox_policy is None:
        raise ValueError("Codex invocation requires exactly one permission mechanism")


__all__ = [
    "CodexInvocationScratch",
    "CodexPermissionError",
    "CodexPermissionCapabilityObservations",
    "CodexPermissionProfile",
    "MODEL_SHELL_LOCALE",
    "MODEL_SHELL_PATH",
    "MAX_AUTHORIZED_WRITE_FILES",
    "MAX_REPOSITORY_ENTRIES",
    "ORCHID_READ_ONLY_PROFILE",
    "ORCHID_WORKSPACE_PROFILE",
    "PERMISSION_CAPABILITY_FIELDS",
    "PERMISSION_GLOB_SCAN_MAX_DEPTH",
    "authorized_worktree_write_paths",
    "build_permission_profile",
    "detect_permission_capabilities",
    "permission_policy_sha256",
    "required_permission_capabilities_present",
    "validate_repository_boundary",
    "validate_permission_mechanism",
]
