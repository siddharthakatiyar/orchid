"""Small git and process helpers for the bench (stdlib only)."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence


class BenchError(Exception):
    """A benchmark input or environment problem (bad task list, missing commit)."""


def git(repo: str | Path, *args: str, check: bool = True, env: Mapping[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], text=True, capture_output=True, check=False,
        env={**os.environ, **(env or {}), "GIT_TERMINAL_PROMPT": "0"},
    )
    if check and result.returncode != 0:
        raise BenchError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def git_bytes(repo: str | Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    if result.returncode != 0:
        raise BenchError(f"git {' '.join(args)} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def changed_files(repo: str | Path, base: str, tip: str) -> list[str]:
    """Paths changed between two commits (no rename detection, so a rename is a delete plus an add)."""

    out = git_bytes(repo, "diff", "--name-only", "--no-renames", "-z", f"{base}", f"{tip}")
    return sorted(p for p in out.decode("utf-8", "surrogateescape").split("\0") if p)


def numstat(repo: str | Path, base: str, tip: str, paths: Sequence[str] | None = None) -> dict[str, int]:
    """``{path: added + deleted}``; binary files count as 0 lines."""

    args = ["diff", "--numstat", "--no-renames", "-z", base, tip]
    if paths is not None:
        if not paths:
            return {}
        args += ["--", *paths]
    raw = git_bytes(repo, *args).decode("utf-8", "surrogateescape")
    lines: dict[str, int] = {}
    for entry in raw.split("\0"):
        if not entry:
            continue
        added, deleted, path = entry.split("\t", 2)
        lines[path] = (int(added) if added.isdigit() else 0) + (int(deleted) if deleted.isdigit() else 0)
    return lines


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Repository-relative glob: ``*`` stays inside a segment, ``**`` crosses segments, ``?`` is one non-/ char."""

    out, i = "", 0
    while i < len(pattern):
        char = pattern[i]
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
            continue
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
            continue
        out += "[^/]*" if char == "*" else "[^/]" if char == "?" else re.escape(char)
        i += 1
    return re.compile(f"^{out}$")


def matches_any(path: str, patterns: Sequence[str]) -> bool:
    return any(glob_to_regex(p).match(path) for p in patterns)


@dataclass(frozen=True)
class CommandResult:
    code: int
    output: str
    timed_out: bool


def run_command(argv: Sequence[str], cwd: str | Path, timeout: float) -> CommandResult:
    try:
        result = subprocess.run(
            list(argv), cwd=str(cwd), text=True, capture_output=True, timeout=timeout, check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired as error:
        out = (error.stdout or b"")
        text = out.decode(errors="replace") if isinstance(out, bytes) else out
        return CommandResult(124, text, True)
    except OSError as error:
        return CommandResult(127, str(error), False)
    return CommandResult(result.returncode, result.stdout + result.stderr, False)
