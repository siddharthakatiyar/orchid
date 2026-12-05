"""Disposable repository fixture for the deterministic truth slice."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from state import StateStore
from config import (
    AdapterCapabilityView,
    build_ready_availability_view,
    build_resolved_control_plane_config,
    load_configuration,
)
from execution.environment import ExplicitEnvironmentCredentialSource
from execution.process import LocalProcessRunner
from host import refuse_sandboxed_engines
from providers import DeterministicMockProvider, build_mock_composition

from .configured_execution import ConfiguredExecutionService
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
        profile: str = "mock_a",
        worker_plan: dict[str, Any] | None = None,
        review_plan: dict[str, Any] | None = None,
        crash_after_state: str | None = None,
    ) -> TruthSliceSupervisor:
        """Build the normal, explicitly mock-profile-routed truth-slice supervisor."""

        return self.configured_supervisor(
            profile=profile,
            worker_plan=worker_plan,
            review_plan=review_plan,
            crash_after_state=crash_after_state,
        )

    def legacy_supervisor(
        self,
        *,
        worker_plan: dict[str, Any] | None = None,
        review_plan: dict[str, Any] | None = None,
        crash_after_state: str | None = None,
    ) -> TruthSliceSupervisor:
        """Deprecated one-window compatibility wrapper for legacy mock construction."""

        return TruthSliceSupervisor(
            StateStore(self.database),
            self.repo,
            self.artifacts,
            implementation_plan=worker_plan or self.worker_plan,
            review_plan=review_plan or self.review_plan,
            provider_timeout_seconds=5,
            crash_after_state=crash_after_state,
        )

    def configured_supervisor(
        self,
        *,
        crash_after_state: str | None = None,
        **options: Any,
    ) -> TruthSliceSupervisor:
        """Build one explicitly selected profile without provider-name literals."""

        store = StateStore(self.database)
        return TruthSliceSupervisor(
            store,
            self.repo,
            self.artifacts,
            configured_execution=self.configured_execution(store, **options),
            crash_after_state=crash_after_state,
        )

    def configured_execution(
        self,
        store: StateStore,
        *,
        profile: str = "mock_a",
        worker_plan: dict[str, Any] | None = None,
        review_plan: dict[str, Any] | None = None,
        process_environment: dict[str, str] | None = None,
        invocation_id_generator: Any | None = None,
        adapter_factory: Any | None = None,
    ) -> ConfiguredExecutionService:
        """The configured mock execution service of one profile on ``store`` (a host that builds its own supervisors,
        such as ``orchidctl serve --loop``, passes it as ``configured_execution``)."""

        repository_root = Path(__file__).resolve().parents[2]
        loaded = load_configuration(
            repository_root / "config" / "control-plane.yaml",
            profile_name=profile,
            environment={},
            runtime_override_path=None,
        )
        resolved = build_resolved_control_plane_config(
            loaded, reload_generation=1, repository_root=repository_root
        )
        refuse_sandboxed_engines(loaded.config)  # real engines need the Linux sandbox stack
        capabilities = AdapterCapabilityView(frozenset({"deterministic_mock_v1"}))
        availability = build_ready_availability_view(loaded.config, capabilities)
        implementation_candidate = loaded.config.roles[
            next(role for role in loaded.config.roles if role.value == "implementation_worker")
        ].candidates["mock_implementation"]
        review_candidate = loaded.config.roles[
            next(role for role in loaded.config.roles if role.value == "standard_reviewer")
        ].candidates["mock_reviewer"]
        implementation_provider = loaded.config.models[
            implementation_candidate.model
        ].provider
        review_provider = loaded.config.models[review_candidate.model].provider
        plans = {
            alias: {"summary": f"Unused configured plan for {alias}."}
            for alias, provider in loaded.config.providers.items()
            if provider.family.value == "local_mock"
        }
        plans[implementation_provider] = dict(worker_plan or self.worker_plan)
        plans[review_provider] = dict(review_plan or self.review_plan)
        provider_runner = LocalProcessRunner(
            self.artifacts / "configured-provider-process-logs",
            cancellation_grace_seconds=resolved.config.runtime.limits.cancellation_grace_seconds,
        )

        def default_factory(identity, plan):
            return DeterministicMockProvider(
                name=identity.provider_alias,
                provider_org=identity.independence_group,
                model=identity.native_model_id,
                process_runner=provider_runner,
                plan=plan,
            )

        composition = build_mock_composition(
            resolved,
            adapter_factories={
                "deterministic_mock_v1": adapter_factory or default_factory
            },
            mock_plans=plans,
        )
        return ConfiguredExecutionService(
            resolved=resolved,
            availability=availability,
            adapter_capabilities=capabilities,
            composition=composition,
            store=store,
            clock=lambda: datetime.now(UTC),
            invocation_id_generator=(
                invocation_id_generator
                or (lambda execution_id: f"invoke-{execution_id}-{uuid.uuid4().hex}")
            ),
            credential_source=ExplicitEnvironmentCredentialSource(),
            process_environment=process_environment or {},
        )


def create_demo_fixture(root: str | Path, *, task_id: str = "TS-0001",
                        git_environment: Mapping[str, str] | None = None) -> DemoFixture:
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
            env={
                **(os.environ if git_environment is None else git_environment),
                "GIT_AUTHOR_DATE": "2026-08-31T00:00:00Z",
                "GIT_COMMITTER_DATE": "2026-08-31T00:00:00Z",
            },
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


def run_demo(root: str | Path, *, profile: str = "mock_a") -> tuple[DemoFixture, SupervisorOutcome]:
    fixture = create_demo_fixture(root)
    return fixture, fixture.supervisor(profile=profile).run(fixture.ticket)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orchid-truth-slice-demo")
    parser.add_argument("--keep", type=Path, help="Keep the fixture at this directory")
    parser.add_argument(
        "--profile",
        choices=("mock_a", "mock_b"),
        default="mock_a",
        help="Explicit safe mock profile (default: mock_a)",
    )
    args = parser.parse_args(argv)
    if args.keep:
        fixture, outcome = run_demo(args.keep, profile=args.profile)
        payload = {"root": str(fixture.root), "outcome": outcome.to_dict()}
    else:
        with tempfile.TemporaryDirectory(prefix="orchid-truth-slice-") as directory:
            fixture, outcome = run_demo(directory, profile=args.profile)
            payload = {"root": "disposed", "outcome": outcome.to_dict()}
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0 if outcome.state == "DONE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
