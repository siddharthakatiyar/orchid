"""Policy-driven ContextOS wiring, the artifact/cost events, and the bounded flaky-test rerun (roadmap Phase 2)."""

from __future__ import annotations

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
    page = service.global_event_page(ctx, 0)
    assert_valid(page, "event_page")
    costs = [e for e in page["events"] if e["type"] == "cost"]
    assert len(costs) == 1 and costs[0]["payload"] == {**good, "usd": 0.0123}


# --- 3. bounded flaky-test rerun -------------------------------------------------------------------------------

FLAKY = textwrap.dedent(
    """
    import sys
    counter, mode = sys.argv[1], sys.argv[2]
    with open(counter, "a") as handle:
        handle.write("x\\n")
    runs = len(open(counter).read().splitlines())
    sys.exit(0 if mode == "flaky" and runs >= 2 else 1)
    """
)


def _flaky_fixture(tmp_path: Path, mode: str):
    fixture = create_demo_fixture(tmp_path / "f")
    script, counter = tmp_path / "flaky.py", tmp_path / "counter"
    script.write_text(FLAKY, encoding="utf-8")
    fixture.ticket["required_tests"][0]["command"] = [sys.executable, str(script), str(counter), mode]
    return fixture, counter


def _runs(counter: Path) -> int:
    return len(counter.read_text().splitlines()) if counter.exists() else 0


def test_flaky_pass_is_recorded_and_visible(tmp_path, monkeypatch) -> None:
    fixture, counter = _flaky_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=1))
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    # candidate stage: one failure plus one rerun of only that test; integration stage: one clean run
    assert _runs(counter) == 3
    tid = fixture.ticket["task_id"]
    results = ctx.store.list_test_results(tid)
    assert results and {r["status"] for r in results} == {"succeeded"}
    evidence = [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test"]
    assert len(evidence) == 1 and evidence[0]["payload"] == {"test_id": "unit", "verdict": "flaky", "attempts": 2}
    page = service.global_event_page(ctx, 0)
    assert_valid(page, "event_page")
    gates = [e for e in page["events"] if e["type"] == "gate_result" and e["payload"].get("flaky")]
    assert len(gates) == 1
    assert gates[0]["payload"]["gate"] == "test:unit" and gates[0]["payload"]["status"] == "passed"
    assert gates[0]["payload"]["attempts"] == 2 and "report_sha256" in gates[0]["payload"]
    # the flaky evidence is also announced as an artifact
    assert any(e["type"] == "artifact" and e["payload"]["sha256"] == evidence[0]["sha256"] for e in page["events"])


def test_reruns_are_bounded_and_a_persistent_failure_is_failed_not_flaky(tmp_path, monkeypatch) -> None:
    fixture, counter = _flaky_fixture(tmp_path, "fail")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(ctx, PROJECT, _policy(fixture, flaky_reruns=2))
    outcome = _build(ctx, fixture).run(fixture.ticket)
    assert outcome.state != "DONE"
    tid = fixture.ticket["task_id"]
    verdicts = [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test"]
    assert verdicts and all(a["payload"]["verdict"] == "failed" and a["payload"]["attempts"] == 3 for a in verdicts)
    attempts_made = len(verdicts)
    assert _runs(counter) == 3 * attempts_made  # (1 + reruns) per attempt, never unbounded
    page = service.global_event_page(ctx, 0)
    assert_valid(page, "event_page")
    assert not [e for e in page["events"] if e["payload"].get("flaky")]
    assert [e for e in page["events"] if e["type"] == "gate_result" and e["payload"]["status"] == "failed"]


def test_default_is_off_no_rerun_and_no_extra_events(tmp_path, monkeypatch) -> None:
    fixture, counter = _flaky_fixture(tmp_path, "flaky")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    _build(ctx, fixture).run(fixture.ticket)
    tid = fixture.ticket["task_id"]
    assert not [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "flaky_test"]
    # the first run fails and is not retried in place; the ordinary attempt retry is the only second run
    assert _runs(counter) <= 1 + fixture.ticket["max_retries"]
    assert not [e for e in service.global_event_page(ctx, 0)["events"] if e["payload"].get("flaky")]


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
