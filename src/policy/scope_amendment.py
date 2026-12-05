"""Scope amendments: the standing policy's answer to "may this task's ``owned_files`` grow?" (docs/SCOPE_AMENDMENTS.md).

Pure and deterministic: the same inputs always give the same decision, and nothing here touches I/O. The supervisor asks;
this module decides *what the policy says* and never decides for the owner. Every path gets one of three answers:

* ``deny``    the path is prohibited by the contract, a frozen interface location, or on a ``never`` list (the built-in
              floor or the owner's additions), or a cap is exhausted. Always denied: no owner override.
* ``approve`` the path matches an ``auto_approve`` glob or named rule (``@docs``, ``@same_directory``,
              ``@tests_next_to_owned``).
* ``owner``   neither: the owner decides, through an ``approval_required`` event and the ``approve`` action.

A request is all-or-nothing: one denied path denies the amendment; every path approved approves it; otherwise the owner
sees the whole set (with what the policy would have said per path).
"""

from __future__ import annotations

import fnmatch
import glob
import posixpath
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from contracts.task import path_matches

# Always denied, whatever the owner configures (the owner can add to this list, never remove from it): CI and release
# pipelines, lockfiles, secrets, infrastructure, database migrations, git internals, agent instruction files (a prompt
# injection vector), and Orchid's own host-pinned files (docs/HOST_PINNED_PATHS.md). Comparison is case-insensitive
# (macOS and Windows checkouts are) and Unicode-normalised; case-insensitive means a *length-preserving*, per-character
# comparison under several simple mappings (see ``_FORMS``), never ``str.casefold`` on the whole string (that expands
# ``ß`` to ``ss`` and would let ``file?.md`` stop matching ``fileß.md``), and the deny side matches if any form matches. A pattern without ``/`` is matched against the file name at
# any depth; one with ``/`` is anchored at the repository root. The protected *directory categories* below are matched
# at any depth (``docs/infra/x.yaml`` and ``pkg/.claude/settings.json`` are as protected as ``infra/x.yaml``).
BUILTIN_NEVER_DIRS: tuple[str, ...] = (
    ".github", ".gitlab", ".circleci", ".buildkite", ".git", ".claude", ".codex", ".cursor",
    "terraform", "infra", "infrastructure", "deploy", "k8s", "helm", "charts", "ansible",
    "migrations", "alembic", "db/migrate",
)
BUILTIN_NEVER: tuple[str, ...] = (
    ".gitlab-ci.yml", "Jenkinsfile",
    "azure-pipelines.yml", ".travis.yml", "bitbucket-pipelines.yml",
    "*.lock", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "go.sum", "Pipfile.lock", "poetry.lock",
    "uv.lock", "Cargo.lock", "Gemfile.lock", "composer.lock",
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "id_rsa*", "id_ed25519*", ".npmrc", ".pypirc",
    "*secret*", "*credential*",
    "*.tf", "*.tfvars", "Dockerfile", "Dockerfile.*", "docker-compose*.yml", "docker-compose*.yaml",
    ".gitmodules", ".gitattributes", "CODEOWNERS",
    "AGENTS.md", "CLAUDE.md", ".cursorrules",
    "docs/HOST_PINNED_PATHS.md",
    "src/execution/process/runner.py", "src/execution/process/managed.py", "src/execution/process/managed_launcher.py",
    "src/providers/codex_launch.py", "src/providers/codex_status_wrapper.py",
    "tools/probe_codex_descriptor_candidate.py", "src/providers/opencode_review.py",
    "src/providers/opencode_review_runtime.py", "src/providers/opencode_review_transport.py",
    "tools/run_independent_review.py", "docs/phase2a3d_codex_containment_qualification.json",
    "docs/phase2d3_2_installed_helper_qualification.json", "docs/phase2d4_2_installed_helper_qualification.json",
)

NAMED_RULES = ("docs", "same_directory", "tests_next_to_owned")
DEFAULT_MAX_PATHS = 10
DEFAULT_MAX_AMENDMENTS = 3
MAX_CAP = 1000
MAX_RULES = 200
_TEST_NAME = re.compile(
    r"^(test_.*\.\w+|.*_test\.\w+|.*\.(test|spec)\.\w+|.*Tests?\.\w+|conftest\.py)$"
)
_TEST_DIRS = frozenset({"tests", "test", "__tests__", "spec"})
_DOC_NAME = re.compile(r"^(README|CHANGELOG|CHANGES|HISTORY|CONTRIBUTING)(\..+)?$", re.I)
# Control characters (Cc: NUL, newline, U+0085 ...) and the Unicode line / paragraph separators (Zl, Zp: U+2028, U+2029).
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Zl", "Zp"})
_TOP_LEVEL = {"auto_approve", "never", "max_paths_per_task", "max_amendments_per_task", "implicit_requests"}


@dataclass(frozen=True)
class ScopeAmendmentPolicy:
    auto_approve: tuple[str, ...] = ()
    never: tuple[str, ...] = ()
    max_paths_per_task: int = DEFAULT_MAX_PATHS
    max_amendments_per_task: int = DEFAULT_MAX_AMENDMENTS
    implicit_requests: bool = True  # a scope failure becomes an implicit amendment request

    def to_document(self) -> dict[str, Any]:
        return {
            "auto_approve": list(self.auto_approve),
            "never": list(self.never),
            "max_paths_per_task": self.max_paths_per_task,
            "max_amendments_per_task": self.max_amendments_per_task,
            "implicit_requests": self.implicit_requests,
        }


def parse_scope_amendment(value: Any, errors: list[str]) -> ScopeAmendmentPolicy | None:
    """Validate the optional ``scope_amendment`` section; problems are appended to ``errors``. ``None`` = feature off."""

    if value is None:
        return None
    if not isinstance(value, Mapping):
        errors.append("scope_amendment must be an object")
        return None
    for key in sorted(set(value) - _TOP_LEVEL):
        errors.append(f"scope_amendment: unknown field {key!r}")
    auto = _patterns("scope_amendment.auto_approve", value.get("auto_approve"), errors, named=True)
    never = _patterns("scope_amendment.never", value.get("never"), errors, named=False)
    caps: dict[str, int] = {}
    for name, default in (("max_paths_per_task", DEFAULT_MAX_PATHS), ("max_amendments_per_task", DEFAULT_MAX_AMENDMENTS)):
        raw = value.get(name, default)
        if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= MAX_CAP:
            errors.append(f"scope_amendment.{name} must be an integer in [0, {MAX_CAP}] (0 allows none)")
            raw = default
        caps[name] = raw
    implicit = value.get("implicit_requests", True)
    if not isinstance(implicit, bool):
        errors.append("scope_amendment.implicit_requests must be true or false")
        implicit = True
    return ScopeAmendmentPolicy(
        auto, never, caps["max_paths_per_task"], caps["max_amendments_per_task"], implicit
    )


def normalize_path(path: str) -> str:
    """A repository-relative path in one canonical spelling: NFC, no ``./`` prefix, no ``//``, no trailing ``/``."""

    path = unicodedata.normalize("NFC", path)
    while path.startswith("./"):
        path = path[2:]
    normalized = posixpath.normpath(path) if path else ""
    return "" if normalized == "." else normalized


def normalize_pattern(pattern: str) -> str:
    """A policy glob in the same spelling as ``normalize_path`` (a trailing ``/`` is kept: it means "everything below")."""

    pattern = unicodedata.normalize("NFC", pattern.strip())
    trailing = pattern.endswith("/")
    normalized = normalize_path(pattern)
    return normalized + "/" if trailing and normalized else normalized


def _simple(value: str, mapping: Callable[[str], str]) -> str:
    """``value`` mapped character by character, keeping any character whose mapping would change the length."""

    return "".join(mapped if len(mapped := mapping(char)) == 1 else char for char in value)


def _identity(value: str) -> str:
    return value


def _lower(value: str) -> str:
    return _simple(value, str.lower)


def _upper(value: str) -> str:
    return _simple(value, str.upper)


def _casefold(value: str) -> str:
    return _simple(value, str.casefold)


# The 1:1 case mappings a case-insensitive file system may apply (plus the spelling as given). A deny comparison
# succeeds when it succeeds under any of them (fail closed); none of them changes the length of a string, so ``?`` and
# ``[...]`` keep their meaning. The same mapping is always applied to both sides of one comparison.
_FORMS: tuple[Callable[[str], str], ...] = (_identity, _lower, _upper, _casefold)


def _patterns(name: str, value: Any, errors: list[str], *, named: bool) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        errors.append(f"{name} must be a list of non-empty strings")
        return ()
    if len(value) > MAX_RULES:
        errors.append(f"{name} is limited to {MAX_RULES} entries")
        return ()
    out: list[str] = []
    for item in value:
        # Checked on the raw text: stripping first would silently drop a trailing newline or U+0085 and accept the rest.
        if any(unicodedata.category(char) in _FORBIDDEN_CATEGORIES for char in item):
            errors.append(f"{name}: an empty or control-character pattern is not a repository path or glob")
            continue
        item = item.strip()
        if item.startswith("@"):
            if not named:
                errors.append(f"{name}: named rules ({item!r}) are only meaningful in auto_approve")
            elif item[1:] not in NAMED_RULES:
                errors.append(f"{name}: unknown rule {item!r} (known: {', '.join('@' + r for r in NAMED_RULES)})")
            out.append(item)
            continue
        if ".." in item.split("/"):  # checked before normalising, which would collapse ``a/../b`` into ``b``
            errors.append(f"{name}: {item!r} must be a safe repository-relative path or glob")
            continue
        item = normalize_pattern(item)
        if not item or any(ord(char) < 32 or ord(char) == 127 for char in item):
            errors.append(f"{name}: an empty or control-character pattern is not a repository path or glob")
        elif item.startswith("/") or ".." in item.split("/") or "\\" in item or item.startswith("!"):
            errors.append(f"{name}: {item!r} must be a safe repository-relative path or glob")
        elif item in {"*", "**", "*/*", "**/*"}:
            errors.append(f"{name}: {item!r} matches everything; list narrower patterns")
        else:
            out.append(item)
    return tuple(dict.fromkeys(out))


# --- decisions --------------------------------------------------------------------------------


@dataclass(frozen=True)
class PathDecision:
    status: str  # "approve" | "deny" | "owner"
    rule: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"status": self.status, "rule": self.rule}


@dataclass(frozen=True)
class AmendmentDecision:
    outcome: str  # "approved" | "denied" | "owner"
    rule: str | None
    reason: str
    paths: Mapping[str, PathDecision]

    def per_path(self) -> dict[str, dict[str, Any]]:
        return {path: decision.to_json() for path, decision in self.paths.items()}


def _match(path: str, pattern: str) -> bool:
    if pattern.endswith("/"):
        pattern += "*"
    if "/" not in pattern:
        return fnmatch.fnmatchcase(path, pattern) or fnmatch.fnmatchcase(posixpath.basename(path), pattern)
    return fnmatch.fnmatchcase(path, pattern)


def pattern_matches(path: str, pattern: str, *, fold: bool = False) -> bool:
    """A pattern with ``/`` is anchored at the repository root, one without matches the file name at any depth;
    a trailing ``/`` means everything below that directory. ``*`` crosses ``/`` (the contract's glob rule). Both sides
    are normalised first (``./``, ``//``, Unicode); ``fold`` also ignores case (the deny comparisons): it matches when
    the spelling as given or any length-preserving case mapping of both sides matches, so a deny never depends on one
    folding rule (``casefold`` alone would turn ``ß`` into ``ss`` and miss ``file?.md``)."""

    path, pattern = normalize_path(path), normalize_pattern(pattern)
    if not fold:
        return _match(path, pattern)
    return any(_match(form(path), form(pattern)) for form in _FORMS)


def contract_pattern_matches(path: str, pattern: str) -> bool:
    """The task contract's own glob rule (``contracts.task.path_matches``: the whole path, anchored at the root, ``*``
    crossing ``/``; a pattern without ``/`` is *not* matched against the file name) in every case spelling, for the
    contract's ``prohibited_files``. A root-only ``README.md`` therefore never covers ``docs/README.md``."""

    path = normalize_path(path)
    patterns = {unicodedata.normalize("NFC", pattern), normalize_pattern(pattern)}
    return any(fnmatch.fnmatchcase(form(path), form(candidate)) for form in _FORMS for candidate in patterns)


def _any(path: str, patterns: Sequence[str], *, fold: bool = False) -> str | None:
    return next((pattern for pattern in patterns if pattern_matches(path, pattern, fold=fold)), None)


def _protected_dir(path: str) -> str | None:
    """The built-in protected directory category ``path`` sits in, at any depth (case-insensitive), else ``None``."""

    directories = normalize_path(path).split("/")[:-1]  # directories only: a file named ``infra`` is not a directory
    for category in BUILTIN_NEVER_DIRS:
        for form in _FORMS:
            parts, wanted = [form(part) for part in directories], [form(part) for part in category.split("/")]
            if any(parts[start:start + len(wanted)] == wanted for start in range(len(parts) - len(wanted) + 1)):
                return category
    return None


def _owned_dirs(owned: Sequence[str]) -> list[str]:
    return [posixpath.dirname(pattern) for pattern in owned]


def _in_dirs(directory: str, dirs: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(directory, candidate) for candidate in dirs)


def _named_rule(rule: str, path: str, owned: Sequence[str]) -> bool:
    directory, name = posixpath.dirname(path), posixpath.basename(path)
    if rule == "docs":
        return directory.split("/")[0] in {"docs", "doc"} or (directory == "" and bool(_DOC_NAME.match(name)))
    dirs = _owned_dirs(owned)
    if rule == "same_directory":
        return _in_dirs(directory, dirs)
    if rule == "tests_next_to_owned":
        if not _TEST_NAME.match(name) and directory.split("/")[-1] not in _TEST_DIRS:
            return False
        parent = posixpath.dirname(directory)
        return (
            _in_dirs(directory, dirs)
            or (directory.split("/")[-1] in _TEST_DIRS and _in_dirs(parent, dirs))
            or directory.split("/")[0] in {"tests", "test"}
        )
    return False


def decide_path(
    policy: ScopeAmendmentPolicy, task: Mapping[str, Any], path: str
) -> PathDecision:
    """What the policy says about one concrete path of one task."""

    raw = path
    path = normalize_path(path)
    if not path or path.startswith(("/", "../")) or path == "..":
        return PathDecision("deny", "unsafe_path")
    prohibited = [str(pattern) for pattern in task.get("prohibited_files", ())]
    if (
        path_matches(raw, prohibited) or path_matches(path, prohibited)
        or any(contract_pattern_matches(path, pattern) for pattern in prohibited)
    ):
        return PathDecision("deny", "prohibited_by_contract")  # the verifier's own rule, and its case aliases
    for interface in task.get("frozen_interfaces", ()):
        for location in interface.get("locations", ()):
            if any(form(path) == form(normalize_path(str(location))) for form in _FORMS):
                return PathDecision("deny", "frozen_interface")
    configured = _any(path, policy.never, fold=True)
    if configured is not None:
        return PathDecision("deny", f"never:{configured}")
    category = _protected_dir(path)
    if category is not None:
        return PathDecision("deny", f"never:{category}/")
    builtin = _any(path, BUILTIN_NEVER, fold=True)
    if builtin is not None:
        return PathDecision("deny", f"never:{builtin}")
    owned = list(task.get("owned_files", ()))
    for rule in policy.auto_approve:
        if rule.startswith("@"):
            if _named_rule(rule[1:], path, owned):
                return PathDecision("approve", f"auto_approve:{rule}")
        elif pattern_matches(path, rule):
            return PathDecision("approve", f"auto_approve:{rule}")
    return PathDecision("owner")


def decide(
    policy: ScopeAmendmentPolicy,
    task: Mapping[str, Any],
    paths: Sequence[str],
    *,
    amendments_so_far: int,
    approved_paths_so_far: int,
) -> AmendmentDecision:
    """Decide a whole request. ``task`` carries the effective ``owned_files`` (earlier approvals included)."""

    per_path = {path: decide_path(policy, task, path) for path in paths}
    if amendments_so_far >= policy.max_amendments_per_task:
        return AmendmentDecision(
            "denied", "cap:max_amendments_per_task",
            f"{amendments_so_far} amendment(s) already recorded; the cap is {policy.max_amendments_per_task}", per_path,
        )
    if approved_paths_so_far + len(paths) > policy.max_paths_per_task:
        return AmendmentDecision(
            "denied", "cap:max_paths_per_task",
            f"{approved_paths_so_far} path(s) already added, {len(paths)} requested; the cap is {policy.max_paths_per_task}",
            per_path,
        )
    denied = [(path, d) for path, d in per_path.items() if d.status == "deny"]
    if denied:
        return AmendmentDecision(
            "denied", denied[0][1].rule, "; ".join(f"{path}: {d.rule}" for path, d in denied), per_path
        )
    if all(d.status == "approve" for d in per_path.values()):
        rules = sorted({str(d.rule) for d in per_path.values()})
        return AmendmentDecision("approved", ",".join(rules), "every path matched an auto_approve rule", per_path)
    waiting = [path for path, d in per_path.items() if d.status == "owner"]
    return AmendmentDecision(
        "owner", None, f"no auto_approve rule covers: {', '.join(waiting)}", per_path
    )


def widen_owned_files(owned_files: Sequence[str], approved_paths: Sequence[str]) -> list[str]:
    """``owned_files`` plus the approved concrete paths (glob-escaped, so a path with ``[`` or ``*`` stays literal)."""

    widened = list(owned_files)
    for path in approved_paths:
        escaped = glob.escape(path)
        if escaped not in widened:
            widened.append(escaped)
    return widened
