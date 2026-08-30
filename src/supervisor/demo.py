"""Disposable repository fixture for the deterministic truth slice."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from state import StateStore

from .supervisor import SupervisorOutcome, TruthSliceSupervisor


BASE_IMPLEMENTATION = '''def greet(name: str) -> str:
    """Return the baseline greeting."""
    return f"Hello {name}"
'''

BASE_TEST = '''import unittest

from greeting import greet


class GreetingTests(unittest.TestCase):
    def test_greeting(self) -> None:
        self.assertEqual(greet("Orchid"), "Hello Orchid")


if __name__ == "__main__":
    unittest.main()
'''

UPDATED_IMPLEMENTATION = '''def greet(name: str) -> str:
    """Return a punctuated greeting."""
    return f"Hello, {name}!"
'''

UPDATED_TEST = '''import unittest

from greeting import greet


class GreetingTests(unittest.TestCase):
    def test_greeting_has_punctuation(self) -> None:
        self.assertEqual(greet("Orchid"), "Hello, Orchid!")

    def test_greeting_preserves_name(self) -> None:
        self.assertIn("Ada", greet("Ada"))


if __name__ == "__main__":
    unittest.main()
'''


@dataclass(frozen=True)
class DemoFixture:
    root: Path
    repo: Path
    database: Path
    artifacts: Path
    base_sha: str
    ticket: dict[str, Any]
    worker_plan: dict[str, Any]
    review_plan: dict[str, Any]

    def supervisor(
        self,
        *,
        worker_plan: dict[str, Any] | None = None,
        review_plan: dict[str, Any] | None = None,
        crash_after_state: str | None = None,
    ) -> TruthSliceSupervisor:
        return TruthSliceSupervisor(
            StateStore(self.database),
            self.repo,
            self.artifacts,
            implementation_plan=worker_plan or self.worker_plan,
            review_plan=review_plan or self.review_plan,
            provider_timeout_seconds=5,
            crash_after_state=crash_after_state,
        )


def create_demo_fixture(root: str | Path, *, task_id: str = "TS-0001") -> DemoFixture:
    """Create a clean disposable Git repository and its complete frozen ticket."""

    fixture_root = Path(root).resolve()
    fixture_root.mkdir(parents=True, exist_ok=True)
    repo = fixture_root / "product"
    repo.mkdir()

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    git("init", "--initial-branch=main")
    git("config", "user.name", "Orchid Fixture")
    git("config", "user.email", "orchid-fixture@example.invalid")
    (repo / "greeting.py").write_text(BASE_IMPLEMENTATION, encoding="utf-8")
    (repo / "test_greeting.py").write_text(BASE_TEST, encoding="utf-8")
    (repo / "README.md").write_text("# Frozen demo interface\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".worktrees/\n__pycache__/\n.orchid/\n", encoding="utf-8")
    git("add", ".gitignore", "README.md", "greeting.py", "test_greeting.py")
    git("commit", "-m", "Create greeting fixture")
    base_sha = git("rev-parse", "HEAD")
    # Keep the repository's primary checkout off the integration target so
    # update-ref can atomically fast-forward main without touching user files.
    git("switch", "-c", "fixture-control")

    test_command = [sys.executable, "-m", "unittest", "-v"]
    ticket: dict[str, Any] = {
        "contract_version": "1",
        "task_id": task_id,
        "project_id": "truth-slice-demo",
        "repo_path": str(repo),
        "default_branch": "main",
        "base_sha": base_sha,
        "risk": "ordinary",
        "objective": "Punctuate the greeting while preserving the supplied name.",
        "requirements": ["greet(name) returns 'Hello, <name>!' for an ordinary name."],
        "owned_files": ["greeting.py", "test_greeting.py"],
        "prohibited_files": ["README.md", ".gitignore"],
        "frozen_interfaces": [
            {
                "interface_id": "demo-readme-v1",
                "locations": ["README.md"],
                "rule": "May be read but must not be changed by this task.",
            }
        ],
        "non_goals": ["No packaging, dashboard, or provider integration changes."],
        "acceptance_criteria": [
            "greet('Orchid') equals 'Hello, Orchid!' and the name remains present."
        ],
        "required_tests": [
            {
                "test_id": "unit",
                "command": test_command,
                "timeout_seconds": 10,
                "required": True,
            }
        ],
        "required_commit": {
            "minimum_count": 1,
            "message_subject": "Punctuate greeting",
            "trailers": {
                "Orchid-Task": task_id,
                "Orchid-Execution": "${execution_id}",
            },
        },
        "required_report": {
            "schema": "worker_output/v1",
            "relative_path": ".orchid/worker-output.json",
        },
        "max_retries": 1,
    }
    worker_plan = {
        "summary": "Updated greeting implementation and deterministic tests.",
        "writes": {
            "greeting.py": UPDATED_IMPLEMENTATION,
            "test_greeting.py": UPDATED_TEST,
        },
        "commands": [
            {"command": test_command, "test_id": "unit"},
            {"command": ["git", "add", "greeting.py", "test_greeting.py"]},
            {
                "command": [
                    "git",
                    "commit",
                    "-m",
                    "Punctuate greeting",
                    "-m",
                    f"Orchid-Task: {task_id}\nOrchid-Execution: ${{execution_id}}",
                ]
            },
        ],
        "acceptance_status": "not_verified",
    }
    review_plan = {"summary": "The exact tested diff has no blocking findings.", "findings": []}
    return DemoFixture(
        root=fixture_root,
        repo=repo,
        database=fixture_root / "control" / "orchid.db",
        artifacts=fixture_root / "control" / "artifacts",
        base_sha=base_sha,
        ticket=ticket,
        worker_plan=worker_plan,
        review_plan=review_plan,
    )


def run_demo(root: str | Path) -> tuple[DemoFixture, SupervisorOutcome]:
    fixture = create_demo_fixture(root)
    return fixture, fixture.supervisor().run(fixture.ticket)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orchid-truth-slice-demo")
    parser.add_argument("--keep", type=Path, help="Keep the fixture at this directory")
    args = parser.parse_args(argv)
    if args.keep:
        fixture, outcome = run_demo(args.keep)
        payload = {"root": str(fixture.root), "outcome": outcome.to_dict()}
    else:
        with tempfile.TemporaryDirectory(prefix="orchid-truth-slice-") as directory:
            fixture, outcome = run_demo(directory)
            payload = {"root": "disposed", "outcome": outcome.to_dict()}
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0 if outcome.state == "DONE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
