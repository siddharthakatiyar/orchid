"""Where a review report goes, and where recovery reads it (independent reviews of the T3 review-step fix).

1. Nothing in the reviewed checkout is a safe report destination: the repository can track a file, a directory or a
   symlink at any name, ``.orchid`` included (possibly pointing at a real directory outside the checkout), and a reviewer
   that can run commands could swap a directory on the path during the write. A review report now goes to a fresh private
   directory under the supervisor's artifact root, outside every worktree, and is written without following a symlink.
2. A tracked ``.orchid`` (file or outward symlink) never crashes or strands dispatch, restart or configured recovery: no
   review request resolves anything through the checkout.
3. A review in flight across an upgrade still recovers: a result saved under an earlier version's path (the ticket's
   ``required_report`` in the checkout) is consumed where its invocation was bound, not refused.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from contracts import CancellationToken, ContractValidationError, ProviderRequest, WorkerInput
from contracts.review_report import (
    ReviewReportDestinationError,
    reserve_review_report,
    unreserved_review_report_path,
    write_review_report,
)
from execution.process import LocalProcessRunner
from policy import PolicyStore
from providers import AdapterStatus, DeterministicMockProvider
from providers.t3_adapter import T3ThreadAdapter
from providers.t3_approvals import policy_authorizer_factory
from state import StateStore
from supervisor import TruthSliceSupervisor
from supervisor.demo import create_demo_fixture
from tests.providers.t3_fake import FakeT3Server
from tests.providers.test_t3_thread import INSTANCE, adapter_for, config, demo_policy, descriptor

OLD_DESTINATION = ".orchid/worker-output.json"
TICKET_REPORT = "var/reports/TS-0001.json"
SENTINEL = "outside the checkout\n"


class Crash(Exception):
    """The supervisor process dies here."""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def fixture_tracking(tmp_path: Path, kind: str | None):
    """The demo fixture whose base commit tracks ``kind`` at the old review report destination or at ``.orchid``.

    ``orchid_outward`` tracks ``.orchid`` as a symlink to a real directory outside the checkout (``tmp_path/outside``)."""

    fixture = create_demo_fixture(tmp_path / "fixture")
    fixture.ticket["required_report"] = {"schema": "worker_output/v1", "relative_path": TICKET_REPORT}
    if kind is None:
        return fixture
    repo = fixture.repo
    git(repo, "switch", "main")
    orchid = repo / ".orchid"
    if kind == "orchid_file":
        orchid.write_text("tracked file at .orchid\n", encoding="utf-8")
    elif kind == "orchid_outward":
        outside = outside_directory(tmp_path)
        outside.mkdir()
        (outside / "sentinel.txt").write_text(SENTINEL, encoding="utf-8")
        orchid.symlink_to(outside)
    else:
        orchid.mkdir()
        (orchid / "settings.json").write_text('{"tracked": true}\n', encoding="utf-8")
        target = repo / OLD_DESTINATION
        if kind == "file":
            target.write_text("tracked file\n", encoding="utf-8")
        elif kind == "directory":
            target.mkdir()
            (target / "keep.txt").write_text("tracked directory\n", encoding="utf-8")
        elif kind == "symlink":
            target.symlink_to("settings.json")  # an in-tree alias of another tracked file
    git(repo, "add", "-f", ".orchid")
    git(repo, "commit", "-m", f"Track a {kind} at the review report destination")
    fixture.ticket["base_sha"] = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-C", "fixture-control")
    return fixture


def outside_directory(tmp_path: Path) -> Path:
    return tmp_path / "outside"


def assert_outside_untouched(tmp_path: Path) -> None:
    outside = outside_directory(tmp_path)
    assert [p.name for p in outside.iterdir()] == ["sentinel.txt"]
    assert (outside / "sentinel.txt").read_text() == SENTINEL


def assert_tracked_entry_untouched(worktree: Path, kind: str) -> None:
    if kind == "orchid_file":
        assert (worktree / ".orchid").read_text() == "tracked file at .orchid\n"
        return
    if kind == "orchid_outward":
        assert (worktree / ".orchid").is_symlink()
        return
    target = worktree / OLD_DESTINATION
    if kind == "file":
        assert target.is_file() and not target.is_symlink() and target.read_text() == "tracked file\n"
    elif kind == "directory":
        assert target.is_dir() and [p.name for p in target.iterdir()] == ["keep.txt"]
        assert (target / "keep.txt").read_text() == "tracked directory\n"
    elif kind == "symlink":
        assert target.is_symlink() and os.readlink(target) == "settings.json"
    assert sorted(p.name for p in (worktree / ".orchid").iterdir()) == sorted(
        ["settings.json", "worker-output.json"]
    )


def implementer(plan, runner, scratch_dir: Path):
    """The fake T3 implementer (``test_t3_thread.demo_worker``) with its scratch report outside the checkout, which tracks
    entries at ``.orchid``."""

    async def script(thread, message):
        text = message["text"]
        authority = json.loads(text[text.index("{"): text.index("\n\nRules:")])
        worktree = Path(authority["worktree_path"])
        worker = WorkerInput(
            execution_id=authority["execution_id"], task=authority["immutable_ticket"], repository_path=worktree,
            worktree_path=worktree, context_packet={"mock_plan": plan}, permitted_tools=("filesystem.write",),
            timeout_seconds=60, maximum_attempts=1, role=authority["worker_role"], input_sha=authority["input_sha"],
        )
        scratch = worktree / "implementer-scratch.json"
        await thread.run_started()
        await thread.ask("req-1", "command", command=" ".join(plan["commands"][0]["command"][:3]))
        assert await thread.wait_decision("req-1") == "accept"
        outcome = await asyncio.to_thread(
            DeterministicMockProvider(plan=plan, process_runner=runner).invoke_raw,
            ProviderRequest("i", worker, "mock", output_path=scratch), CancellationToken(),
        )
        assert outcome.adapter_status is AdapterStatus.COMPLETED
        report = json.loads(scratch.read_text())
        shutil.move(scratch, scratch_dir / f"{authority['execution_id']}.json")
        await thread.finish(report)

    return script


def review_worktree(supervisor: TruthSliceSupervisor, task_id: str = "TS-0001") -> Path:
    [record] = [w for w in supervisor.store.list_worktrees(task_id) if w["role"] == "review"][-1:]
    return Path(record["path"])


def supervisor_reports(supervisor: TruthSliceSupervisor) -> list[Path]:
    return sorted((supervisor.artifact_root / "review-reports").glob("orchid-review-*/worker-output.json"))


def review_results(supervisor: TruthSliceSupervisor) -> list[dict]:
    return [
        json.loads(Path(a["path"]).read_text())
        for a in supervisor.store.list_artifacts("TS-0001")
        if a["kind"] == "execution_result" and a["stage"] == "review"
    ]


def build(fixture, route: str, **options) -> TruthSliceSupervisor:
    return fixture.supervisor(**options) if route == "configured" else fixture.legacy_supervisor(**options)


# -- 1: the destination is outside the checkout ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["file", "directory", "symlink", "orchid_outward"])
def test_a_t3_review_writes_its_report_to_the_supervisor_area_whatever_the_checkout_tracks(tmp_path, kind):
    fixture = fixture_tracking(tmp_path, kind)
    store = StateStore(fixture.database)
    PolicyStore(store).set("truth-slice-demo", demo_policy(fixture), actor="owner", reason="test")
    scratch = tmp_path / "implementer-reports"
    scratch.mkdir()
    implement = implementer(fixture.worker_plan, LocalProcessRunner(tmp_path / "logs"), scratch)
    seen: dict = {}

    async def script(thread, message):
        text = message["text"]
        authority = json.loads(text[text.index("{"): text.index("\n\nRules:")])
        if authority["worker_role"] != "review":
            return await implement(thread, message)
        seen["worktree"] = Path(authority["worktree_path"])
        seen["prompt"] = text
        await thread.run_started()
        await thread.finish({
            "contract_version": "1", "schema": "worker_output/v1", "execution_id": authority["execution_id"],
            "task_id": authority["task_id"], "role": "review", "status": "completed", "summary": "no blocking findings",
            "input_sha": authority["input_sha"], "head_sha": authority["candidate_sha"], "commit_shas": [],
            "changed_files": [], "requirements_addressed": [], "tests_claimed": [], "findings": [], "blockers": [],
            "open_questions": [],
        })

    def factory(identity, plan):
        cfg = config(
            server, tmp_path, project_id="proj-1",
            instances=(descriptor(provider_family=identity.independence_group, models=(identity.native_model_id,)),),
        )
        return T3ThreadAdapter(
            selected_target=identity, config=cfg, instance_id=INSTANCE,
            authorizer=policy_authorizer_factory(
                store, "truth-slice-demo", engine_alias=identity.engine_alias, provider_alias=identity.provider_alias
            ),
        )

    with FakeT3Server(script) as server:
        supervisor = fixture.configured_supervisor(adapter_factory=factory)
        outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "DONE", outcome.reason
    assert_tracked_entry_untouched(seen["worktree"], kind)
    if kind == "orchid_outward":
        assert_outside_untouched(tmp_path)
    [report] = supervisor_reports(supervisor)
    assert json.loads(report.read_text())["role"] == "review"
    assert seen["worktree"].resolve() not in report.parents
    assert str(supervisor.artifact_root) not in seen["prompt"]  # the destination is never named to the worker


@pytest.mark.parametrize("kind", ["file", "directory", "symlink", "orchid_file", "orchid_outward"])
@pytest.mark.parametrize("route", ["configured", "legacy"])
def test_every_dispatch_path_writes_the_review_report_outside_the_checkout(tmp_path, kind, route):
    fixture = fixture_tracking(tmp_path, kind)
    supervisor = build(fixture, route)
    outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "DONE", outcome.reason
    worktree = review_worktree(supervisor)
    assert_tracked_entry_untouched(worktree, kind)
    if kind == "orchid_outward":
        assert_outside_untouched(tmp_path)
    [report] = supervisor_reports(supervisor)
    payload = json.loads(report.read_text())
    assert payload["role"] == "review" and payload["status"] == "completed"
    assert stat.S_IMODE(report.parent.stat().st_mode) == 0o700
    # the persisted result and the invocation agree on the reserved destination
    assert review_results(supervisor)[-1]["worker_report"]["path"] == str(report)


# -- 2: a tracked outward ``.orchid`` symlink never strands restart or recovery --------------------------------------------


def test_legacy_restart_after_a_review_invocation_with_an_outward_orchid_symlink_recovers(tmp_path, monkeypatch):
    fixture = fixture_tracking(tmp_path, "orchid_outward")
    first = fixture.legacy_supervisor()
    original = first.gateway.invoke

    def invoke_then_crash(request, token):
        if request.worker.role == "review":
            raise Crash()
        return original(request, token)

    monkeypatch.setattr(first.gateway, "invoke", invoke_then_crash)
    with pytest.raises(Crash):
        first.run(fixture.ticket)
    assert [a for a in first.store.list_artifacts("TS-0001") if a["kind"] == "provider_invocation" and a["stage"] == "review"]

    second = fixture.legacy_supervisor()
    outcome = second.run(fixture.ticket)
    assert outcome.state in {"DONE", "BLOCKED", "ESCALATED", "RETRYABLE", "READY"}, outcome
    # the interrupted invocation was resolved (no exception) and recorded a placeholder or reserved path, never the checkout
    [result, *_] = review_results(second)
    assert result["status"] == "provider_failed"
    assert "/review-reports/orchid-review-" in result["worker_report"]["path"]
    assert_outside_untouched(tmp_path)


def test_configured_recovery_of_a_review_snapshot_without_an_invocation_survives_an_outward_orchid(tmp_path, monkeypatch):
    fixture = fixture_tracking(tmp_path, "orchid_outward")
    with monkeypatch.context() as patch:
        original = TruthSliceSupervisor._policy_gate_provider_call

        def crash_after_preparation(self, task, prepared, role, continuation):
            if role == "review":
                raise Crash()  # the snapshot is persisted; no invocation is
            return original(self, task, prepared, role, continuation)

        patch.setattr(TruthSliceSupervisor, "_policy_gate_provider_call", crash_after_preparation)
        first = fixture.supervisor()
        with pytest.raises(Crash):
            first.run(fixture.ticket)
    kinds = {a["kind"] for a in first.store.list_artifacts("TS-0001") if a["stage"] == "review"}
    assert "provider_invocation" not in kinds

    second = fixture.supervisor()
    outcome = second.run(fixture.ticket)
    assert outcome.state in {"DONE", "BLOCKED", "ESCALATED", "RETRYABLE", "READY"}, outcome
    [interrupted, *_] = review_results(second)
    assert interrupted["status"] == "provider_failed"
    assert "/review-reports/orchid-review-" in interrupted["worker_report"]["path"]
    assert_outside_untouched(tmp_path)


# -- the write itself cannot be redirected --------------------------------------------------------------------------------


def private_root(tmp_path: Path) -> Path:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(mode=0o700)
    return artifacts / "review-reports"


@pytest.mark.parametrize("swapped", ["report directory", "report root"])
def test_a_directory_swapped_for_a_symlink_after_the_request_was_built_cannot_redirect_the_t3_write(tmp_path, swapped):
    worktree = tmp_path / "review-wt"
    (worktree / ".orchid").mkdir(parents=True)
    path = reserve_review_report(private_root(tmp_path))
    worker = WorkerInput(
        execution_id="review-race", task={"contract_version": "1", "task_id": "T-RACE"}, repository_path=worktree,
        worktree_path=worktree, context_packet={}, permitted_tools=(), timeout_seconds=30.0, maximum_attempts=1,
        role="review", input_sha="b" * 40, candidate_sha="b" * 40,
    )
    request = ProviderRequest("invoke-race", worker, "t3-codex", output_path=path)
    # an attacker replaces a directory on the path with a symlink into the checkout (its writable ``.orchid``)
    target = worktree / ".orchid"
    victim = path.parent if swapped == "report directory" else path.parent.parent
    shutil.rmtree(victim)
    victim.symlink_to(target)
    if swapped == "report root":
        (target / path.parent.name).mkdir(mode=0o700)

    async def script(thread, _message):
        await thread.run_started()
        await thread.finish({
            "contract_version": "1", "schema": "worker_output/v1", "execution_id": "review-race", "task_id": "T-RACE",
            "role": "review", "status": "completed", "summary": "ok", "input_sha": "b" * 40, "head_sha": "b" * 40,
            "commit_shas": [], "changed_files": [], "requirements_addressed": [], "tests_claimed": [], "findings": [],
            "blockers": [], "open_questions": [],
        })

    with FakeT3Server(script) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "t3_output_unwritable"
    assert not list(target.rglob("worker-output.json"))


def test_the_review_writer_refuses_a_shared_or_symlinked_directory_and_never_overwrites(tmp_path):
    root = private_root(tmp_path)
    path = reserve_review_report(root)
    write_review_report(path, b"{}\n")
    with pytest.raises(FileExistsError):
        write_review_report(path, b"overwrite\n")
    assert path.read_bytes() == b"{}\n"
    other = reserve_review_report(root)
    other.parent.chmod(0o750)  # no longer private
    with pytest.raises(ValueError):
        write_review_report(other, b"{}\n")
    assert not other.exists()


def test_reservation_refuses_a_symlinked_or_shared_root_and_never_reuses_a_directory(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(mode=0o700)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (artifacts / "review-reports").symlink_to(elsewhere)
    with pytest.raises(ReviewReportDestinationError):
        reserve_review_report(artifacts / "review-reports")
    assert not any(elsewhere.iterdir())
    (artifacts / "review-reports").unlink()
    (artifacts / "review-reports").mkdir(mode=0o755)
    with pytest.raises(ReviewReportDestinationError):
        reserve_review_report(artifacts / "review-reports")
    (artifacts / "review-reports").chmod(0o700)
    paths = {reserve_review_report(artifacts / "review-reports") for _ in range(3)}
    assert len({path.parent for path in paths}) == 3 and not any(path.exists() for path in paths)


def test_the_request_contract_accepts_only_a_supervisor_review_path_outside_the_worktree(tmp_path):
    worktree = tmp_path / "wt"
    worktree.mkdir()
    root = private_root(tmp_path)

    def worker(role: str) -> WorkerInput:
        return WorkerInput(
            execution_id=f"e-{role}", task={"contract_version": "1", "task_id": "T-C"}, repository_path=worktree,
            worktree_path=worktree, context_packet={}, permitted_tools=(), timeout_seconds=1.0, maximum_attempts=1,
            role=role, input_sha="a" * 40, candidate_sha="a" * 40 if role == "review" else None,
        )

    reserved = reserve_review_report(root)
    assert ProviderRequest("i", worker("review"), "p", output_path=reserved).output_path == reserved
    placeholder = unreserved_review_report_path(root)  # never created: valid by shape
    assert ProviderRequest("i", worker("review"), "p", output_path=placeholder).output_path == placeholder
    for role in ("implement", "revise"):
        with pytest.raises(ContractValidationError, match="inside the assigned worktree"):
            ProviderRequest("i", worker(role), "p", output_path=reserved)
    for bad in (tmp_path / "worker-output.json", root / "not-a-report-dir" / "worker-output.json",
                reserved.parent / "other.json"):
        with pytest.raises(ContractValidationError, match="supervisor-owned"):
            ProviderRequest("i", worker("review"), "p", output_path=bad)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / "artifacts")
    with pytest.raises(ContractValidationError, match="supervisor-owned"):
        ProviderRequest("i", worker("review"), "p", output_path=alias / "review-reports" / reserved.parent.name / reserved.name)


def test_native_codex_never_writes_a_review_report_into_the_checkout(tmp_path):
    """Native Codex (qualification-bound) still requires its output inside the worktree, so a review sent to the
    supervisor area fails closed before launch instead of writing anywhere."""

    from tests.providers.test_codex_cli import _adapter

    workspace = tmp_path / "ws"
    workspace.mkdir()
    adapter, request, environment, capture, _ = _adapter(workspace, role="review")
    reserved = reserve_review_report(private_root(tmp_path))
    raw = adapter.invoke_raw_with_environment(replace(request, output_path=reserved), CancellationToken(), environment)
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED and raw.safe_error_code == "codex_output_path_escape"
    assert not capture.exists()  # no process was started
    assert not reserved.exists() and not (workspace / ".orchid").exists()


# -- 3: an in-flight review recovers across the upgrade ------------------------------------------------------------------


def rebind_to_old_destination(fixture, supervisor: TruthSliceSupervisor) -> Path:
    """Rewrite the persisted review invocation and result as an earlier version wrote them: both name the ticket's report
    path in the review checkout (where no file exists: the failed reviewer wrote none)."""

    old = review_worktree(supervisor) / TICKET_REPORT
    artifacts = [a for a in supervisor.store.list_artifacts("TS-0001") if a["stage"] == "review"
                 and a["kind"] in {"provider_invocation", "execution_result"}]
    assert {a["kind"] for a in artifacts} == {"provider_invocation", "execution_result"}
    with sqlite3.connect(fixture.database) as connection:
        for artifact in artifacts:
            path = Path(artifact["path"])
            payload = json.loads(path.read_text())
            if artifact["kind"] == "provider_invocation":
                payload["output_path"] = str(old)
            else:
                assert payload["status"] != "succeeded" and payload["worker_report"]["sha256"] is None
                payload["worker_report"]["path"] = str(old)
            content = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()
            path.chmod(0o600)
            path.write_bytes(content)
            connection.execute("UPDATE supervisor_artifacts SET sha256 = ? WHERE id = ?",
                               (hashlib.sha256(content).hexdigest(), artifact["id"]))
    return old


@pytest.mark.parametrize("route", ["configured", "legacy"])
def test_a_failed_review_persisted_under_the_old_ticket_path_recovers_after_the_upgrade(tmp_path, monkeypatch, route):
    fixture = fixture_tracking(tmp_path, None)
    failing = {"outcome": "FAILED", "failure_reason": "mocked_failure"}

    # The pre-upgrade process persists the failed review's result and dies before acting on it.
    with monkeypatch.context() as patch:
        if route == "configured":
            original = TruthSliceSupervisor._persist_configured_result

            def persist_then_crash(self, task, **options):
                persisted = original(self, task, **options)
                if options["request"].worker.role == "review":
                    raise Crash()
                return persisted

            patch.setattr(TruthSliceSupervisor, "_persist_configured_result", persist_then_crash)
        else:
            def crash(self, task, **options):
                raise Crash()

            patch.setattr(TruthSliceSupervisor, "_retry_or_block", crash)
        first = build(fixture, route, review_plan=failing)
        with pytest.raises(Crash):
            first.run(fixture.ticket)
    old = rebind_to_old_destination(fixture, first)

    # The upgraded process recovers the persisted result where it was bound, instead of refusing it.
    second = build(fixture, route, review_plan=failing)
    outcome = second.run(fixture.ticket)
    assert outcome.state in {"BLOCKED", "ESCALATED", "RETRYABLE", "READY"}, outcome
    # the failed review was consumed (no review succeeded, nothing was written at the old path)
    executions = [e for e in second.store.list_executions("TS-0001") if e["role"] == "review"]
    assert executions and all(e["status"] != "succeeded" for e in executions)
    assert not old.exists()


@pytest.mark.parametrize("route", ["configured", "legacy"])
def test_an_approved_review_persisted_under_the_old_ticket_path_recovers_after_the_upgrade(tmp_path, monkeypatch, route):
    """A pre-upgrade review that succeeded and wrote its report at the ticket's path in the checkout is read from there."""

    fixture = fixture_tracking(tmp_path, None)
    with monkeypatch.context() as patch:
        if route == "configured":
            original = TruthSliceSupervisor._persist_configured_result

            def persist_then_crash(self, task, **options):
                persisted = original(self, task, **options)
                if options["request"].worker.role == "review":
                    raise Crash()
                return persisted

            patch.setattr(TruthSliceSupervisor, "_persist_configured_result", persist_then_crash)
        else:
            original_invoke = TruthSliceSupervisor._invoke_or_recover

            def invoke_then_crash(self, task, **options):
                result = original_invoke(self, task, **options)
                if options["request"].worker.role == "review":
                    raise Crash()
                return result

            patch.setattr(TruthSliceSupervisor, "_invoke_or_recover", invoke_then_crash)
        first = build(fixture, route)
        with pytest.raises(Crash):
            first.run(fixture.ticket)
    # move the report to where an earlier version wrote it, and rebind the persisted records to it
    [reserved] = supervisor_reports(first)
    worktree = review_worktree(first)
    old = worktree / TICKET_REPORT
    os.chmod(worktree, 0o700)
    old.parent.mkdir(parents=True)
    shutil.move(reserved, old)
    artifacts = [a for a in first.store.list_artifacts("TS-0001") if a["stage"] == "review"
                 and a["kind"] in {"provider_invocation", "execution_result"}]
    with sqlite3.connect(fixture.database) as connection:
        for artifact in artifacts:
            path = Path(artifact["path"])
            payload = json.loads(path.read_text())
            if artifact["kind"] == "provider_invocation":
                payload["output_path"] = str(old)
            else:
                assert payload["status"] == "succeeded"
                payload["worker_report"]["path"] = str(old.resolve())
            content = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()
            path.chmod(0o600)
            path.write_bytes(content)
            connection.execute("UPDATE supervisor_artifacts SET sha256 = ? WHERE id = ?",
                               (hashlib.sha256(content).hexdigest(), artifact["id"]))

    second = build(fixture, route)
    outcome = second.run(fixture.ticket)
    assert outcome.state == "DONE", outcome
    assert supervisor_reports(second) == []  # nothing was re-dispatched
