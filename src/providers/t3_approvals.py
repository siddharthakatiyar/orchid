"""Route a T3 pending approval through Orchid's standing per-project policy.

T3 asks the harness's *native* approval prompt; it does not run Orchid's gates. So every pending
request is answered here: ``accept`` only when the project's standing policy covers it, ``decline``
for everything else (no policy, outside policy, unreadable, unknown kind, timeout). The engine
never presents a per-call grant, because no human is in this loop.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from policy.gate import STANDING_POLICY, authorize
from policy.model import ActionRequest

_SHELL_SYNTAX = set(";&|`$<>\n")
_FILE_KINDS = frozenset({"file-read", "file-change"})
_PROTECTED_PARTS = frozenset({".git", ".orchid"})


@dataclass(frozen=True)
class ApprovalQuery:
    request_id: str
    kind: str
    command: tuple[str, ...] | None = None
    paths: tuple[str, ...] = ()
    # When ``command`` is a plain shell wrapper (``/bin/bash -lc 'git status'``), the inner command's argv; judged only if
    # ``command`` itself is not allowed. See ``wrapped_inner``.
    inner: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ApprovalVerdict:
    accept: bool
    reason: str  # a short stable code; never request text

    @property
    def decision(self) -> str:
        return "accept" if self.accept else "decline"


class ApprovalAuthorizer(Protocol):
    def decide(self, query: ApprovalQuery) -> ApprovalVerdict: ...


class DeclineAllAuthorizer:
    """The default when no policy gate is wired: nothing is pre-authorized."""

    def decide(self, query: ApprovalQuery) -> ApprovalVerdict:
        return ApprovalVerdict(False, "no_authorizer")


def _first(source: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if source.get(name) not in (None, "", []):
            return source[name]
    return None


def _argv(raw: Any) -> tuple[str, ...] | None:
    """A plain argv, ``()`` for anything unreadable or using shell syntax, ``None`` when absent."""

    if raw is None:
        return None
    if isinstance(raw, str):
        if any(ch in raw for ch in _SHELL_SYNTAX):
            return ()
        try:
            return tuple(shlex.split(raw))
        except ValueError:
            return ()
    if isinstance(raw, Sequence) and all(isinstance(x, str) for x in raw):
        joined = " ".join(raw)
        return () if any(ch in joined for ch in _SHELL_SYNTAX) else tuple(raw)
    return ()


_WRAPPER_SHELLS = frozenset({"bash", "sh", "dash"})  # not zsh: it expands =word, and loads aliases in -lc
_WRAPPER_DIRS = ("", "/bin/", "/usr/bin/")
_WRAPPER_FLAGS = frozenset({"-c", "-lc"})
# Words a shell passes through unchanged: no globs (* ? [), braces, tilde, comments, quotes, backslashes, history (!),
# variables, job specs (%), whitespace other than single spaces. For such a string, shlex.split and the shell yield the
# same argv, given the first-word rules in ``wrapped_inner``.
# Shell reserved words and builtins (bash 5 and dash): as the first word inside a wrapper they run with shell
# semantics (``time -p exec ...`` runs the exec builtin), unlike the same words as a plain argv. Never unwrapped.
_SHELL_WORDS = frozenset("""
    ! . : [ [[ ]] { } alias bg bind break builtin caller case cd chdir command compgen complete compopt continue coproc declare
    dirs disown do done echo elif else enable esac eval exec exit export false fc fg fi for function getopts hash help
    history if in jobs kill let local logout mapfile popd printf pushd pwd read readarray readonly return select set shift
    shopt source suspend test then time times trap true type typeset ulimit umask unalias unset until wait while
""".split())
_LITERAL_COMMAND = re.compile(r"[A-Za-z0-9_./:@+,=-]+(?: [A-Za-z0-9_./:@+,=-]+)*")


def wrapped_inner(argv: tuple[str, ...] | None) -> tuple[str, ...] | None:
    """The argv of a plain ``<shell> -c|-lc '<command>'`` wrapper's command, or None.

    Codex runs every command as ``/bin/bash -lc '<command>'``, so a policy prefix like ``git status`` never matches the
    wrapper itself. Unwrapped only when: exactly three words; a known shell (bash, sh, dash), bare or in /bin or /usr/bin; flag ``-c`` or
    ``-lc``; and the command is literal words (``_LITERAL_COMMAND``), so the shell runs exactly the argv judged. ``-lc``
    makes a login shell, which first reads the system and the worker user's profile files; those are the host's own
    configuration (outside any worktree, so never writable through a file-change approval) and are accepted as such."""

    if not argv or len(argv) != 3 or argv[1] not in _WRAPPER_FLAGS:
        return None
    if not any(argv[0].startswith(d) and argv[0][len(d):] in _WRAPPER_SHELLS for d in _WRAPPER_DIRS):
        return None
    if not _LITERAL_COMMAND.fullmatch(argv[2]):
        return None
    inner = tuple(argv[2].split(" "))
    first = inner[0]
    if "=" in first or first[0] in "-+":
        return None  # a leading NAME=value is an environment assignment, a leading -/+ a shell option: not the argv judged
    if any(word.startswith("=") for word in inner):
        return None
    if first in _SHELL_WORDS:
        return None  # a reserved word or builtin runs with shell semantics, not as the argv judged
    if any(first == d + shell for d in _WRAPPER_DIRS for shell in _WRAPPER_SHELLS | {"zsh"}):
        return None  # one level only: a shell inside the wrapper is not unwrapped again
    return inner


def build_query(
    request: Mapping[str, Any], node: Mapping[str, Any] | None = None, prompt: tuple[str, str] | None = None
) -> ApprovalQuery:
    """Extract what a policy can judge from a runtime request.

    At 0.1.13 the request itself carries only its ``kind``; the command (for ``command``) or the path (for
    ``file-change`` / ``file-read``) is the ``prompt`` of the matching ``approval_request`` turn item, passed here as
    ``(requestKind, prompt)``. The request/node fields are still read as a fallback. Anything that cannot be read with
    certainty is left empty, which the gate declines.
    """

    request_id = str(request.get("id", ""))
    kind = str(request.get("kind", ""))
    sources = [request] + ([node] if isinstance(node, Mapping) else [])
    command: tuple[str, ...] | None = None
    paths: list[str] = []
    for source in sources:
        for container in (source, source.get("input") if isinstance(source.get("input"), Mapping) else {},
                          source.get("detail") if isinstance(source.get("detail"), Mapping) else {}):
            if command is None:
                command = _argv(_first(container, "command", "cmd"))
            raw_path = _first(container, "path", "filePath", "file")
            if isinstance(raw_path, str):
                paths.append(raw_path)
            raw_paths = container.get("paths")
            if isinstance(raw_paths, list):
                paths.extend(p for p in raw_paths if isinstance(p, str))
    if prompt is not None and prompt[1]:
        if kind == "command" and command is None:
            command = _argv(prompt[1])
        elif kind in _FILE_KINDS:
            paths.append(prompt[1])
    return ApprovalQuery(request_id, kind, command, tuple(dict.fromkeys(paths)), wrapped_inner(command))


class PolicyApprovalGate:
    """Authorizer backed by ``policy.gate.authorize`` for one project and one attempt worktree."""

    def __init__(
        self,
        store: Any,
        project_id: str,
        *,
        engine_alias: str,
        provider_alias: str,
        worktree: Path,
        prohibited_files: Sequence[str] = (),
    ) -> None:
        self._store = store
        self._project_id = project_id
        self._engine = engine_alias
        self._provider = provider_alias
        self._worktree = Path(worktree).resolve()
        self._prohibited = tuple(prohibited_files)

    def decide(self, query: ApprovalQuery) -> ApprovalVerdict:
        if query.kind == "command":
            if not query.command:
                return ApprovalVerdict(False, "command_unreadable")
            request = ActionRequest(
                kind="command", engine=self._engine, provider=self._provider, command=query.command,
                worktree=str(self._worktree),
            )
        elif query.kind in _FILE_KINDS:
            reason = self._path_problem(query.paths)
            if reason is not None:
                return ApprovalVerdict(False, reason)
            request = ActionRequest(kind="file_access", engine=self._engine, provider=self._provider)
        else:
            return ApprovalVerdict(False, "kind_not_covered")
        result = authorize(self._store, self._project_id, request, per_call_grant=False)
        if result.source != STANDING_POLICY and query.kind == "command" and query.inner:
            # The wrapper as such is not allowed: judge the command it runs (identical argv, see ``wrapped_inner``).
            inner = ActionRequest(kind="command", engine=self._engine, provider=self._provider, command=query.inner,
                                  worktree=str(self._worktree))
            result = authorize(self._store, self._project_id, inner, per_call_grant=False)
        if result.source == STANDING_POLICY:
            return ApprovalVerdict(True, "standing_policy")
        reasons = result.decision.reasons if result.decision else ()
        return ApprovalVerdict(False, reasons[0] if reasons else result.source)

    def _path_problem(self, paths: Sequence[str]) -> str | None:
        if not paths:
            return "path_unknown"
        for text in paths:
            candidate = Path(text)
            resolved = (candidate if candidate.is_absolute() else self._worktree / candidate).resolve()
            if resolved != self._worktree and self._worktree not in resolved.parents:
                return "path_outside_worktree"
            relative = resolved.relative_to(self._worktree)
            if _PROTECTED_PARTS & set(relative.parts):
                return "path_protected"
            if any(fnmatch.fnmatch(relative.as_posix(), pattern) for pattern in self._prohibited):
                return "path_prohibited"
        return None


# Read-only git subcommands a read-only role (the planner) may run, and the options that would make them write a file,
# run a program or look outside the checkout.
_READ_ONLY_GIT = frozenset({
    "status", "log", "show", "diff", "ls-files", "ls-tree", "grep", "rev-parse", "blame", "cat-file", "rev-list",
    "describe", "shortlog", "merge-base", "name-rev", "for-each-ref", "show-ref", "count-objects",
})
# After the subcommand: options that write a file, run another program (a pager, a diff or textconv driver), or read
# a file named on the command line or stdin instead of the repository (``diff --no-index``, ``blame --contents``,
# ``grep -f``, ``ls-files --exclude-from`` ...).
_GIT_REFUSED_OPTIONS = (
    "--output", "--open-files-in-pager", "--ext-diff", "--textconv", "--exec", "--no-index", "--contents",
    "--file", "--exclude-from", "--pathspec-from-file", "--ignore-revs-file", "--stdin", "--exclude-per-directory",
    "--untracked-cache", "--git-dir", "--work-tree",
)
# Short options of that kind, per subcommand (they may be bundled: ``grep -nf FILE``).
_GIT_REFUSED_SHORT = {"grep": set("fO"), "ls-files": set("X"), "blame": set("S")}


def _read_only_git(argv: tuple[str, ...] | None, worktree: Path | None = None) -> bool:
    if not argv or Path(argv[0]).name != "git" or len(argv) < 2:
        return False
    command = argv[1]
    if command not in _READ_ONLY_GIT:
        return False  # global options before the subcommand (-C, -c, --git-dir, -p ...) are refused with it
    short = _GIT_REFUSED_SHORT.get(command, set())
    for word in argv[2:]:
        if word.startswith("-O") or any(word == option or word.startswith(option + "=") for option in _GIT_REFUSED_OPTIONS):
            return False
        if word.startswith("-") and not word.startswith("--") and short & set(word[1:]):
            return False
        # A path argument outside the checkout (absolute, home-relative or climbing out): refused whatever the option.
        value = word.split("=", 1)[1] if word.startswith("--") and "=" in word else word
        if value.startswith("~"):
            return False
        if worktree is not None and (value.startswith("/") or ".." in Path(value).parts):
            resolved = (Path(value) if value.startswith("/") else worktree / value).resolve()
            if resolved != worktree and worktree not in resolved.parents:
                return False
    return True


class ReadOnlyApprovalGate:
    """Authorizer for a read-only role (the ``plan`` role, docs/PLANNER.md), independent of any standing policy: file
    reads inside the checkout and read-only ``git`` commands are accepted; every file change and every other command
    is declined. ``.git`` and ``.orchid`` are not readable through it either."""

    def __init__(self, worktree: Path) -> None:
        self._worktree = Path(worktree).resolve()

    def decide(self, query: ApprovalQuery) -> ApprovalVerdict:
        if query.kind == "file-read":
            if not query.paths:
                return ApprovalVerdict(False, "path_unknown")
            for text in query.paths:
                candidate = Path(text)
                resolved = (candidate if candidate.is_absolute() else self._worktree / candidate).resolve()
                if resolved != self._worktree and self._worktree not in resolved.parents:
                    return ApprovalVerdict(False, "path_outside_worktree")
                if _PROTECTED_PARTS & set(resolved.relative_to(self._worktree).parts):
                    return ApprovalVerdict(False, "path_protected")
            return ApprovalVerdict(True, "read_only_role")
        if query.kind == "command":
            if _read_only_git(query.command, self._worktree) or _read_only_git(query.inner, self._worktree):
                return ApprovalVerdict(True, "read_only_git")
            return ApprovalVerdict(False, "read_only_role")
        return ApprovalVerdict(False, "read_only_role")  # file-change and anything else


def read_only_authorizer_factory():
    """A per-request factory of ``ReadOnlyApprovalGate`` for the request's own checkout."""

    def build(request: Any) -> ReadOnlyApprovalGate:
        return ReadOnlyApprovalGate(request.worker.worktree_path)

    return build


def policy_authorizer_factory(store: Any, project_id: str, *, engine_alias: str, provider_alias: str):
    """A per-request factory: each attempt is gated against its own worktree and ticket scope."""

    def build(request: Any) -> PolicyApprovalGate:
        prohibited = request.worker.task.get("prohibited_files", ())
        return PolicyApprovalGate(
            store,
            project_id,
            engine_alias=engine_alias,
            provider_alias=provider_alias,
            worktree=request.worker.worktree_path,
            prohibited_files=tuple(prohibited) if isinstance(prohibited, (list, tuple)) else (),
        )

    return build


__all__ = [
    "policy_authorizer_factory",
    "read_only_authorizer_factory",
    "ReadOnlyApprovalGate",
    "ApprovalAuthorizer",
    "ApprovalQuery",
    "ApprovalVerdict",
    "DeclineAllAuthorizer",
    "PolicyApprovalGate",
    "build_query",
]
