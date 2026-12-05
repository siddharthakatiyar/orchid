"""Policy-driven ContextOS wiring, the artifact/cost events, and the bounded flaky-test rerun (roadmap Phase 2)."""

from __future__ import annotations

import json
import shlex
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from orchidctl import service
from supervisor.contextos_provider import ContextOSProvider
from supervisor.demo import create_demo_fixture
from tests.orchidctl.conftest import assert_valid

PROJECT = "truth-slice-demo"


def _policy(fixture: Any, **extra: Any) -> dict[str, Any]:
    return {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "allowed_commands": ["git status"],
        "test_commands": [shlex.join(fixture.ticket["required_tests"][0]["command"])],
        "max_runtime_seconds": 1800, **extra,
    }


def _ctx(fixture: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(service.ROOT_ENV, str(tmp_path / "home"))
    return service.open_context(tmp_path / "home", db=fixture.database)


def _build(ctx: Any, fixture: Any):
    return service.build_supervisor(
        ctx, PROJECT, fixture.repo, artifact_root=fixture.artifacts, implementation_plan=fixture.worker_plan,
        review_plan=fixture.review_plan, provider_timeout_seconds=5,
    )


# --- 1. ContextOSProvider wiring -------------------------------------------------------------------------------


def test_no_policy_or_disabled_policy_builds_no_provider(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    assert service.context_provider_for(ctx, PROJECT) is None
    assert _build(ctx, fixture).context_builder.provider is None
    service.policy_set(ctx, PROJECT, _policy(fixture, context_provider={"enabled": False}))
    assert service.context_provider_for(ctx, PROJECT) is None


def test_enabled_policy_reaches_the_supervisor_and_takes_effect_on_the_next_build(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    absent = str(tmp_path / "absent-contextos")
    service.policy_set(ctx, PROJECT, _policy(fixture, context_provider={"enabled": True, "binary": absent, "project": "p"}))
    supervisor = _build(ctx, fixture)
    provider = supervisor.context_builder.provider
    assert isinstance(provider, ContextOSProvider) and provider.settings.binary == absent
    # fail closed: no binary -> the task still reaches DONE and the diagnostic is recorded
    assert supervisor.run(fixture.ticket).state == "DONE"
    kinds = [a["kind"] for a in ctx.store.list_artifacts(fixture.ticket["task_id"])]
    assert kinds.count("context_provider") == 1
    # level-triggered: clearing the section is seen by the next supervisor built, without restarting anything
    service.policy_set(ctx, PROJECT, _policy(fixture))
    assert _build(ctx, fixture).context_builder.provider is None


def test_the_caller_cannot_override_the_policy_selected_provider(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        service.build_supervisor(ctx, PROJECT, fixture.repo, context_provider=object(), implementation_plan={})


# --- 2. events -------------------------------------------------------------------------------------------------


def test_a_done_task_announces_its_artifacts_and_the_page_validates(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    page = service.global_event_page(ctx, 0)
    assert_valid(page, "event_page")
    artifacts = [e for e in page["events"] if e["type"] == "artifact"]
    assert artifacts, "recorded artifacts with a hash and a file are announced"
    kinds = {e["payload"]["kind"] for e in artifacts}
    assert {"test_report", "other"} <= kinds
    for event in artifacts:  # size is the real on-disk size, never a guess
        record = next(a for a in ctx.store.list_artifacts(fixture.ticket["task_id"]) if a["sha256"] == event["payload"]["sha256"])
        assert event["payload"]["bytes"] == Path(record["path"]).stat().st_size
    types = {e["type"] for e in page["events"]}
    # no data behind these today: mock providers report no cost and there is no pull-request integration
    assert not types & {"cost", "pr_opened", "pr_updated"}
    sequences = [e["sequence"] for e in page["events"]]
    assert sequences == sorted(sequences)


def test_artifacts_without_a_hash_file_or_public_kind_are_not_announced(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    ctx.store.record_artifact(artifact_id="nofile", task_id=tid, kind="test_result", stage="x", sha256="a" * 64)
    ctx.store.record_artifact(artifact_id="internal", task_id=tid, kind="routing_decision", stage="x", sha256="b" * 64,
                              path=str(fixture.database))
    announced = {e["payload"]["sha256"] for e in service.global_event_page(ctx, 0)["events"] if e["type"] == "artifact"}
    assert "a" * 64 not in announced and "b" * 64 not in announced


def test_cost_is_emitted_only_from_a_reported_figure_and_validates(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    tid = fixture.ticket["task_id"]
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    evidence = [{"kind": "commit", "id": "base", "sha256": None, "git_sha": fixture.base_sha, "path": None}]
    good = {"usd": 0.0123, "input_tokens": 10, "output_tokens": 5, "provider": "openai_primary", "model": "gpt_x"}
    assert ctx.store.append_event_once(task_id=tid, event_type="cost_recorded", dedup_key="inv-1", details=good, evidence=evidence)
    assert not ctx.store.append_event_once(task_id=tid, event_type="cost_recorded", dedup_key="inv-1", details=good, evidence=evidence)
    ctx.store.append_event_once(task_id=tid, event_type="cost_recorded", dedup_key="inv-2", evidence=evidence,
                                details={**good, "provider": "Bad Provider!"})
    for number, usd in enumerate((float("inf"), float("nan"), -1.0, float("-inf"))):  # never serialised as Infinity
        ctx.store.append_event_once(task_id=tid, event_type="cost_recorded", dedup_key=f"bad-{number}",
                                    evidence=evidence, details={**good, "usd": usd})
    page = service.global_event_page(ctx, 0)
    assert_valid(page, "event_page")
    json.dumps(page, allow_nan=False)
    costs = [e for e in page["events"] if e["type"] == "cost"]
    assert len(costs) == 1 and costs[0]["payload"] == {**good, "usd": 0.0123}


def _announced_costs(ctx: Any) -> list[dict[str, Any]]:
    page = service.global_event_page(ctx, 0)
    assert_valid(page, "event_page")
    return [e["payload"] for e in page["events"] if e["type"] == "cost"]


def test_a_reported_charge_uses_the_model_alias_not_the_native_id_and_rejects_non_finite(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    supervisor = _build(ctx, fixture)
    assert supervisor.run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    artifact = ctx.store.list_artifacts(tid)[0]
    usage = {"input_tokens": 7, "output_tokens": 3, "cost_usd": 0.5, "provider_reported": True}
    # the configured native id (``gpt-5.6-luna``) is not an alias; the selected target's alias is what is announced
    supervisor._announce_cost(tid, invocation_id="inv-a", role="implement", provider="openai_primary",
                              model_alias="luna", usage=usage, artifact=artifact)
    for number, bad in enumerate((float("inf"), float("nan"), -0.1, None)):
        supervisor._announce_cost(tid, invocation_id=f"inv-bad-{number}", role="implement", provider="openai_primary",
                                  model_alias="luna", usage={**usage, "cost_usd": bad}, artifact=artifact)
    supervisor._announce_cost(tid, invocation_id="inv-unreported", role="implement", provider="openai_primary",
                              model_alias="luna", usage={**usage, "provider_reported": False}, artifact=artifact)
    assert _announced_costs(ctx) == [
        {"usd": 0.5, "provider": "openai_primary", "model": "luna", "input_tokens": 7, "output_tokens": 3}
    ]
    # idempotent: re-announcing the same invocation (recovery reconciles from the hashed result) adds nothing
    supervisor._announce_cost(tid, invocation_id="inv-a", role="implement", provider="openai_primary",
                              model_alias="luna", usage=usage, artifact=artifact)
    assert len(_announced_costs(ctx)) == 1


def test_the_result_artifact_and_its_cost_event_commit_together(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    supervisor = _build(ctx, fixture)
    assert supervisor.run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    artifact = ctx.store.list_artifacts(tid)[0]
    usage = {"input_tokens": 1, "output_tokens": 1, "cost_usd": 1.0, "provider_reported": True}

    def commit() -> None:
        ctx.store.record_artifact(artifact_id="atomic-1", task_id=tid, kind="execution_result", stage="x", sha256="c" * 64)
        supervisor._announce_cost(tid, invocation_id="inv-atomic", role="implement", provider="p", model_alias="m",
                                  usage=usage, artifact=artifact)
        raise RuntimeError("crash inside the commit")

    with pytest.raises(RuntimeError):
        ctx.store.atomically(commit)
    assert ctx.store.get_artifact("atomic-1") is None and not _announced_costs(ctx)


# --- 3. bounded flaky-test rerun -------------------------------------------------------------------------------

SUITE = textwrap.dedent(
    """
    def _bump(name):
        with open({counters!r} + "/" + name, "a") as handle:
            handle.write("x\\n")
        return len(open({counters!r} + "/" + name).read().splitlines())

    def test_always_passes():
        _bump("a")

    def test_the_flaky_one():
        runs = _bump("b")
        assert {mode!r} == "flaky" and runs >= 2
    """
)


def _suite_fixture(tmp_path: Path, mode: str, *, test_id: str = "unit"):
    """A real pytest suite with a passing case and a failing/flaky one; reruns must touch only the failing case."""

    fixture = create_demo_fixture(tmp_path / "f")
    counters = tmp_path / "counters"
    counters.mkdir()
    suite = tmp_path / "suite" / "test_suite.py"
    suite.parent.mkdir()
    suite.write_text(SUITE.format(counters=str(counters), mode=mode), encoding="utf-8")
    fixture.ticket["required_tests"][0]["test_id"] = test_id
    fixture.ticket["required_tests"][0]["command"] = [
        sys.executable, "-m", "pytest", "-q", "-o", f"cache_dir={tmp_path / 'cache'}", str(suite)]
    return fixture, counters


def _runs(counters: Path, name: str) -> int:
    path = counters / name
    return len(path.read_text().splitlines()) if path.exists() else 0


def _attempt_artifacts(ctx: Any, tid: str) -> list[dict[str, Any]]:
    return [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "test_attempt"]


def test_flaky_pass_reruns_the_whole_original_command_and_is_visible(tmp_path, monkeypatch) -> None:
    fixture, counters = _suite_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    # candidate: the whole suite, then the whole suite again (never a case selection); integration: once more
    assert _runs(counters, "a") == 3, "the rerun is the full, unchanged command"
    assert _runs(counters, "b") == 3
    tid = fixture.ticket["task_id"]
    results = ctx.store.list_test_results(tid)
    assert results and {r["status"] for r in results} == {"succeeded"}
    evidence = [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test"]
    assert len(evidence) == 1 and evidence[0]["payload"] == {"test_id": "unit", "verdict": "flaky", "attempts": 2}
    page = service.global_event_page(ctx, 0)
    assert_valid(page, "event_page")  # strict v1 schema: the payload gained no field
    gates = [e for e in page["events"] if e["type"] == "gate_result" and e["payload"]["gate"].startswith("test_rerun:")]
    assert len(gates) == 1
    assert gates[0]["payload"] == {"gate": "test_rerun:unit", "status": "passed", "report_sha256": evidence[0]["sha256"]}
    assert any(e["type"] == "artifact" and e["payload"]["sha256"] == evidence[0]["sha256"] for e in page["events"])


def test_a_test_id_with_a_slash_persists_and_reaches_the_gate(tmp_path, monkeypatch) -> None:
    fixture, counters = _suite_fixture(tmp_path, "flaky", test_id="unit/smoke")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    verdict = next(a for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test")
    assert "unit/smoke" in Path(verdict["path"]).read_text() and "/smoke" not in Path(verdict["path"]).name
    assert {r["test_id"] for r in ctx.store.list_test_results(tid)} == {"unit/smoke"}


def test_the_rerun_budget_survives_a_restart_and_the_verdict_commits_with_the_result(tmp_path, monkeypatch) -> None:
    from supervisor.verification import DeterministicVerifier

    fixture, counters = _suite_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    real = DeterministicVerifier._commit_rerun
    calls: list[int] = []

    def crash_once(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("interrupted after the attempts, before the verdict and result committed")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(DeterministicVerifier, "_commit_rerun", crash_once)
    with pytest.raises(RuntimeError, match="interrupted"):
        _build(ctx, fixture).run(fixture.ticket)
    tid = fixture.ticket["task_id"]
    assert _runs(counters, "b") == 2 and len(_attempt_artifacts(ctx, tid)) == 2
    assert not [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test"]  # nothing half-committed
    assert not ctx.store.list_test_results(tid)
    # restart: the persisted attempts are the budget and the flaky pass is reconciled, not re-run from scratch
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    assert _runs(counters, "b") == 3  # 2 candidate attempts (before the restart) + 1 integration run
    page = service.global_event_page(ctx, 0)
    rerun = [e["payload"] for e in page["events"] if e["type"] == "gate_result" and e["payload"]["gate"].startswith("test_rerun:")]
    assert rerun and all(p["status"] == "passed" for p in rerun)


def test_verdict_event_and_result_roll_back_together(tmp_path, monkeypatch) -> None:
    from state import StateStore

    fixture, counters = _suite_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    real = StateStore.record_test_result
    calls: list[int] = []

    def fail_first(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("result write failed")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(StateStore, "record_test_result", fail_first)
    with pytest.raises(RuntimeError, match="result write failed"):
        _build(ctx, fixture).run(fixture.ticket)
    tid = fixture.ticket["task_id"]
    assert not [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test"]
    assert not [e for e in ctx.store.list_events(task_id=tid) if e["event_type"] == "test_rerun_verdict"]
    assert _runs(counters, "b") == 2
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    assert _runs(counters, "b") == 3


def test_reruns_are_bounded_and_a_persistent_failure_is_failed_not_flaky(tmp_path, monkeypatch) -> None:
    fixture, counters = _suite_fixture(tmp_path, "fail")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=2))
    outcome = _build(ctx, fixture).run(fixture.ticket)
    assert outcome.state != "DONE"
    tid = fixture.ticket["task_id"]
    verdicts = [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test"]
    assert verdicts and all(a["payload"]["verdict"] == "failed" and a["payload"]["attempts"] == 3 for a in verdicts)
    assert _runs(counters, "b") == 3 * len(verdicts)  # (1 + reruns) per candidate, never unbounded
    assert _runs(counters, "a") == 3 * len(verdicts)  # the whole suite reruns, bounded
    page = service.global_event_page(ctx, 0)
    assert_valid(page, "event_page")
    gates = [e["payload"] for e in page["events"] if e["type"] == "gate_result" and e["payload"]["gate"].startswith("test_rerun:")]
    assert gates and all(g["status"] == "failed" for g in gates)
    assert not any(r["status"] == "succeeded" for r in ctx.store.list_test_results(tid))


def test_a_restart_never_exceeds_the_budget_for_a_persistent_failure(tmp_path, monkeypatch) -> None:
    from supervisor.verification import DeterministicVerifier

    fixture, counters = _suite_fixture(tmp_path, "fail")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    real = DeterministicVerifier._commit_rerun
    calls: list[int] = []

    def crash_once(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("interrupted")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(DeterministicVerifier, "_commit_rerun", crash_once)
    with pytest.raises(RuntimeError, match="interrupted"):
        _build(ctx, fixture).run(fixture.ticket)
    assert _runs(counters, "b") == 2
    assert _build(ctx, fixture).run(fixture.ticket).state != "DONE"
    tid = fixture.ticket["task_id"]
    per_candidate: dict[str, int] = {}
    for item in _attempt_artifacts(ctx, tid):
        per_candidate[item["git_sha"]] = per_candidate.get(item["git_sha"], 0) + 1
    assert per_candidate and max(per_candidate.values()) <= 2  # 1 + flaky_reruns, across the restart
    assert _runs(counters, "b") == sum(per_candidate.values())


def test_any_command_is_rerun_whole_not_only_pytest(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    script, counter = tmp_path / "second.py", tmp_path / "counter"
    script.write_text(
        "import sys\nopen(sys.argv[1], 'a').write('x\\n')\n"
        "sys.exit(0 if len(open(sys.argv[1]).read().splitlines()) % 2 == 0 else 1)\n", encoding="utf-8")
    fixture.ticket["required_tests"][0]["command"] = [sys.executable, str(script), str(counter)]
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    assert any(a["kind"] == "flaky_test" for a in ctx.store.list_artifacts(tid))
    assert all(a["payload"]["verdict"] == "flaky" for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test")


def test_a_stale_read_only_cache_cannot_hide_a_failing_case(tmp_path, monkeypatch) -> None:
    fixture, counters = _suite_fixture(tmp_path, "fail")
    lastfailed = tmp_path / "cache" / "v" / "cache" / "lastfailed"
    lastfailed.parent.mkdir(parents=True)
    lastfailed.write_text(json.dumps({"test_suite.py::test_always_passes": True}))
    lastfailed.chmod(0o444)
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    assert _build(ctx, fixture).run(fixture.ticket).state != "DONE"
    tid = fixture.ticket["task_id"]
    assert not any(r["status"] == "succeeded" for r in ctx.store.list_test_results(tid))
    assert all(a["payload"]["verdict"] == "failed" for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test")


def test_fail_fast_cannot_skip_a_failing_case(tmp_path, monkeypatch) -> None:
    fixture, counters = _suite_fixture(tmp_path, "fail")
    suite = Path(fixture.ticket["required_tests"][0]["command"][-1])
    suite.write_text(
        "import os\n"
        f"COUNT = {str(counters)!r} + '/a'\n"
        "def test_a():\n"
        "    n = os.path.exists(COUNT + '.n') and int(open(COUNT + '.n').read() or 0) or 0\n"
        "    open(COUNT + '.n', 'w').write(str(n + 1))\n"
        "    assert n % 2 == 1\n"  # fails on its first invocation, passes on the next
        "def test_b():\n"
        "    open(COUNT + '.b', 'a').write('x')\n"
        "    assert False\n", encoding="utf-8")
    fixture.ticket["required_tests"][0]["command"].insert(4, "-x")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    assert _build(ctx, fixture).run(fixture.ticket).state != "DONE"
    assert not any(r["status"] == "succeeded" for r in ctx.store.list_test_results(fixture.ticket["task_id"]))


def test_an_interrupted_attempt_stays_spent_across_a_restart(tmp_path, monkeypatch) -> None:
    fixture, counters = _suite_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    real = ctx.store.record_artifact
    hit: list[int] = []

    def crash(**kwargs):
        if kwargs.get("kind") == "test_attempt" and kwargs["payload"]["attempt"] == 2 and not hit:
            hit.append(1)
            raise RuntimeError("crash after the rerun exited, before its attempt was written")
        return real(**kwargs)

    monkeypatch.setattr(ctx.store, "record_artifact", crash)
    with pytest.raises(RuntimeError, match="crash after"):
        _build(ctx, fixture).run(fixture.ticket)
    monkeypatch.setattr(ctx.store, "record_artifact", real)
    assert _runs(counters, "b") == 2
    # the reservation was durable, so recovery cannot launch a third invocation (1 + flaky_reruns = 2) and the gate fails
    assert _build(ctx, fixture).run(fixture.ticket).state != "DONE"
    tid = fixture.ticket["task_id"]
    reservations = [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "test_attempt_reservation"]
    assert _runs(counters, "b") == len(reservations)
    per_sha: dict[str, int] = {}
    for item in reservations:
        per_sha[item["git_sha"]] = per_sha.get(item["git_sha"], 0) + 1
    assert max(per_sha.values()) <= 2
    assert not any(r["status"] == "succeeded" for r in ctx.store.list_test_results(tid))


def test_every_attempt_interrupted_fails_the_gate_visibly_instead_of_stranding_the_task(tmp_path, monkeypatch) -> None:
    fixture, counters = _suite_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    real = ctx.store.record_artifact
    crashes: list[int] = []

    def crash(**kwargs):
        if kwargs.get("kind") == "test_attempt" and len(crashes) < 2:
            crashes.append(kwargs["payload"]["attempt"])
            raise RuntimeError("crash before the attempt was written")
        return real(**kwargs)

    monkeypatch.setattr(ctx.store, "record_artifact", crash)
    for _ in range(2):  # both reserved attempts are interrupted before their test_attempt artifact commits
        with pytest.raises(RuntimeError, match="crash before"):
            _build(ctx, fixture).run(fixture.ticket)
    assert crashes == [1, 2]
    tid = fixture.ticket["task_id"]
    assert ctx.store.get_task(tid)["state"] == "SELF_TEST" and not _attempt_artifacts(ctx, tid)
    # the restart used to raise "no completed attempt evidence" forever; now the gate fails and the task moves on
    outcome = _build(ctx, fixture).run(fixture.ticket)
    assert outcome.state != "DONE" and ctx.store.get_task(tid)["state"] != "SELF_TEST"
    results = ctx.store.list_test_results(tid)
    assert results and all(r["status"] == "failed" for r in results)  # never a pass
    reasons = [e for e in ctx.store.list_events(task_id=tid) if e["event_type"] == "test_rerun_verdict"]
    assert reasons and "interrupted" in reasons[0]["details"]["reason"] and reasons[0]["details"]["verdict"] == "failed"
    assert _runs(counters, "b") == 2  # no third invocation was granted
    assert_valid(service.global_event_page(ctx, 0), "event_page")


def test_recovered_attempt_logs_are_rehashed_and_a_mismatch_fails_closed(tmp_path, monkeypatch) -> None:
    from supervisor.verification import DeterministicVerifier

    fixture, counters = _suite_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    real = DeterministicVerifier._commit_rerun
    calls: list[int] = []

    def crash_once(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("interrupted before the verdict committed")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(DeterministicVerifier, "_commit_rerun", crash_once)
    with pytest.raises(RuntimeError, match="interrupted"):
        _build(ctx, fixture).run(fixture.ticket)
    tid = fixture.ticket["task_id"]
    last = max(_attempt_artifacts(ctx, tid), key=lambda a: a["payload"]["attempt"])
    Path(last["payload"]["stdout_path"]).write_text("tampered\n")
    with pytest.raises(RuntimeError, match="hash mismatch"):
        _build(ctx, fixture).run(fixture.ticket)
    assert not [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test"]
    assert not ctx.store.list_test_results(tid)


def test_changing_policy_during_an_interrupted_self_test_recovers(tmp_path, monkeypatch) -> None:
    from supervisor.verification import DeterministicVerifier

    fixture, counters = _suite_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    real = DeterministicVerifier._commit_rerun
    calls: list[int] = []

    def crash_once(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("interrupted")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(DeterministicVerifier, "_commit_rerun", crash_once)
    with pytest.raises(RuntimeError, match="interrupted"):
        _build(ctx, fixture).run(fixture.ticket)
    service.policy_set(ctx, PROJECT, _policy(fixture))  # standing policy changes: a new policy hash
    _build(ctx, fixture).run(fixture.ticket)  # no ValidationError from a reused authorization artifact id


def test_a_nested_atomically_rolls_back_a_caught_inner_failure(tmp_path, monkeypatch) -> None:
    fixture, _ = _suite_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    tid = fixture.ticket["task_id"]
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"  # the task row now exists

    def announce(key: str) -> None:
        ctx.store.append_event_once(task_id=tid, event_type="probe", dedup_key=key, details={},
                                    evidence=[{"kind": "commit", "id": "base", "git_sha": fixture.base_sha}])

    def inner() -> None:
        announce("inner")
        raise RuntimeError("inner failure")

    def outer() -> None:
        try:
            ctx.store.atomically(inner)
        except RuntimeError:
            pass
        announce("outer")

    ctx.store.atomically(outer)
    keys = [e["details"]["dedup_key"] for e in ctx.store.list_events(task_id=tid) if e["event_type"] == "probe"]
    assert keys == ["outer"]


def test_default_is_off_no_rerun_and_no_extra_events(tmp_path, monkeypatch) -> None:
    fixture, counters = _suite_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    _build(ctx, fixture).run(fixture.ticket)
    tid = fixture.ticket["task_id"]
    assert not [a for a in ctx.store.list_artifacts(tid) if a["kind"] in {"flaky_test", "test_attempt"}]
    assert _runs(counters, "b") <= 1 + fixture.ticket["max_retries"]
    assert not [e for e in service.global_event_page(ctx, 0)["events"] if e["payload"].get("gate", "").startswith("test_rerun")]


def test_flaky_reruns_policy_is_validated_and_absent_keeps_the_hash() -> None:
    from policy import PolicyError, normalize_policy, parse_policy, policy_sha256

    base = {"allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "allowed_commands": ["git status"],
            "test_commands": ["pytest -q"], "max_runtime_seconds": 60}
    assert "flaky_reruns" not in normalize_policy(base) and "flaky_reruns" not in normalize_policy({**base, "flaky_reruns": 0})
    assert parse_policy({**base, "flaky_reruns": 3}).flaky_reruns == 3
    assert policy_sha256(normalize_policy({**base, "flaky_reruns": 1})) != policy_sha256(normalize_policy(base))
    for bad in (-1, 6, True, 1.5, "1"):
        with pytest.raises(PolicyError):
            parse_policy({**base, "flaky_reruns": bad})


# --- 4. one supervisor, one project; disabling the provider mid-run -----------------------------------------------


def test_a_supervisor_refuses_a_ticket_for_another_project(tmp_path, monkeypatch) -> None:
    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    absent = str(tmp_path / "absent-contextos")
    service.policy_set(ctx, PROJECT, _policy(fixture, context_provider={"enabled": True, "binary": absent, "project": "p"}))
    supervisor = _build(ctx, fixture)
    other = {**fixture.ticket, "project_id": "someone-else", "task_id": "TS-OTHER"}
    with pytest.raises(ValueError, match="project"):
        supervisor.run(other)
    from state import NotFoundError

    with pytest.raises(NotFoundError):
        ctx.store.get_task("TS-OTHER")


def test_disabling_the_provider_after_dispatch_does_not_strand_a_running_task(tmp_path, monkeypatch) -> None:
    from supervisor.supervisor import SupervisorCrash

    fixture = create_demo_fixture(tmp_path / "f")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    absent = str(tmp_path / "absent-contextos")
    service.policy_set(ctx, PROJECT, _policy(fixture, context_provider={"enabled": True, "binary": absent, "project": "p"}))
    tid = fixture.ticket["task_id"]
    with pytest.raises(SupervisorCrash):
        service.build_supervisor(
            ctx, PROJECT, fixture.repo, artifact_root=fixture.artifacts, implementation_plan=fixture.worker_plan,
            review_plan=fixture.review_plan, provider_timeout_seconds=5, crash_after_state="RUNNING",
        ).run(fixture.ticket)
    assert ctx.store.get_task(tid)["state"] == "RUNNING"
    assert [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "context_manifest"]
    service.policy_set(ctx, PROJECT, _policy(fixture))  # disabled before the restart
    assert _build(ctx, fixture).context_builder.provider is None
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    assert [e for e in ctx.store.list_events(task_id=tid) if e["event_type"] == "context_provider_disabled"]
