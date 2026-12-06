"""Where a review report goes, and where recovery reads it (independent review of the T3 review-step fix).

1. Repository contents must not be able to occupy the review report destination. The candidate's tree is the review
   checkout, so a repository can track a file, a directory or a symlink at any fixed name, ``.orchid/worker-output.json``
   included: a tracked directory there made the T3 review fail (``EISDIR``), a tracked file was overwritten, and an in-tree
   symlink alias was written through. Each review dispatch now reserves a fresh supervisor-created directory.
2. A review in flight across an upgrade must recover: recovery reads the report path bound to the original invocation
   instead of recomputing it, so a result saved under an earlier version's path (the ticket's ``required_report``) is
   consumed, not refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import asyncio

import pytest

from contracts import CancellationToken, ProviderRequest, WorkerInput
from execution.process import LocalProcessRunner
from policy import PolicyStore
from providers import AdapterStatus, DeterministicMockProvider
from providers.t3_adapter import T3ThreadAdapter
from providers.t3_approvals import policy_authorizer_factory
from state import StateStore
from supervisor import TruthSliceSupervisor
from supervisor.demo import create_demo_fixture
from supervisor.review_report import ReviewReportDestinationError, reserve_review_report
from tests.providers.t3_fake import FakeT3Server
from tests.providers.test_t3_thread import INSTANCE, config, demo_policy, descriptor

OLD_DESTINATION = ".orchid/worker-output.json"
TICKET_REPORT = "var/reports/TS-0001.json"


class Crash(Exception):
    """The supervisor process dies here."""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def fixture_tracking(tmp_path: Path, kind: str | None):
    """The demo fixture whose base commit tracks ``kind`` at the old review report destination (or at ``.orchid``)."""

    fixture = create_demo_fixture(tmp_path / "fixture")
    fixture.ticket["required_report"] = {"schema": "worker_output/v1", "relative_path": TICKET_REPORT}
    if kind is None:
        return fixture
    repo = fixture.repo
    git(repo, "switch", "main")
    orchid = repo / ".orchid"
    if kind == "orchid_file":
        orchid.write_text("tracked file at .orchid\n", encoding="utf-8")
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


def assert_tracked_entry_untouched(worktree: Path, kind: str) -> None:
    target = worktree / OLD_DESTINATION
    if kind == "file":
        assert target.is_file() and not target.is_symlink() and target.read_text() == "tracked file\n"
    elif kind == "directory":
        assert target.is_dir() and [p.name for p in target.iterdir()] == ["keep.txt"]
        assert (target / "keep.txt").read_text() == "tracked directory\n"
    elif kind == "symlink":
        assert target.is_symlink() and os.readlink(target) == "settings.json"
    assert (worktree / ".orchid" / "settings.json").read_text() == '{"tracked": true}\n'


def implementer(plan, runner):
    """The fake T3 implementer (``test_t3_thread.demo_worker``) with its scratch report beside, not at, the old
    destination, which this repository tracks."""

    async def script(thread, message):
        text = message["text"]
        authority = json.loads(text[text.index("{"): text.index("\n\nRules:")])
        worktree = Path(authority["worktree_path"])
        worker = WorkerInput(
            execution_id=authority["execution_id"], task=authority["immutable_ticket"], repository_path=worktree,
            worktree_path=worktree, context_packet={"mock_plan": plan}, permitted_tools=("filesystem.write",),
            timeout_seconds=60, maximum_attempts=1, role=authority["worker_role"], input_sha=authority["input_sha"],
        )
        scratch = worktree / ".orchid" / "implementer-scratch.json"
        await thread.run_started()
        await thread.ask("req-1", "command", command=" ".join(plan["commands"][0]["command"][:3]))
        assert await thread.wait_decision("req-1") == "accept"
        outcome = await asyncio.to_thread(
            DeterministicMockProvider(plan=plan, process_runner=runner).invoke_raw,
            ProviderRequest("i", worker, "mock", output_path=scratch), CancellationToken(),
        )
        assert outcome.adapter_status is AdapterStatus.COMPLETED
        await thread.finish(json.loads(scratch.read_text()))

    return script


def review_worktree(supervisor: TruthSliceSupervisor, task_id: str = "TS-0001") -> Path:
    [record] = [w for w in supervisor.store.list_worktrees(task_id) if w["role"] == "review"]
    return Path(record["path"])


def the_review_report(worktree: Path) -> dict:
    [report] = (worktree / ".orchid").glob("report-*/worker-output.json")
    return json.loads(report.read_text())


# -- 1: the destination cannot collide with checkout contents ------------------------------------------------------------


@pytest.mark.parametrize("kind", ["file", "directory", "symlink"])
def test_a_t3_review_succeeds_when_the_repository_tracks_an_entry_at_the_old_destination(tmp_path, kind):
    fixture = fixture_tracking(tmp_path, kind)
    store = StateStore(fixture.database)
    PolicyStore(store).set("truth-slice-demo", demo_policy(fixture), actor="owner", reason="test")
    implement = implementer(fixture.worker_plan, LocalProcessRunner(tmp_path / "logs"))
    seen: dict = {}

    async def script(thread, message):
        text = message["text"]
        authority = json.loads(text[text.index("{"): text.index("\n\nRules:")])
        if authority["worker_role"] != "review":
            return await implement(thread, message)
        seen["worktree"] = Path(authority["worktree_path"])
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
        outcome = fixture.configured_supervisor(adapter_factory=factory).run(fixture.ticket)
    assert outcome.state == "DONE", outcome.reason
    assert_tracked_entry_untouched(seen["worktree"], kind)
    assert the_review_report(seen["worktree"])["role"] == "review"


@pytest.mark.parametrize("kind", ["file", "directory", "symlink"])
@pytest.mark.parametrize("route", ["configured", "legacy"])
def test_every_dispatch_path_writes_the_review_report_beside_not_over_the_tracked_entry(tmp_path, kind, route):
    fixture = fixture_tracking(tmp_path, kind)
    supervisor = fixture.supervisor() if route == "configured" else fixture.legacy_supervisor()
    outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "DONE", outcome.reason
    worktree = review_worktree(supervisor)
    assert_tracked_entry_untouched(worktree, kind)
    report = the_review_report(worktree)
    assert report["role"] == "review" and report["status"] == "completed"
    # the persisted result and the invocation agree on the reserved destination
    results = [a for a in supervisor.store.list_artifacts("TS-0001") if a["kind"] == "execution_result" and a["stage"] == "review"]
    persisted = json.loads(Path(results[-1]["path"]).read_text())["worker_report"]["path"]
    assert Path(persisted).parent.parent == (worktree / ".orchid").resolve() and Path(persisted).name == "worker-output.json"


def test_a_repository_that_tracks_a_file_at_orchid_blocks_the_review_with_a_named_reason(tmp_path):
    fixture = fixture_tracking(tmp_path, "orchid_file")
    supervisor = fixture.supervisor()
    outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "BLOCKED"
    assert outcome.reason == "review_report_destination_unavailable"
    worktree = review_worktree(supervisor)
    assert (worktree / ".orchid").read_text() == "tracked file at .orchid\n"
    assert not [a for a in supervisor.store.list_artifacts("TS-0001") if a["kind"] == "provider_invocation" and a["stage"] == "review"]


def test_reservation_refuses_an_orchid_symlink_alias_and_never_reuses_a_directory(tmp_path):
    worktree = tmp_path / "wt"
    (worktree / "src").mkdir(parents=True)
    (worktree / ".orchid").symlink_to("src")  # an in-tree alias of a read-only part of the checkout
    with pytest.raises(ReviewReportDestinationError):
        reserve_review_report(worktree)
    assert not any((worktree / "src").iterdir())
    (worktree / ".orchid").unlink()
    (worktree / ".orchid").mkdir()
    paths = {reserve_review_report(worktree) for _ in range(3)}
    assert len({path.parent for path in paths}) == 3 and not any(path.exists() for path in paths)


# -- 2: an in-flight review recovers across the upgrade ------------------------------------------------------------------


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

    def build():
        return fixture.supervisor(review_plan=failing) if route == "configured" else fixture.legacy_supervisor(review_plan=failing)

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
        first = build()
        with pytest.raises(Crash):
            first.run(fixture.ticket)
    old = rebind_to_old_destination(fixture, first)

    # The upgraded process recovers the persisted result where it was bound, instead of refusing it.
    second = build()
    outcome = second.run(fixture.ticket)
    assert outcome.state in {"BLOCKED", "ESCALATED", "RETRYABLE", "READY"}, outcome
    # the failed review was consumed (no review succeeded, nothing was written at the old path)
    executions = [e for e in second.store.list_executions("TS-0001") if e["role"] == "review"]
    assert executions and all(e["status"] != "succeeded" for e in executions)
    assert not old.exists()
