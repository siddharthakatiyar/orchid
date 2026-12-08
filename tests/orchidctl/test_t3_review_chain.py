"""Reviewer fallback on the T3 engine: a ranked reviewer chain, fallover on a usage limit, the same-model last resort.

Owner request (2026-12-08): "the reviewer can be any other model, why is it fixed. and last choice can be the same model
itself in a new run." Everything runs against the fake T3 server in ``tests/providers/t3_fake.py``."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from contracts import ContractValidationError
from contracts.limits import LimitKind, LimitSignal, format_utc
from execution.process import LocalProcessRunner
from orchidctl import service
from orchidctl.t3_engine import ENGINE_ALIAS, T3Engine, T3EngineError, provider_alias
from policy import PolicyStore
from providers.t3_client import Secret
from providers.t3_config import parse_t3_config
from state import StateStore
from state.availability import AvailabilityStore
from supervisor.demo import create_demo_fixture
from supervisor.supervisor import TruthSliceSupervisor
from tests.orchidctl.test_t3_engine import demo_t3_worker
from tests.providers.t3_fake import TOKEN, FakeT3Server

IMPL = {"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"}
CODEX = {"instance_id": "codex", "model": "gpt-6.2-sol"}
OPENCODE = {"instance_id": "opencode", "model": "opencode/subq-savant-1.4-free"}
INSTANCES = [
    {"instance_id": "claudeAgent", "provider_family": "anthropic", "models": ["claude-sonnet-5-5"]},
    {"instance_id": "codex", "provider_family": "openai", "models": ["gpt-6.2-sol", "gpt-6.1"]},
    {"instance_id": "opencode", "provider_family": "subq", "models": ["opencode/subq-savant-1.4-free"]},
    {"instance_id": "claude_second", "provider_family": "Anthropic", "models": ["claude-haiku-5-5"]},
]
ALL_ALIASES = [provider_alias(name) for name in ("claudeAgent", "codex", "opencode")]


def table(review=None, url: str = "ws://127.0.0.1:3773/ws", **overrides):
    value = {
        "url": url, "project_id": "t3-proj", "instances": [dict(item) for item in INSTANCES],
        "roles": {"implementation": dict(IMPL), "review": {"candidates": [dict(CODEX), dict(OPENCODE)]} if review is None else review},
    }
    value.update(overrides)
    return {"t3": value}


def labels(engine: T3Engine) -> list[tuple[str, str, str]]:
    return [(c.provider, c.model, c.independence) for c in engine.reviewer_candidates()]


# -- configuration ------------------------------------------------------------------------------------------------------


def test_without_a_list_the_chain_is_every_other_family_in_declaration_order():
    engine = T3Engine(parse_t3_config(table(review={})), Secret(TOKEN))
    assert labels(engine) == [
        ("t3-codex", "gpt-6.2-sol", "different_family"),  # first declared model of the instance
        ("t3-opencode", "opencode/subq-savant-1.4-free", "different_family"),
        ("t3-claudeAgent", "claude-sonnet-5-5", "same_family_last_resort"),  # claude_second: same family, never derived
    ]
    assert engine.describe() == (
        "t3 engine: implementation t3-claudeAgent/claude-sonnet-5-5, review chain t3-codex/gpt-6.2-sol -> "
        "t3-opencode/opencode/subq-savant-1.4-free -> last resort t3-claudeAgent/claude-sonnet-5-5 (same model, new thread)"
    )


def test_an_explicit_list_keeps_its_order_and_the_last_resort_can_be_switched_off():
    engine = T3Engine(parse_t3_config(table(review={
        "candidates": [dict(OPENCODE), {"instance_id": "codex", "model": "gpt-6.1"}], "same_model_last_resort": False,
    })), Secret(TOKEN))
    assert labels(engine) == [
        ("t3-opencode", "opencode/subq-savant-1.4-free", "different_family"), ("t3-codex", "gpt-6.1", "different_family"),
    ]
    assert "last resort" not in engine.describe()


def test_the_single_reviewer_form_is_a_chain_of_one_plus_the_last_resort():
    engine = T3Engine(parse_t3_config(table(review=dict(CODEX))), Secret(TOKEN))
    assert engine.review.instance_id == "codex"
    assert labels(engine) == [
        ("t3-codex", "gpt-6.2-sol", "different_family"), ("t3-claudeAgent", "claude-sonnet-5-5", "same_family_last_resort"),
    ]


@pytest.mark.parametrize("review, message", [
    ({"candidates": [dict(CODEX), {"instance_id": "claude_second", "model": "claude-haiku-5-5"}]}, "different provider_family"),
    ({"candidates": [dict(CODEX)], **CODEX}, "either instance_id/model or candidates"),
    ({"candidates": [dict(CODEX), {"instance_id": "codex", "model": "gpt-6.1"}]}, "two models"),
    ({"candidates": [dict(CODEX), dict(CODEX)]}, "duplicate candidate"),
    ({"candidates": []}, "non-empty list"),
    ({"candidates": [{"instance_id": "codex"}]}, r"\{instance_id, model\}"),
    ({"candidates": [{"instance_id": "ghost", "model": "m"}]}, "not declared"),
    ({"same_model_last_resort": "yes"}, "true or false"),
])
def test_review_chains_are_validated(review, message):
    with pytest.raises(ContractValidationError, match=message):
        parse_t3_config(table(review=review))


def test_an_engine_with_no_possible_reviewer_is_refused():
    document = table(review={"same_model_last_resort": False})
    document["t3"]["instances"] = [INSTANCES[0], INSTANCES[3]]
    with pytest.raises(T3EngineError, match="no reviewer"):
        T3Engine(parse_t3_config(document), Secret(TOKEN))


def test_a_review_chain_longer_than_the_slot_bound_is_refused_at_startup():
    from supervisor.review_fallback import MAX_REVIEW_SLOTS

    limit = MAX_REVIEW_SLOTS - 1  # one slot is kept to find that every reviewer is limited and block
    document = table(review={})
    document["t3"]["instances"] = [INSTANCES[0]] + [
        {"instance_id": f"other{i}", "provider_family": f"family{i}", "models": [f"m{i}"]} for i in range(limit)
    ]
    with pytest.raises(T3EngineError, match=f"has {limit + 1} reviewers .*at most {limit}"):
        T3Engine(parse_t3_config(document), Secret(TOKEN))  # limit others + the last resort
    document["t3"]["roles"]["review"] = {"same_model_last_resort": False}
    engine = T3Engine(parse_t3_config(document), Secret(TOKEN))  # exactly the limit without the last resort
    assert len(engine.reviewer_candidates()) == limit


# -- end to end -------------------------------------------------------------------------------------------------------


def policy(fixture, providers=ALL_ALIASES):
    test = fixture.ticket["required_tests"][0]["command"]
    return {"allowed_engines": [ENGINE_ALIAS], "allowed_providers": list(providers),
            "test_commands": [" ".join(test[:3])], "max_runtime_seconds": 3600}


def soon(hours: float) -> datetime:
    return (datetime.now(UTC) + timedelta(hours=hours)).replace(microsecond=0)


def script(fixture, runner, limited: dict[str, datetime] | None = None):
    """The demo workers, except that a review on an instance in ``limited`` ends in T3's usage limit (reset given)."""

    worker = demo_t3_worker(fixture, runner)
    limited = limited or {}

    async def run(thread, message):
        instance = thread.launch["modelSelection"]["instanceId"]
        if '"worker_role": "review"' in message["text"] and instance in limited:
            await thread.run_started()
            await thread.fail_usage_limit(format_utc(limited[instance]))
            return
        await worker(thread, message)

    return run


class Harness:
    def __init__(self, tmp_path: Path, document=None, providers=ALL_ALIASES):
        self.fixture = create_demo_fixture(tmp_path / "fixture")
        self.store = StateStore(self.fixture.database)
        PolicyStore(self.store).set("truth-slice-demo", policy(self.fixture, providers), actor="owner", reason="test")
        self.runner = LocalProcessRunner(tmp_path / "logs")
        self.document = document or table()
        self.ctx = SimpleNamespace(root=tmp_path / "home", store=self.store)
        self.task_id = self.fixture.ticket["task_id"]

    def limit(self, instance: str, model: str, until: datetime) -> None:
        AvailabilityStore(self.store).observe_limit(
            "t3", LimitSignal(LimitKind.USAGE_WINDOW, until, "test"), account=f"{instance}/{model}", observation_key=instance
        )

    def supervisor(self, server) -> TruthSliceSupervisor:
        document = json.loads(json.dumps(self.document))
        document["t3"].update(url=server.url, provider_timeout_seconds=60)
        engine = T3Engine(parse_t3_config(document), Secret(TOKEN))
        return TruthSliceSupervisor(
            self.store, self.fixture.repo, self.fixture.artifacts, **engine.options_for(self.ctx, "truth-slice-demo")
        )

    def run(self, limited=None, ticket=None):
        with FakeT3Server(script(self.fixture, self.runner, limited)) as server:
            outcome = self.supervisor(server).run(ticket or self.fixture.ticket)
            return outcome, [launch["modelSelection"]["instanceId"] for launch in server.launches], server

    def selections(self) -> list[dict]:
        return [a["payload"] for a in self.store.list_artifacts(self.task_id) if a["kind"] == "review_selection"]

    def review(self) -> dict:
        artifact = next(a for a in self.store.list_artifacts(self.task_id) if a["kind"] == "review")
        return json.loads(Path(artifact["path"]).read_text())

    def events(self, kind: str) -> list[dict]:
        return [e for e in self.store.list_events(task_id=self.task_id) if e["event_type"] == kind]


def test_a_usage_limit_mid_review_falls_over_to_the_next_reviewer_in_the_same_step(tmp_path):
    h = Harness(tmp_path)
    reset = soon(80)
    outcome, launches, _ = h.run(limited={"codex": reset})
    assert outcome.state == "DONE", outcome
    assert launches == ["claudeAgent", "codex", "opencode"]
    task = h.store.get_task(h.task_id)
    assert task["retry_count"] == 0 and len(task["attempts"]) == 1  # the outage spent no retry and no new attempt
    assert [(s["slot"], s["provider"]) for s in h.selections()] == [(0, "t3-codex"), (1, "t3-opencode")]
    assert h.selections()[1]["fallover_from"][0]["failure_reason"] == "t3_usage_limit"
    assert h.review()["reviewer_selection"] == {
        "provider": "t3-opencode", "instance_id": "opencode", "model": "opencode/subq-savant-1.4-free",
        "independence": "different_family", "independence_group": "subq", "slot": 1,
        "execution_id": f"review-{h.task_id}-1-r1",
    }
    fallover = h.events("reviewer_fallover")
    assert len(fallover) == 1 and fallover[0]["details"]["retry_at"] == format_utc(reset)
    record = AvailabilityStore(h.store).get("t3", "codex/gpt-6.2-sol")
    assert record.status.value == "limited" and record.retry_at == reset


def test_a_reviewer_still_limited_is_skipped_without_a_dispatch(tmp_path):
    h = Harness(tmp_path)
    reset = soon(10)
    h.limit("codex", "gpt-6.2-sol", reset)
    outcome, launches, _ = h.run()
    assert outcome.state == "DONE", outcome
    assert launches == ["claudeAgent", "opencode"]
    [selection] = h.selections()
    assert selection["provider"] == "t3-opencode"
    assert selection["skipped"] == [{"provider": "t3-codex", "model": "gpt-6.2-sol", "independence": "different_family",
                                     "reason": "usage_limited", "retry_at": format_utc(reset)}]


def test_a_limit_whose_reset_has_passed_does_not_skip_the_reviewer(tmp_path):
    h = Harness(tmp_path)
    h.limit("codex", "gpt-6.2-sol", soon(1))
    with FakeT3Server(script(h.fixture, h.runner)) as server:
        supervisor = h.supervisor(server)
        supervisor.availability.clock = lambda: datetime.now(UTC) + timedelta(hours=2)
        outcome = supervisor.run(h.fixture.ticket)
        launches = [launch["modelSelection"]["instanceId"] for launch in server.launches]
    assert outcome.state == "DONE", outcome
    assert launches == ["claudeAgent", "codex"]


def test_a_reviewer_the_standing_policy_refuses_is_skipped_with_the_reason(tmp_path):
    h = Harness(tmp_path, providers=[provider_alias("claudeAgent"), provider_alias("opencode")])
    outcome, launches, _ = h.run()
    assert outcome.state == "DONE", outcome
    assert launches == ["claudeAgent", "opencode"]
    skipped = h.selections()[0]["skipped"]
    assert [item["provider"] for item in skipped] == ["t3-codex"]
    assert skipped[0]["reason"].startswith("policy_refused:")
    # Skipping is not a refused call: no policy_authorization refusal was recorded against the task.
    assert not [a for a in h.store.list_artifacts(h.task_id) if a["kind"] == "policy_authorization"
                and a["payload"]["subject"].get("kind") == "provider_call"]


def test_the_last_resort_is_the_implementers_model_in_a_new_thread_and_the_downgrade_is_visible(tmp_path):
    h = Harness(tmp_path)
    h.limit("codex", "gpt-6.2-sol", soon(5))
    h.limit("opencode", "opencode/subq-savant-1.4-free", soon(6))
    outcome, launches, server = h.run()
    assert outcome.state == "DONE", outcome
    assert launches == ["claudeAgent", "claudeAgent"]
    implementer, reviewer = server.launches
    assert implementer["commandId"] != reviewer["commandId"] and len(server.threads) == 2  # never the implementer's thread
    [selection] = h.selections()
    assert selection["independence"] == "same_family_last_resort" and selection["provider"] == "t3-claudeAgent"
    assert [item["reason"] for item in selection["skipped"]] == ["usage_limited", "usage_limited"]
    assert h.review()["reviewer_selection"]["independence"] == "same_family_last_resort"
    executions = h.store.list_executions(h.task_id)
    assert {row["provider_org"] for row in executions} == {"anthropic"}
    [event] = h.events("reviewer_selected")
    assert event["details"]["independence"] == "same_family_last_resort"
    # F.R.I.D.A.Y. reads the execution API's events: the downgrade is there, with its reason.
    page = service.event_page(SimpleNamespace(store=h.store), h.task_id)["events"]
    reasons = [e["payload"].get("reason") or "" for e in page if e["type"] == "state_changed"]
    assert any("same_family_last_resort" in reason and "new thread" in reason for reason in reasons), reasons


def test_with_the_last_resort_off_and_every_reviewer_limited_the_task_blocks_naming_it(tmp_path):
    document = table(review={"candidates": [dict(CODEX), dict(OPENCODE)], "same_model_last_resort": False})
    h = Harness(tmp_path, document=document)
    early = soon(4)
    h.limit("codex", "gpt-6.2-sol", soon(9))
    h.limit("opencode", "opencode/subq-savant-1.4-free", early)
    outcome, launches, _ = h.run()
    assert launches == ["claudeAgent"]  # no reviewer was dispatched, and never the implementer's model
    assert outcome.state == "BLOCKED", outcome
    assert outcome.reason == f"no_reviewer_available:retry_at={format_utc(early)}"
    assert h.store.get_task(h.task_id)["retry_count"] == 0
    [event] = h.events("reviewer_unavailable")
    assert event["details"]["retry_at"] == format_utc(early)


def test_when_every_reviewer_hits_its_limit_the_reason_names_it_with_the_earliest_reset(tmp_path):
    h = Harness(tmp_path)
    resets = {"codex": soon(30), "opencode": soon(3), "claudeAgent": soon(12)}
    outcome, launches, _ = h.run(limited=resets)
    assert launches == ["claudeAgent", "codex", "opencode", "claudeAgent"]  # each reviewer once, then stop
    assert outcome.state == "BLOCKED", outcome
    assert outcome.reason == f"no_reviewer_available:retry_at={format_utc(resets['opencode'])}"
    assert h.store.get_task(h.task_id)["retry_count"] == 0
    assert [s["provider"] for s in h.selections()] == ["t3-codex", "t3-opencode", "t3-claudeAgent"]
    assert len(h.events("reviewer_fallover")) == 3


def test_a_restart_mid_review_keeps_the_recorded_reviewer(tmp_path, monkeypatch):
    h = Harness(tmp_path)
    original = TruthSliceSupervisor._invoke_or_recover
    crashed = []

    def crash_once(self, task, *, attempt_id, request):
        if request.worker.execution_id.endswith("-r1") and not crashed:
            crashed.append(request.provider_name)
            raise RuntimeError("simulated crash after the reviewer was chosen")
        return original(self, task, attempt_id=attempt_id, request=request)

    monkeypatch.setattr(TruthSliceSupervisor, "_invoke_or_recover", crash_once)
    with pytest.raises(RuntimeError, match="simulated crash"):
        h.run(limited={"codex": soon(40)})
    assert crashed == ["t3-opencode"]
    # Meanwhile opencode looks limited: a fresh pick would now take the last resort. The recorded choice stands.
    h.limit("opencode", "opencode/subq-savant-1.4-free", soon(2))
    outcome, launches, _ = h.run(limited={"codex": soon(40)})
    assert outcome.state == "DONE", outcome
    assert launches == ["opencode"]  # slot 0 replayed from its stored result; slot 1 resumed on the same reviewer
    assert [s["provider"] for s in h.selections()] == ["t3-codex", "t3-opencode"]
    assert len(h.events("reviewer_fallover")) == 1  # the replay does not journal the fallover twice
    assert h.review()["reviewer_selection"]["provider"] == "t3-opencode"


def test_the_single_reviewer_config_reviews_exactly_as_before(tmp_path):
    h = Harness(tmp_path, document=table(review=dict(CODEX)))
    outcome, launches, _ = h.run()
    assert outcome.state == "DONE", outcome
    assert launches == ["claudeAgent", "codex"]
    [selection] = h.selections()
    assert selection["execution_id"] == f"review-{h.task_id}-1"  # the review execution id is unchanged
    reviews = h.store.list_executions(h.task_id)
    assert [row["provider"] for row in reviews if row["role"] == "review"] == ["t3-codex"]
