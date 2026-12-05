"""A small git repo with three synthetic merged 'PRs', built offline for the bench tests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from bench import TASKS_SCHEMA

ENV = {"GIT_AUTHOR_NAME": "Human", "GIT_AUTHOR_EMAIL": "h@example.invalid", "GIT_COMMITTER_NAME": "Human",
       "GIT_COMMITTER_EMAIL": "h@example.invalid", "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
       "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo: Path, *args: str) -> str:
    import os
    result = subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True, check=True,
                            env={**os.environ, **ENV})
    return result.stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")


def _pr(repo: Path, message: str, files: dict[str, str]) -> str:
    _write(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


MATHS = "def add(a, b):\n    return a + b\n"
TEST_MATHS = ("import unittest\nfrom maths import add\n\n\nclass T(unittest.TestCase):\n"
              "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n")


def make_repo(root: Path) -> tuple[Path, dict[str, str]]:
    repo = root / "source"
    repo.mkdir()
    _git(repo, "init", "--quiet", "--initial-branch=main")
    _pr(repo, "initial", {"README.md": "# fixture\n", "LICENSE": "MIT\n", "maths.py": MATHS,
                          "strings.py": "def shout(s):\n    return s.upper()\n", "test_maths.py": TEST_MATHS})
    shas = {}
    # PR 1 (feature): add `mul`, with its own test.
    shas["pr1"] = _pr(repo, "Add mul", {
        "maths.py": MATHS + "\n\ndef mul(a, b):\n    return a * b\n",
        "test_mul.py": ("import unittest\nfrom maths import mul\n\n\nclass T(unittest.TestCase):\n"
                        "    def test_mul(self):\n        self.assertEqual(mul(3, 4), 12)\n")})
    # PR 2 (bugfix): shout adds an exclamation mark.
    shas["pr2"] = _pr(repo, "Shout adds a bang", {
        "strings.py": "def shout(s):\n    return s.upper() + '!'\n",
        "test_strings.py": ("import unittest\nfrom strings import shout\n\n\nclass T(unittest.TestCase):\n"
                            "    def test_shout(self):\n        self.assertEqual(shout('hi'), 'HI!')\n")})
    # PR 3 (refactor): rename a helper; the human also adds a test.
    shas["pr3"] = _pr(repo, "Add sub", {
        "maths.py": (repo / "maths.py").read_text() + "\n\ndef sub(a, b):\n    return a - b\n",
        "test_sub.py": ("import unittest\nfrom maths import sub\n\n\nclass T(unittest.TestCase):\n"
                        "    def test_sub(self):\n        self.assertEqual(sub(5, 3), 2)\n")})
    return repo, shas


def task_list(repo: Path, shas: dict[str, str], path: Path) -> Path:
    document = {
        "schema_version": TASKS_SCHEMA,
        "defaults": {"repo": str(repo), "test_command": [sys.executable, "-m", "unittest", "-v"]},
        "prs": [
            {"pr": "1", "title": "Add mul", "body": "Add maths.mul(a, b) returning the product.",
             "merge_sha": shas["pr1"], "type": "feature"},
            {"pr": "2", "title": "Shout adds a bang", "body": "strings.shout should end with an exclamation mark.",
             "merge_sha": shas["pr2"], "type": "bugfix", "mock_behavior": {"mode": "sprawl"}},
            {"pr": "3", "title": "Add sub", "body": "Add maths.sub(a, b).", "merge_sha": shas["pr3"],
             "type": "feature",
             "mock_behavior": {"mode": "writes",
                               "writes": {"maths.py": MATHS + "\n\ndef mul(a, b):\n    return a * b\n"
                                         "\n\ndef sub(a, b):\n    return b - a\n"}}},
        ],
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return path
