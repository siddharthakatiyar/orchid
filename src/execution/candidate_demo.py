"""Disposable greeting candidate production proof; never a provider truth slice.

The fake editor writes two source files and terminates. Trusted code alone creates
Git objects and the candidate ref. Optional Python checks use an already-qualified,
credential-free read-only sandbox; defaults explicitly report them not run.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from execution.candidate import CandidateInputs
from execution.candidate_checks import PythonCheck, python_check_command, run_candidate_checks
from execution.candidate_finalize import CandidateFinalizer, CommitIdentity
from execution.process import LocalProcessRunner, ProcessJournalContext, ProcessState
from git.candidate import CandidateGit
from state import StateStore
from supervisor.demo import UPDATED_IMPLEMENTATION, UPDATED_TEST, create_demo_fixture


EDITABLE_UNIT = PythonCheck("editable-unit", '''import os, sys, unittest
sys.path.insert(0, os.getcwd())
suite = unittest.defaultTestLoader.discover(os.getcwd(), pattern="test*.py")
result = unittest.TextTestRunner(verbosity=2).run(suite)
assert result.testsRun > 0 and result.wasSuccessful(), "editable unit tests failed"
''', False)

INDEPENDENT_GREETING = PythonCheck("independent-acceptance", '''import os, sys
sys.path.insert(0, os.getcwd())
from greeting import greet
names = ("Orchid", "", "  Orchid  ", "A!?,\\nB", "नमस्ते 🌱", "O'Neil")
for name in names:
    actual = greet(name)
    expected = "Hello, " + name + "!"
    assert actual == expected, (repr(name), repr(actual), repr(expected))
print("independent greeting cases passed:", len(names))
''', True)


def prepare_candidate_fixture(root: Path, *, operation_id: str, mount_scaffolds: bool = False,
                              before_source=None, minimum_commits=1):
    """Shared pinned greeting task/source preparation for deterministic and native proposals."""
    if not root.is_absolute() or root.exists():
        raise ValueError("candidate fixture requires a fresh absolute disposable root")
    root.mkdir(mode=0o700, parents=True)
    authority = root / "authority"
    authority.mkdir(mode=0o700)
    hooks, home = authority / "empty-hooks", authority / "git-home"
    hooks.mkdir(mode=0o700)
    home.mkdir(mode=0o700)
    # Reuse the original fixture with an explicit isolated Git environment. No
    # parent/global auth/config changes or ambient GIT_* variables are inherited.
    fixture = create_demo_fixture(root / "fixture", git_environment={
        "PATH": "/usr/bin:/bin", "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": str(hooks),
        "GIT_CONFIG_KEY_1": "init.templateDir", "GIT_CONFIG_VALUE_1": str(hooks),
        "GIT_CONFIG_KEY_2": "commit.gpgSign", "GIT_CONFIG_VALUE_2": "false",
    })
    task = fixture.ticket
    task["requirements"] = ["greet(name) returns exactly 'Hello, ' + name + '!' without changing the name."]
    task["acceptance_criteria"] = ["Preserve ordinary, empty, whitespace, punctuation/newline, Unicode and apostrophe names exactly."]
    task["required_tests"] = [
        {"test_id": check.check_id, "command": list(python_check_command(check)),
         "timeout_seconds": 10, "required": True}
        for check in (EDITABLE_UNIT, INDEPENDENT_GREETING)
    ]
    task['required_commit']['minimum_count'] = minimum_commits
    store = StateStore(authority / "state.sqlite")
    store.create_project(task["project_id"], str(fixture.repo), "main")
    store.create_task(task["task_id"], task["project_id"], "Offline candidate greeting", fixture.base_sha, contract=task)
    inputs = CandidateInputs(task=task, store=store, git=CandidateGit(fixture.repo, authority), authority=authority)
    if before_source is not None:
        before_source(inputs)
    source = inputs.prepare(operation_id=operation_id, directory=root / "editable",
                            read_scope=("greeting.py", "test_greeting.py", "README.md"), mount_scaffolds=mount_scaffolds)
    return inputs, source


def run_candidate_demo(root: Path, *, variant: str = "good", qualification_path: Path | None = None,
                       binary: Path | None = None, launcher: Path | None = None) -> dict:
    if variant not in {"good", "weakened"}:
        raise ValueError("unknown candidate variant")
    operation = f"phase2b1-{variant}"
    inputs, source = prepare_candidate_fixture(root, operation_id=operation)
    authority, store = inputs.authority, inputs.store
    implementation, tests = UPDATED_IMPLEMENTATION, UPDATED_TEST
    if variant == "weakened":
        implementation = 'def greet(name: str) -> str:\n    return "Hello, " + name.strip() + "!"\n'
        tests = 'import unittest\nclass Weakened(unittest.TestCase):\n    def test_no_behavior(self):\n        self.assertTrue(True)\n'
    script = ("from pathlib import Path\nimport os, time\nos.umask(0o022)\ntime.sleep(.03)\n"
              f"Path('greeting.py').write_text({implementation!r})\n"
              f"Path('test_greeting.py').write_text({tests!r})\n")
    runner = LocalProcessRunner(authority / "editor-process", cancellation_grace_seconds=.1)
    process = runner.start((sys.executable, "-I", "-c", script), cwd=Path(source.directory),
                           timeout_seconds=5, environment={"PATH": "/usr/bin:/bin"},
                           inherit_ambient_environment=False, run_id=operation,
                           journal_context=ProcessJournalContext(operation, source.sha256))
    result = runner.wait(process)
    if result.state is not ProcessState.SUCCEEDED:
        raise RuntimeError("deterministic editor did not complete")
    capture = inputs.capture(source, result, claimed_changes=("greeting.py", "test_greeting.py"))
    admission = inputs.admit(source, capture)
    finalizer = CandidateFinalizer(inputs)
    receipt = finalizer.finalize(source, capture, admission, candidate_ref=finalizer.candidate_ref(operation),
                                 expected_old_sha=None,
                                 author=CommitIdentity("Orchid Fixture", "orchid-fixture@example.invalid", 1788134400),
                                 committer=CommitIdentity("Orchid Finalizer", "orchid-finalizer@example.invalid", 1788134401))
    object_verification = finalizer.verify(source, capture, admission, receipt)
    test_runner = None
    if qualification_path is not None and binary is not None and launcher is not None:
        from execution.candidate_contained import QualifiedFixtureRunner
        test_runner = QualifiedFixtureRunner(inputs, qualification_path=qualification_path, binary=binary, launcher=launcher)
    disposition = run_candidate_checks(finalizer, source, capture, admission, receipt, directory=root / "tested",
                                        checks=(EDITABLE_UNIT, INDEPENDENT_GREETING), runner=test_runner)
    summary = {
        "variant": variant, "base_sha": source.base_sha, "source_manifest_sha256": source.sha256,
        "capture_manifest_sha256": capture.sha256, "admitted_manifest_sha256": admission.sha256,
        "candidate_tree_id": receipt.tree_id, "candidate_commit_id": receipt.commit_id,
        "candidate_ref": receipt.candidate_ref, "changed_paths": list(admission.changed_paths),
        "commit_provenance": receipt.provenance, "objects_verified": object_verification.verified,
        "test_dispositions": [asdict(item) for item in disposition.observations],
        "tests_passed": disposition.tests_passed, "task_state": store.get_task(source.task_id)["state"],
        "review_records": len(store.list_reviews(source.task_id)), "actions": len(store.list_actions(source.task_id)),
        "main_sha": inputs.git.text("rev-parse", "refs/heads/main"),
        "control_head_sha": inputs.git.text("rev-parse", "HEAD"),
    }
    inputs.persist(operation, "demo-summary", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--variant", choices=("good", "weakened"), default="good")
    parser.add_argument("--qualification", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--launcher", type=Path)
    args = parser.parse_args(argv)
    if any((args.qualification, args.binary, args.launcher)) and not all((args.qualification, args.binary, args.launcher)):
        parser.error("contained fixture tests require explicit qualification, binary, and launcher together")
    print(json.dumps(run_candidate_demo(args.root, variant=args.variant, qualification_path=args.qualification,
                                        binary=args.binary, launcher=args.launcher), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
