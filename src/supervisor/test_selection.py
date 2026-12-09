"""ContextOS-driven affected-test selection for SELF_TEST verification.

Fail-closed by design:
* Default off: callers only invoke this when the project's standing policy sets ``test_selection.mode == "affected"``.
* ``INTEGRATION`` always runs the full required test suite (never weakens the final gate).
* Falls back to the full required test command whenever ContextOS is disabled/unavailable, the impact report is
  partial/unknown/truncated/warned, any changed file touches config/build/test-infrastructure files, an always-run
  selector is missing, or the affected-test mapping is empty.
"""

from __future__ import annotations

import ast
import configparser
import fnmatch
import os
import re
import shlex
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from contracts import path_matches
from policy.arguments import path_outside
from policy.model import ActionRequest, ProjectPolicy, evaluate
from policy.test_selection import TestSelectionSettings

from .contextos_provider import ContextOSProvider, _valid_path

# Built-in config, build, dependency, CI, and test-infrastructure patterns that always trigger a full test run.
DEFAULT_FULL_RUN_PATTERNS: tuple[str, ...] = (
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "MANIFEST.in",
    "pytest.ini",
    "pytest.toml",
    ".pytest.toml",
    "tox.ini",
    ".coveragerc",
    "conftest.py",
    "**/conftest.py",
    "requirements.txt",
    "requirements-*.txt",
    "requirements_*.txt",
    "constraints.txt",
    "constraints-*.txt",
    "uv.lock",
    "poetry.lock",
    "pdm.lock",
    "Pipfile",
    "Pipfile.lock",
    "environment.yml",
    "environment.yaml",
    "package.json",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "bun.lock",
    "bun.lockb",
    "tsconfig.json",
    "tsconfig.*.json",
    "jsconfig.json",
    "jest.config.*",
    "vitest.config.*",
    "babel.config.*",
    ".babelrc",
    ".babelrc.*",
    "webpack.config.*",
    "vite.config.*",
    "Cargo.toml",
    "Cargo.lock",
    "go.mod",
    "go.sum",
    "Gemfile",
    "Gemfile.lock",
    "composer.json",
    "composer.lock",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle",
    "settings.gradle.kts",
    "Makefile",
    "GNUmakefile",
    "CMakeLists.txt",
    "Justfile",
    "Dockerfile",
    "Dockerfile.*",
    "docker-compose.yml",
    "docker-compose.yaml",
    "docker-compose.*.yml",
    "docker-compose.*.yaml",
    ".github/**",
    ".gitlab-ci.yml",
    ".circleci/**",
    ".gitmodules",
)

_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
_MAX_PYTEST_CONFIG_BYTES = 1024 * 1024
_PYTEST_SHORT_FLAGS = frozenset("vqxslhV")
_PYTEST_SHORT_VALUED = frozenset("kmrWpon")
_PYTEST_LONG_FLAGS = frozenset(
    {
        "verbose",
        "quiet",
        "exitfirst",
        "showlocals",
        "no-header",
        "no-summary",
        "no-fold-skipped",
        "strict-markers",
        "strict-config",
        "strict",
        "continue-on-collection-errors",
        "collect-only",
        "co",
        "disable-warnings",
        "disable-pytest-warnings",
        "full-trace",
        "failed-first",
        "ff",
        "last-failed",
        "lf",
        "new-first",
        "nf",
        "stepwise",
        "sw",
        "stepwise-skip",
        "sw-skip",
        "cache-clear",
        "runxfail",
        "pdb",
        "trace",
        "setup-only",
        "setup-plan",
        "setup-show",
        "fixtures",
        "markers",
        "version",
        "help",
        "keep-duplicates",
        "noconftest",
    }
)
_PYTEST_LONG_VALUED = frozenset(
    {
        "basetemp",
        "junitxml",
        "junit-xml",
        "log-file",
        "log-level",
        "log-format",
        "log-date-format",
        "log-cli-level",
        "log-cli-format",
        "log-cli-date-format",
        "resultlog",
        "report-log",
        "override-ini",
        "rootdir",
        "confcutdir",
        "pythonwarnings",
        "tb",
        "maxfail",
        "ignore",
        "ignore-glob",
        "deselect",
        "import-mode",
        "durations",
        "durations-min",
        "color",
        "code-highlight",
        "show-capture",
        "capture",
        "assert",
        "verbosity",
        "lfnf",
        "last-failed-no-failures",
        "numprocesses",
        "dist",
    }
)
# Options that widen pytest collection beyond standard test modules (e.g. doctests in source modules,
# doc/notebook files, or package/linter collectors). Narrowing to test-file selectors would silently drop them.
_PYTEST_COLLECTION_WIDENING_PREFIXES: tuple[str, ...] = (
    "doctest",
    "xdoctest",
    "nbval",
)
_PYTEST_COLLECTION_WIDENING_OPTIONS = frozenset(
    {
        "pyargs",
        "collect-in-virtualenv",
        "nbmake",
        "mypy",
        "flake8",
        "ruff",
        "black",
        "isort",
        "pylint",
        "pycodestyle",
        "pydocstyle",
        "flakes",
        "sybil",
        "markdown-docs",
    }
)
_COLLECTION_INI_KEYS = frozenset(
    {
        "addopts",
        "python_files",
        "python_classes",
        "python_functions",
        "collect_imported_tests",
        "testpaths",
        "norecursedirs",
    }
)


_PYTEST_COLLECTION_ABBREV_TARGETS: tuple[str, ...] = (
    "doctest",
    "xdoctest",
    "nbval",
    "pyargs",
    "collect-in-virtualenv",
    "override-ini",
    "config-file",
    "inifile",
)


def _is_collection_widening_option(name: str, *, allow_prefix: bool = False) -> bool:
    lowered = name.lower()
    if lowered in _PYTEST_COLLECTION_WIDENING_OPTIONS or lowered.startswith(_PYTEST_COLLECTION_WIDENING_PREFIXES):
        return True
    if allow_prefix and len(lowered) >= 2 and lowered not in _PYTEST_LONG_FLAGS and lowered not in _PYTEST_LONG_VALUED:
        return any(target.startswith(lowered) for target in _PYTEST_COLLECTION_ABBREV_TARGETS)
    return False


def _override_ini_widens_collection(expr: str) -> bool:
    key, eq, _ = expr.partition("=")
    if not eq:
        return True
    norm = key.strip().lower()
    return norm in _COLLECTION_INI_KEYS or norm.startswith("doctest")


def _parse_bool_ini(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in {"true", "1", "yes", "on"}
    return False


def _parse_addopts(raw: Any) -> tuple[list[str], bool]:
    """Return ``(tokens, parse_failed)`` for a pytest ``addopts`` value."""

    if raw is None:
        return [], False
    if isinstance(raw, str):
        try:
            return shlex.split(raw), False
        except ValueError:
            return [], True
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        tokens: list[str] = []
        for item in raw:
            try:
                tokens.extend(shlex.split(item))
            except ValueError:
                return [], True
        return tokens, False
    return [], True


def _addopts_widens_collection(raw: Any) -> str | None:
    """Return a short reason if pytest ``addopts`` enables doctests or collection-widening options."""

    tokens, failed = _parse_addopts(raw)
    if failed:
        return "pytest addopts could not be parsed safely"
    i, n = 0, len(tokens)
    while i < n:
        token = tokens[i]
        if token.startswith("--"):
            name, eq, value = token[2:].partition("=")
            if not name or _is_collection_widening_option(name):
                return f"pytest addopts enables collection-widening option --{name}"
            if name in {"config-file", "inifile"}:
                return f"pytest addopts sets --{name}"
            if name == "override-ini":
                expr = value if eq else (tokens[i + 1] if i + 1 < n else "")
                if _override_ini_widens_collection(expr):
                    return "pytest addopts overrides collection ini settings"
                if not eq and i + 1 < n:
                    i += 1
        elif token.startswith("-") and token != "-":
            k = 1
            while k < len(token):
                letter = token[k]
                if letter == "c":
                    return "pytest addopts sets -c"
                if letter == "o":
                    expr = token[k + 1 :] if k + 1 < len(token) else (tokens[i + 1] if i + 1 < n else "")
                    if _override_ini_widens_collection(expr):
                        return "pytest addopts overrides collection ini settings"
                    if k + 1 >= len(token) and i + 1 < n:
                        i += 1
                    break
                if letter in _PYTEST_SHORT_VALUED:
                    if k + 1 >= len(token) and i + 1 < n:
                        i += 1
                    break
                k += 1
        i += 1
    return None


@dataclass(frozen=True)
class PerTestSelection:
    test_id: str
    mode: str  # "affected" | "full"
    reason: str
    selectors: tuple[str, ...]
    command: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "reason": self.reason,
            "selectors": list(self.selectors),
            "command": list(self.command),
        }


@dataclass(frozen=True)
class TestSelectionPlan:
    stage: str
    candidate_sha: str
    requested_mode: str
    mode: str  # "affected" | "full"
    reason: str
    detail: str
    changed_files: tuple[str, ...]
    config_trigger_files: tuple[str, ...]
    affected_tests: tuple[str, ...]
    always_run: tuple[str, ...]
    tests: Mapping[str, PerTestSelection]
    impact: Mapping[str, Any] | None = None

    def command_for(self, test_id: str, fallback: Sequence[str]) -> list[str]:
        entry = self.tests.get(test_id)
        return list(entry.command) if entry is not None else list(fallback)

    def summary_reason(self) -> str:
        if self.mode == "affected":
            return f"test_selection: mode=affected ({self.reason}, {len(self.affected_tests)} affected)"
        if self.stage == "integration":
            return f"test_selection: mode=full ({self.reason})"
        return f"test_selection: mode=full (fallback: {self.reason})"

    def to_dict(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "stage": self.stage,
            "candidate_sha": self.candidate_sha,
            "requested_mode": self.requested_mode,
            "mode": self.mode,
            "reason": self.reason,
            "detail": self.detail,
            "changed_files": list(self.changed_files),
            "config_trigger_files": list(self.config_trigger_files),
            "affected_tests": list(self.affected_tests),
            "always_run": list(self.always_run),
            "tests": {test_id: item.to_dict() for test_id, item in self.tests.items()},
        }
        if self.impact is not None:
            document["impact"] = dict(self.impact)
        return document

    @classmethod
    def from_dict(cls, document: Mapping[str, Any]) -> TestSelectionPlan:
        if not isinstance(document, Mapping):
            raise ValueError("test_selection payload must be a mapping")
        raw_tests = document["tests"]
        if not isinstance(raw_tests, Mapping):
            raise ValueError("test_selection.tests must be a mapping")
        tests: dict[str, PerTestSelection] = {}
        for test_id, item in raw_tests.items():
            if not isinstance(item, Mapping):
                raise ValueError(f"test_selection.tests[{test_id!r}] must be a mapping")
            raw_command = item["command"]
            if not isinstance(raw_command, Sequence) or isinstance(raw_command, (str, bytes)) or not raw_command:
                raise ValueError(f"test_selection.tests[{test_id!r}].command must be a non-empty list")
            raw_selectors = item.get("selectors", ())
            if not isinstance(raw_selectors, Sequence) or isinstance(raw_selectors, (str, bytes)):
                raise ValueError(f"test_selection.tests[{test_id!r}].selectors must be a list")
            tests[str(test_id)] = PerTestSelection(
                test_id=str(test_id),
                mode=str(item["mode"]),
                reason=str(item["reason"]),
                selectors=tuple(str(s) for s in raw_selectors),
                command=tuple(str(c) for c in raw_command),
            )
        return cls(
            stage=str(document["stage"]),
            candidate_sha=str(document["candidate_sha"]),
            requested_mode=str(document["requested_mode"]),
            mode=str(document["mode"]),
            reason=str(document["reason"]),
            detail=str(document.get("detail", "")),
            changed_files=tuple(str(p) for p in document.get("changed_files", ())),
            config_trigger_files=tuple(str(p) for p in document.get("config_trigger_files", ())),
            affected_tests=tuple(str(p) for p in document.get("affected_tests", ())),
            always_run=tuple(str(p) for p in document.get("always_run", ())),
            tests=tests,
            impact=dict(document["impact"]) if isinstance(document.get("impact"), Mapping) else None,
        )


def is_config_or_build_file(path: str, extra_patterns: Sequence[str] = ()) -> bool:
    """True when ``path`` touches build, dependency, CI, or shared test-infrastructure configuration."""

    patterns = [*DEFAULT_FULL_RUN_PATTERNS, *extra_patterns]
    if path_matches(path, patterns):
        return True
    basename = path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(basename, pat) for pat in patterns if "/" not in pat)


def _parse_python_files_value(raw: Any) -> tuple[str, ...] | None:
    if isinstance(raw, str):
        items = tuple(tok for tok in raw.split() if tok)
        return items or None
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        items = tuple(tok for item in raw for tok in item.split() if tok)
        return items or None
    return None


def _read_small_worktree_text(worktree: Path, rel_path: str) -> str | None:
    resolved = _safe_worktree_file(worktree, rel_path)
    if resolved is None:
        return None
    try:
        if resolved.stat().st_size > _MAX_PYTEST_CONFIG_BYTES:
            return None
        return resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


@dataclass(frozen=True)
class PytestConfig:
    python_files: tuple[str, ...] | None = None
    collection_widening: bool = False
    widening_detail: str = ""


def _pytest_config_from_mapping(section: Mapping[str, Any]) -> PytestConfig:
    python_files = _parse_python_files_value(section.get("python_files"))
    if _parse_bool_ini(section.get("collect_imported_tests")):
        return PytestConfig(
            python_files=python_files,
            collection_widening=True,
            widening_detail="pytest config enables collect_imported_tests",
        )
    widening = _addopts_widens_collection(section.get("addopts"))
    if widening is not None:
        return PytestConfig(python_files=python_files, collection_widening=True, widening_detail=widening)
    return PytestConfig(python_files=python_files)


def read_pytest_config(worktree: Path) -> PytestConfig:
    """Cheaply read ``python_files`` and collection-widening settings from the worktree's pytest config."""

    # Precedence follows pytest: pytest.toml, .pytest.toml, pytest.ini, pyproject.toml, tox.ini, setup.cfg.
    for toml_name in ("pytest.toml", ".pytest.toml"):
        text = _read_small_worktree_text(worktree, toml_name)
        if text is None:
            continue
        try:
            data = tomllib.loads(text)
        except (tomllib.TOMLDecodeError, ValueError):
            return PytestConfig()
        section = data.get("pytest")
        if isinstance(section, Mapping):
            return _pytest_config_from_mapping(section)
        return PytestConfig()

    ini_text = _read_small_worktree_text(worktree, "pytest.ini")
    if ini_text is not None:
        parser = configparser.RawConfigParser()
        try:
            parser.read_string(ini_text)
        except configparser.Error:
            return PytestConfig()
        if parser.has_section("pytest"):
            return _pytest_config_from_mapping(parser["pytest"])
        return PytestConfig()

    pyproject_text = _read_small_worktree_text(worktree, "pyproject.toml")
    if pyproject_text is not None:
        try:
            data = tomllib.loads(pyproject_text)
        except (tomllib.TOMLDecodeError, ValueError):
            return PytestConfig()
        tool = data.get("tool")
        pytest_tbl = tool.get("pytest") if isinstance(tool, Mapping) else None
        if isinstance(pytest_tbl, Mapping):
            ini_opts = pytest_tbl.get("ini_options")
            if isinstance(ini_opts, Mapping):
                return _pytest_config_from_mapping(ini_opts)
            if any(k in pytest_tbl for k in ("python_files", "addopts", "collect_imported_tests")):
                return _pytest_config_from_mapping(pytest_tbl)
            return PytestConfig()

    for ini_name, section_name in (("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        text = _read_small_worktree_text(worktree, ini_name)
        if text is None:
            continue
        parser = configparser.RawConfigParser()
        try:
            parser.read_string(text)
        except configparser.Error:
            continue
        if parser.has_section(section_name):
            return _pytest_config_from_mapping(parser[section_name])

    return PytestConfig()


def read_pytest_python_files(worktree: Path) -> tuple[str, ...] | None:
    """Cheaply read ``python_files`` from the worktree's pytest config (no code execution), or ``None`` if unset."""

    return read_pytest_config(worktree).python_files


def is_test_file(
    path: str,
    *,
    patterns: Sequence[str] | None = None,
) -> bool:
    """True for Python/pytest test modules (excluding conftest.py).

    When ``patterns`` (from pytest's ``python_files``) is given, matches against those patterns.
    Otherwise matches pytest's default ``test_*.py`` / ``*_test.py`` conventions. Helper modules under
    ``tests/`` (such as ``tests/helpers.py`` or ``tests/factories/x.py``) are NOT test files and remain
    subject to ContextOS per-file impact coverage checks.
    """

    if not _valid_path(path) or not path.endswith(".py"):
        return False
    basename = path.rsplit("/", 1)[-1]
    if basename == "conftest.py":
        return False
    if patterns is not None:
        for pat in patterns:
            if "/" in pat:
                if fnmatch.fnmatchcase(path, pat) or path_matches(path, [pat]):
                    return True
            elif fnmatch.fnmatchcase(basename, pat):
                return True
        return False
    return basename.startswith("test_") or basename.endswith("_test.py")


def _safe_worktree_file(worktree: Path, rel_path: str) -> Path | None:
    if not _valid_path(rel_path) or path_outside(rel_path, worktree):
        return None
    resolved_root = worktree.resolve()
    candidate = (resolved_root / rel_path)
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved == resolved_root or resolved_root not in resolved.parents:
        return None
    if not resolved.is_file():
        return None
    return resolved


def _verify_ast_node(file_path: Path, symbol: str) -> str | None:
    """Return a validated pytest ``::`` suffix for ``symbol`` inside ``file_path``, or ``None`` to run the file."""

    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None
    parts = symbol.split("::") if "::" in symbol else symbol.split(".")
    if len(parts) == 1:
        name = parts[0]
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name and name.startswith("test_"):
                return name
            if isinstance(node, ast.ClassDef) and node.name == name and name.startswith("Test"):
                return name
        return None
    if len(parts) == 2:
        cls_name, method_name = parts
        if not cls_name.startswith("Test") or not method_name.startswith("test_"):
            return None
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == cls_name:
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name == method_name:
                        return f"{cls_name}::{method_name}"
        return None
    return None


def resolve_pytest_selector(worktree: Path, rel_path: str, symbol: str | None = None) -> str | None:
    """Map a worktree-relative test path (and optional symbol) to a verified pytest selector."""

    resolved = _safe_worktree_file(worktree, rel_path)
    if resolved is None:
        return None
    if symbol:
        suffix = _verify_ast_node(resolved, symbol)
        if suffix:
            return f"{rel_path}::{suffix}"
    return rel_path


def _dedupe_selectors(selectors: Sequence[str]) -> tuple[str, ...]:
    """Deduplicate selectors deterministically; if a whole file is selected, drop redundant sub-node selectors."""

    whole_files = {sel for sel in selectors if "::" not in sel}
    kept: list[str] = []
    for sel in sorted(dict.fromkeys(selectors)):
        if "::" in sel and sel.split("::", 1)[0] in whole_files:
            continue
        kept.append(sel)
    return tuple(kept)


def _pytest_start(argv: Sequence[str]) -> int | None:
    def at(i: int) -> int | None:
        if i < len(argv) and os.path.basename(argv[i]) in ("pytest", "py.test"):
            return i + 1
        if (
            i + 2 < len(argv)
            and _PYTHON.fullmatch(os.path.basename(argv[i]))
            and tuple(argv[i + 1 : i + 3]) == ("-m", "pytest")
        ):
            return i + 3
        return None

    found = at(0)
    if found is None and len(argv) > 1 and os.path.basename(argv[0]) == "uv" and argv[1] == "run":
        found = next((s for s in (at(i) for i in range(2, len(argv))) if s is not None), None)
    return found


def split_pytest_command(argv: Sequence[str]) -> tuple[list[str], list[str]] | None:
    """Split a recognised pytest argv into ``(prefix_and_options, positional_targets)``, or ``None`` if unsupported.

    Fail-closed on option parsing: only allowlisted zero-arg flags, allowlisted strictly-1-value options, and
    unambiguous ``--opt=value`` options are accepted. Any unrecognised ``--opt`` without ``=value`` (such as
    ``--cov``, which takes an optional argument) or unrecognised short option returns ``None`` so the caller falls
    back to the full command instead of risking dropped or swallowed selectors.
    """

    start = _pytest_start(argv)
    if start is None:
        return None
    options: list[str] = list(argv[:start])
    positionals: list[str] = []
    i, n = start, len(argv)
    while i < n:
        token = argv[i]
        if token == "--":
            return None  # end-of-options marker: do not rewrite
        if token.startswith("--"):
            name, eq, value = token[2:].partition("=")
            if not name or _is_collection_widening_option(name, allow_prefix=bool(eq)) or name in {"config-file", "inifile"}:
                return None
            if name == "override-ini":
                if eq:
                    if _override_ini_widens_collection(value):
                        return None
                    options.append(token)
                else:
                    if i + 1 >= n or _override_ini_widens_collection(argv[i + 1]):
                        return None
                    options.append(token)
                    i += 1
                    options.append(argv[i])
            elif eq:
                options.append(token)
            elif name in _PYTEST_LONG_VALUED:
                if i + 1 >= n:
                    return None
                options.append(token)
                i += 1
                options.append(argv[i])
            elif name in _PYTEST_LONG_FLAGS:
                options.append(token)
            else:
                return None
        elif token.startswith("-") and token != "-":
            k = 1
            while k < len(token):
                letter = token[k]
                if letter in _PYTEST_SHORT_FLAGS:
                    k += 1
                    continue
                if letter in _PYTEST_SHORT_VALUED:
                    if k + 1 < len(token):
                        if letter == "o" and _override_ini_widens_collection(token[k + 1 :]):
                            return None
                        options.append(token)
                    else:
                        if i + 1 >= n:
                            return None
                        if letter == "o" and _override_ini_widens_collection(argv[i + 1]):
                            return None
                        options.append(token)
                        i += 1
                        options.append(argv[i])
                    break
                return None
            else:
                options.append(token)
        else:
            positionals.append(token)
        i += 1
    return options, positionals


def _selector_within_scope(selector: str, scope: str) -> bool:
    sel_path = selector.split("::", 1)[0].rstrip("/")
    scope_path = scope.split("::", 1)[0].rstrip("/")
    if not scope_path or scope_path == ".":
        return True
    if "::" in scope:
        return selector == scope
    return sel_path == scope_path or sel_path.startswith(scope_path + "/")


def narrow_pytest_command(
    command: Sequence[str],
    selectors: Sequence[str],
    *,
    worktree: Path,
    policy: ProjectPolicy,
) -> tuple[tuple[str, ...], tuple[str, ...], str] | None:
    """Rewrite a pytest command to run ``selectors``. Returns ``(argv, used_selectors, reason)`` or ``None``."""

    split = split_pytest_command(command)
    if split is None:
        return None
    options, positionals = split
    if positionals:
        matched = tuple(
            sel for sel in selectors if any(_selector_within_scope(sel, scope) for scope in positionals)
        )
        if not matched:
            return None
    else:
        matched = tuple(selectors)
    # Always place selectors after `--` so no preceding option (including optional-arg plugin options) can consume one.
    candidate = tuple([*options, "--", *matched])
    decision = evaluate(
        policy,
        ActionRequest(kind="test_command", command=candidate, worktree=str(worktree)),
    )
    if not decision.allowed:
        return None
    return candidate, matched, "affected_selected"


def _full_plan(
    task: Mapping[str, Any],
    *,
    stage: str,
    candidate_sha: str,
    requested_mode: str,
    reason: str,
    detail: str,
    changed_files: Sequence[str],
    config_trigger_files: Sequence[str] = (),
    always_run: Sequence[str] = (),
    impact: Mapping[str, Any] | None = None,
) -> TestSelectionPlan:
    tests: dict[str, PerTestSelection] = {}
    for test in task["required_tests"]:
        if not test["required"]:
            continue
        test_id = str(test["test_id"])
        tests[test_id] = PerTestSelection(
            test_id=test_id,
            mode="full",
            reason=reason,
            selectors=(),
            command=tuple(test["command"]),
        )
    return TestSelectionPlan(
        stage=stage,
        candidate_sha=candidate_sha,
        requested_mode=requested_mode,
        mode="full",
        reason=reason,
        detail=detail,
        changed_files=tuple(changed_files),
        config_trigger_files=tuple(config_trigger_files),
        affected_tests=(),
        always_run=tuple(always_run),
        tests=tests,
        impact=impact,
    )


def select_tests(
    task: Mapping[str, Any],
    *,
    stage: str,
    candidate_sha: str,
    worktree: Path,
    changed_files: Sequence[str],
    policy: ProjectPolicy,
    settings: TestSelectionSettings,
    context_provider: ContextOSProvider | None,
    changed_gitlinks: Sequence[str] = (),
) -> TestSelectionPlan:
    """Decide which test commands run for ``stage`` when ``test_selection`` is opted in."""

    if stage != "candidate":
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="integration_stage_always_full",
            detail="INTEGRATION always runs the full required test suite",
            changed_files=changed_files,
            always_run=settings.always_run,
        )

    gitlink_triggers = tuple(changed_gitlinks)
    if gitlink_triggers:
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="submodule_or_gitlink_changed",
            detail=f"change touches submodule/gitlink(s): {', '.join(gitlink_triggers[:5])}",
            changed_files=changed_files,
            always_run=settings.always_run,
        )

    if not changed_files:
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="no_changed_files",
            detail="no changed files observed; falling back to full suite",
            changed_files=changed_files,
            always_run=settings.always_run,
        )

    config_triggers = tuple(
        path for path in changed_files if is_config_or_build_file(path, settings.full_run_patterns)
    )
    if config_triggers:
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="config_or_build_changed",
            detail=f"change touches config/build file(s): {', '.join(config_triggers[:5])}",
            changed_files=changed_files,
            config_trigger_files=config_triggers,
            always_run=settings.always_run,
        )

    if policy.context_provider is None or not policy.context_provider.enabled or context_provider is None:
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="context_provider_disabled",
            detail="ContextOS provider is not enabled for this project; falling back to full suite",
            changed_files=changed_files,
            always_run=settings.always_run,
        )

    required_test_ids = {str(t["test_id"]) for t in task["required_tests"] if t["required"]}
    always_run_ids = {item for item in settings.always_run if item in required_test_ids}
    always_run_selectors: list[str] = []
    for item in settings.always_run:
        if item in always_run_ids:
            continue
        file_part = item.split("::", 1)[0]
        resolved = _safe_worktree_file(worktree, file_part)
        if resolved is None:
            return _full_plan(
                task,
                stage=stage,
                candidate_sha=candidate_sha,
                requested_mode=settings.mode,
                reason="always_run_missing",
                detail=f"configured always_run selector {item!r} does not exist in worktree; falling back to full suite",
                changed_files=changed_files,
                always_run=settings.always_run,
            )
        always_run_selectors.append(item)

    pytest_cfg = read_pytest_config(worktree)
    if pytest_cfg.collection_widening:
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="collection_widening_option",
            detail=pytest_cfg.widening_detail or "pytest configuration widens collection; falling back to full suite",
            changed_files=changed_files,
            always_run=settings.always_run,
        )

    python_files = pytest_cfg.python_files
    non_test_changed = tuple(
        path
        for path in changed_files
        if not is_test_file(path, patterns=python_files)
    )

    impact = context_provider.impact(
        task,
        worktree=worktree,
        base_sha=str(task["base_sha"]),
        candidate_sha=candidate_sha,
        changed_files=changed_files,
        required_files=non_test_changed,
        depth=settings.depth,
    )
    if impact.status == "disabled":
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="context_provider_disabled",
            detail="ContextOS provider is disabled; falling back to full suite",
            changed_files=changed_files,
            always_run=settings.always_run,
            impact=impact.diagnostic,
        )
    if impact.status == "unavailable":
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="contextos_unavailable",
            detail=f"ContextOS impact unavailable ({impact.diagnostic.get('code', 'unknown')}); falling back to full suite",
            changed_files=changed_files,
            always_run=settings.always_run,
            impact=impact.diagnostic,
        )
    if impact.status != "ok":
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="impact_partial_or_unknown",
            detail=f"ContextOS impact incomplete ({impact.diagnostic.get('code', 'partial')}); falling back to full suite",
            changed_files=changed_files,
            always_run=settings.always_run,
            impact=impact.diagnostic,
        )

    unindexed_non_test = [path for path in non_test_changed if path not in impact.indexed_files]
    if unindexed_non_test:
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="impact_partial_or_unknown",
            detail=f"changed non-test file(s) missing indexed refs in ContextOS: {', '.join(unindexed_non_test[:5])}",
            changed_files=changed_files,
            always_run=settings.always_run,
            impact={**impact.diagnostic, "code": "unindexed_changed_file", "detail": unindexed_non_test[0]},
        )

    changed_test_selectors: list[str] = []
    for path in changed_files:
        if is_test_file(path, patterns=python_files):
            selector = resolve_pytest_selector(worktree, path)
            if selector is not None:
                changed_test_selectors.append(selector)
    impacted_test_selectors: list[str] = []
    for entry in impact.impacted:
        if is_test_file(entry.file, patterns=python_files):
            selector = resolve_pytest_selector(worktree, entry.file, entry.symbol)
            if selector is not None:
                impacted_test_selectors.append(selector)

    if non_test_changed and not impacted_test_selectors:
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="empty_mapping",
            detail="ContextOS impact mapped changed non-test file(s) to no test selectors; falling back to full suite",
            changed_files=changed_files,
            always_run=settings.always_run,
            impact=impact.diagnostic,
        )

    affected_selectors = _dedupe_selectors([*changed_test_selectors, *impacted_test_selectors])
    if not affected_selectors:
        return _full_plan(
            task,
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            reason="empty_mapping",
            detail="ContextOS impact mapped changed files to no test selectors; falling back to full suite",
            changed_files=changed_files,
            always_run=settings.always_run,
            impact=impact.diagnostic,
        )

    combined_selectors = _dedupe_selectors([*affected_selectors, *always_run_selectors])
    per_test: dict[str, PerTestSelection] = {}
    any_affected = False
    for test in task["required_tests"]:
        if not test["required"]:
            continue
        test_id = str(test["test_id"])
        original = tuple(test["command"])
        if test_id in always_run_ids:
            per_test[test_id] = PerTestSelection(
                test_id=test_id,
                mode="full",
                reason="always_run",
                selectors=(),
                command=original,
            )
            continue
        narrowed = narrow_pytest_command(original, combined_selectors, worktree=worktree, policy=policy)
        if narrowed is None:
            per_test[test_id] = PerTestSelection(
                test_id=test_id,
                mode="full",
                reason="unsupported_runner_full",
                selectors=(),
                command=original,
            )
            continue
        cmd, used, reason = narrowed
        any_affected = True
        per_test[test_id] = PerTestSelection(
            test_id=test_id,
            mode="affected",
            reason=reason,
            selectors=used,
            command=cmd,
        )

    if not any_affected:
        return TestSelectionPlan(
            stage=stage,
            candidate_sha=candidate_sha,
            requested_mode=settings.mode,
            mode="full",
            reason="unsupported_runner_full",
            detail="no required test command could be narrowed to affected pytest selectors; ran full suite",
            changed_files=tuple(changed_files),
            config_trigger_files=(),
            affected_tests=affected_selectors,
            always_run=settings.always_run,
            tests=per_test,
            impact=impact.diagnostic,
        )

    return TestSelectionPlan(
        stage=stage,
        candidate_sha=candidate_sha,
        requested_mode=settings.mode,
        mode="affected",
        reason="affected_selected",
        detail=f"selected {len(combined_selectors)} test selector(s) from ContextOS impact",
        changed_files=tuple(changed_files),
        config_trigger_files=(),
        affected_tests=affected_selectors,
        always_run=settings.always_run,
        tests=per_test,
        impact=impact.diagnostic,
    )
