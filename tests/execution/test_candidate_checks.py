from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from execution.candidate import CandidateError
from execution.candidate_checks import CheckObservation, PythonCheck, run_candidate_checks
from execution.candidate_finalize import CandidateFinalizer
from tests.execution.test_candidate_finalize import admitted, finalize
from supervisor.demo import UPDATED_IMPLEMENTATION


CHECKS = (PythonCheck("editable-unit", "# simulated editable tests", False),
          PythonCheck("independent-acceptance", "# simulated separately authored acceptance", True))


class SimulatedRunner:
    def __init__(self, *, independent_pass=True):
        self.independent_pass = independent_pass
        self.seen = []

    def run(self, view, check):
        # Read fixture bytes to assert orchestration; never execute/import them.
        self.seen.append((view.candidate_sha, check.check_id, (Path(view.directory) / "greeting.py").read_bytes()))
        passed = not check.independently_authored or self.independent_pass
        return CheckObservation(view.candidate_sha, view.sha256, check.sha256, "simulated",
                                "passed" if passed else "failed", "unit_test_simulation", 0 if passed else 1)


def test_runner_uses_committed_view_not_later_editor_mutation(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path, required_checks=CHECKS)
    finalizer = CandidateFinalizer(inputs)
    receipt = finalize(finalizer, view, capture, decision)
    (Path(view.directory) / "greeting.py").write_text("different mutable editor bytes")
    runner = SimulatedRunner()
    result = run_candidate_checks(finalizer, view, capture, decision, receipt,
                                  directory=tmp_path / "tested", checks=CHECKS, runner=runner)
    assert len(runner.seen) == 2
    assert all(item[0] == receipt.commit_id and item[2] == UPDATED_IMPLEMENTATION.encode() for item in runner.seen)
    assert not result.tests_passed  # Simulated success is not real test acceptance.
    assert inputs.store.list_reviews(view.task_id) == []
    assert inputs.store.list_actions(view.task_id) == []
    assert inputs.store.get_task(view.task_id)["state"] == "DRAFT"


def test_simulated_independent_failure_cannot_be_overridden_by_editable_success(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path, required_checks=CHECKS)
    finalizer = CandidateFinalizer(inputs)
    receipt = finalize(finalizer, view, capture, decision)
    result = run_candidate_checks(finalizer, view, capture, decision, receipt,
                                  directory=tmp_path / "tested", checks=CHECKS,
                                  runner=SimulatedRunner(independent_pass=False))
    assert [item.status for item in result.observations] == ["passed", "failed"]
    assert not result.tests_passed
    assert inputs.store.list_reviews(view.task_id) == []
    assert inputs.store.list_actions(view.task_id) == []


def test_missing_contained_runner_is_explicitly_not_run(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path, required_checks=CHECKS)
    finalizer = CandidateFinalizer(inputs)
    receipt = finalize(finalizer, view, capture, decision)
    result = run_candidate_checks(finalizer, view, capture, decision, receipt,
                                  directory=tmp_path / "tested", checks=CHECKS, runner=None)
    assert all(item.mode == "not_run" and item.status == "not_run" for item in result.observations)
    assert not result.tests_passed
    assert not (inputs.authority / "candidate-tests").exists()


def test_runner_returning_evidence_for_another_candidate_is_rejected(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path, required_checks=CHECKS)
    finalizer = CandidateFinalizer(inputs)
    receipt = finalize(finalizer, view, capture, decision)

    class WrongCandidate(SimulatedRunner):
        def run(self, view, check):
            return replace(super().run(view, check), candidate_sha="f" * 40)

    with pytest.raises(CandidateError, match="test_identity_mismatch"):
        run_candidate_checks(finalizer, view, capture, decision, receipt,
                             directory=tmp_path / "tested", checks=CHECKS, runner=WrongCandidate())


def test_independent_acceptance_check_cannot_be_omitted(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path, required_checks=CHECKS)
    finalizer = CandidateFinalizer(inputs)
    receipt = finalize(finalizer, view, capture, decision)
    with pytest.raises(CandidateError, match="independent_checks_required"):
        run_candidate_checks(finalizer, view, capture, decision, receipt,
                             directory=tmp_path / "tested", checks=CHECKS[:1], runner=SimulatedRunner())


def test_missing_qualification_does_not_launch_sandbox_or_model(tmp_path, monkeypatch):
    from execution.candidate_contained import QualifiedFixtureRunner
    _, inputs, view, capture, decision = admitted(tmp_path, required_checks=CHECKS)
    finalizer = CandidateFinalizer(inputs)
    receipt = finalize(finalizer, view, capture, decision)
    runner = QualifiedFixtureRunner(inputs, qualification_path=tmp_path / "missing.json",
                                    binary=Path("/missing/codex"), launcher=Path("/missing/codex"))

    def forbidden(*args, **kwargs):
        raise AssertionError("no process is authorized without matching qualification")

    monkeypatch.setattr("execution.candidate_contained.subprocess.run", forbidden)
    # Git object verification uses subprocess too; test the runner directly with a
    # view reconstructed from known committed files, not run_candidate_checks here.
    from execution.candidate_checks import CandidateTestView
    test_view = CandidateTestView(view.operation_id, view.project_id, view.repository,
                                  receipt.commit_id, view.sha256, view.read_scope,
                                  str(tmp_path / "unused-test-view"), capture.files, view.omissions)
    result = runner.run(test_view, CHECKS[0])
    assert result.mode == "not_run"
    assert result.reason == "applicable_qualification_unavailable"
    assert not (inputs.authority / "candidate-tests").exists()


def test_substituting_different_test_program_cannot_satisfy_the_task(tmp_path):
    _, inputs, view, capture, decision = admitted(tmp_path, required_checks=CHECKS)
    finalizer = CandidateFinalizer(inputs)
    receipt = finalize(finalizer, view, capture, decision)
    substituted = (replace(CHECKS[0], source="pass"), CHECKS[1])
    with pytest.raises(CandidateError, match="test_plan_task_mismatch"):
        run_candidate_checks(finalizer, view, capture, decision, receipt,
                             directory=tmp_path / "tested", checks=substituted, runner=SimulatedRunner())


def test_complete_demo_defaults_to_real_commit_with_tests_explicitly_not_run(tmp_path):
    from execution.candidate_demo import run_candidate_demo
    summary = run_candidate_demo(tmp_path / "demo")
    assert summary["objects_verified"] is True
    assert summary["candidate_commit_id"] != summary["base_sha"]
    assert summary["main_sha"] == summary["control_head_sha"] == summary["base_sha"]
    assert summary["tests_passed"] is False
    assert all(item["status"] == "not_run" for item in summary["test_dispositions"])
    assert summary["task_state"] == "DRAFT" and summary["review_records"] == 0
