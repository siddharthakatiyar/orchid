"""Scored implementer routing, checkpoint-and-reroute and credit exhaustion on the T3 engine (roadmap Phase 2).

Everything runs against the fake T3 server in ``tests/providers/t3_fake.py``."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from contracts import ContractValidationError
from contracts.limits import LimitKind, LimitSignal, format_utc, is_credit_exhaustion
from execution.process import LocalProcessRunner
from orchidctl import service
from orchidctl.t3_engine import ENGINE_ALIAS, T3Engine, T3ImplementerSelector, provider_alias
from policy import PolicyStore
from providers.t3_client import Secret
from providers.t3_config import parse_t3_config
from providers.t3_protocol import read_provider_failure
from state import StateStore
from state.availability import AvailabilityState, AvailabilityStore
from supervisor.demo import create_demo_fixture
from supervisor.implementation_routing import (
    ImplementerCandidate,
    checkpoint_ref,
    checkpoint_worktree,
    ranked,
    task_size,
)
from supervisor.provider_wait import ProviderWaitReconciler, RetryAtElapsedProber
from supervisor.supervisor import TruthSliceSupervisor
from tests.orchidctl.test_t3_engine import demo_t3_worker
from tests.providers.t3_fake import TOKEN, FakeT3Server

CLAUDE = {"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"}
CODEX = {"instance_id": "codex", "model": "gpt-6.2-sol"}
OPENCODE = {"instance_id": "opencode", "model": "opencode/subq-savant-1.4-free"}
INSTANCES = [
    {"instance_id": "claudeAgent", "provider_family": "anthropic", "models": ["claude-sonnet-5-5"]},
    {"instance_id": "codex", "provider_family": "openai", "models": ["gpt-6.2-sol", "gpt-6.1"]},
    {"instance_id": "opencode", "provider_family": "subq", "models": ["opencode/subq-savant-1.4-free"]},
]
ALL_ALIASES = [provider_alias(name) for name in ("claudeAgent", "codex", "opencode")]
CLAUDE_KEY = ("t3", "claudeAgent/claude-sonnet-5-5")
CODEX_KEY = ("t3", "codex/gpt-6.2-sol")


def table(implementation=None, review=None, **overrides):
    value = {
        "url": "ws://127.0.0.1:3773/ws", "project_id": "t3-proj", "instances": [dict(item) for item in INSTANCES],
        "roles": {
            "implementation": {"candidates": [dict(CLAUDE), dict(CODEX)], "allow_switch": True}
            if implementation is None else implementation,
            "review": {} if review is None else review,
        },
    }
    value.update(overrides)
    return {"t3": value}


def soon(hours: float) -> datetime:
    return (datetime.now(UTC) + timedelta(hours=hours)).replace(microsecond=0)


# -- configuration ------------------------------------------------------------------------------------------------------


def test_the_single_implementer_form_runs_exactly_as_before():
    engine = T3Engine(parse_t3_config(table(implementation=dict(CLAUDE), review={"candidates": [dict(CODEX)]})),
                      Secret(TOKEN))
    assert engine.implementation_candidates == () and engine.implementer_candidates() == ()
    assert engine.describe().startswith("t3 engine: implementation t3-claudeAgent/claude-sonnet-5-5, review chain")
    options = engine.options_for(SimpleNamespace(root=Path("/nonexistent"), store=None), "p")
    assert "implementation_selector" not in options and options["implementation_provider"] == "t3-claudeAgent"


def test_ranked_policy_allows_only_the_review_switch_in_worker_settings(tmp_path, monkeypatch):
    from orchidctl.worker_settings import WorkerSettings
    engine = T3Engine(parse_t3_config(table()), Secret(TOKEN))
    settings = WorkerSettings(engine, tmp_path)

    async def discover():
        return [dict(instance=i.instance_id, model=m, family=i.provider_family, controls=[])
                for i in engine.config.instances for m in i.models], []

    monkeypatch.setattr(settings, "discover", discover)
    initial = settings.document()["settings"]
    off = dict(initial, review_enabled=False)
    assert settings.document({"previous": initial, "settings": off})["settings"] == off
    restored = WorkerSettings(engine, tmp_path)
    assert not restored.review_enabled() and restored.current is engine
    with pytest.raises(ValueError, match="Ranked"):
        settings.document({"previous": off, "settings": dict(off, timeout=off["timeout"] + 1)})
    assert settings.document({"previous": off, "settings": initial})["settings"] == initial


def test_ranked_implementers_parse_with_priors_and_the_first_is_the_primary():
    document = table(implementation={"allow_switch": True, "candidates": [
        dict(CLAUDE), {**CODEX, "prior": 1.5, "risk": {"high_risk": -3}, "size": {"large": 2}},
    ]})
    config = parse_t3_config(document)
    assert config.role("implementation").instance_id == "claudeAgent" and config.implementation_allow_switch
    engine = T3Engine(config, Secret(TOKEN))
    claude, codex = engine.implementer_candidates()
    assert (claude.provider, claude.rank, claude.prior) == ("t3-claudeAgent", 0, 0.0)
    assert (codex.provider, codex.prior, dict(codex.risk), dict(codex.size)) == ("t3-codex", 1.5, {"high_risk": -3.0},
                                                                                {"large": 2.0})
    assert codex.availability_key == CODEX_KEY
    assert "implementation ranked t3-claudeAgent/claude-sonnet-5-5 -> t3-codex/gpt-6.2-sol" in engine.describe()
    # The derived review chain holds every family, the one that implemented is skipped at review time.
    assert [c.provider for c in engine.reviewer_candidates()] == ["t3-claudeAgent", "t3-codex", "t3-opencode",
                                                                  "t3-claudeAgent"]
    # The last resort is the implementer that produced the candidate.
    assert engine.reviewer_candidates("t3-codex")[-1].provider == "t3-codex"


@pytest.mark.parametrize("implementation, review, message", [
    ({"candidates": [dict(CLAUDE)], **CLAUDE}, None, "either instance_id/model or candidates"),
    ({"allow_switch": True}, None, "candidates must be a non-empty list"),
    ({"candidates": [dict(CLAUDE), dict(CLAUDE)]}, None, "listed twice"),
    ({"candidates": [dict(CLAUDE), {"instance_id": "codex", "model": "gpt-6.1"}]},
     {"candidates": [dict(CODEX)]}, "one instance runs one model"),
    ({"candidates": [{**CLAUDE, "prior": "high"}]}, None, "prior must be a number"),
    ({"candidates": [{**CLAUDE, "risk": {"high_risk": True}}]}, None, "must be a number"),
    ({"candidates": [{**CLAUDE, "speed": 1}]}, None, r"\{instance_id, model\[, prior, risk, size\]\}"),
    ({"candidates": [dict(CLAUDE)], "allow_switch": "yes"}, None, "true or false"),
    ({"candidates": [dict(CLAUDE)]}, {"candidates": [{"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"}]},
     "at least one implementer"),
])
def test_implementer_lists_are_validated(implementation, review, message):
    with pytest.raises(ContractValidationError, match=message):
        parse_t3_config(table(implementation=implementation, review=review))


def test_allow_switch_needs_a_candidates_list_when_built_in_code():
    config = parse_t3_config(table(implementation=dict(CLAUDE), review={"candidates": [dict(CODEX)]}))
    from dataclasses import replace

    with pytest.raises(ContractValidationError, match="allow_switch needs a candidates list"):
        replace(config, implementation_allow_switch=True)


# -- scoring and checkpoints (pure) ------------------------------------------------------------------------------------


def test_scores_add_the_priors_and_ties_keep_the_configured_order():
    a = ImplementerCandidate("t3-a", "a", "m", "fa", rank=0)
    b = ImplementerCandidate("t3-b", "b", "m", "fb", prior=0.0, risk=(("high_risk", 2.0),), rank=1)
    c = ImplementerCandidate("t3-c", "c", "m", "fc", size=(("large", 5.0),), rank=2)
    ordinary_small = {"risk": "ordinary", "owned_files": ["x"]}
    assert [item.provider for item, _ in ranked([a, b, c], ordinary_small)] == ["t3-a", "t3-b", "t3-c"]
    assert [item.provider for item, _ in ranked([a, b, c], {"risk": "high_risk", "owned_files": []})][0] == "t3-b"
    large = {"risk": "high_risk", "owned_files": [f"f{i}" for i in range(11)]}
    assert task_size(large) == "large" and [score for _, score in ranked([a, b, c], large)] == [5.0, 2.0, 0.0]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def test_a_checkpoint_keeps_commits_and_uncommitted_work_without_touching_the_worktree(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "a.py").write_text("one\n")
    git(repo, "add", "a.py")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "first part")
    head = git(repo, "rev-parse", "HEAD")
    (repo / "a.py").write_text("one\ntwo\n")  # modified, not staged
    (repo / "b.py").write_text("new\n")  # untracked
    (repo / ".orchid").mkdir()
    (repo / ".orchid" / "state.json").write_text("{}")  # never captured
    status_before = git(repo, "status", "--porcelain")
    ref = checkpoint_ref("T-1-impl-1")
    checkpoint = checkpoint_worktree(repo, base_sha=base, ref=ref)
    assert checkpoint.head_sha == head and checkpoint.commits == [head]
    assert sorted(checkpoint.changed_files) == ["a.py", "b.py"] and sorted(checkpoint.uncommitted_files) == ["a.py", "b.py"]
    assert git(repo, "rev-parse", ref) == checkpoint.checkpoint_sha != head
    assert git(repo, "show", f"{checkpoint.checkpoint_sha}:a.py") == "one\ntwo"
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == status_before
    assert b"+new" in checkpoint.diff and b".orchid" not in checkpoint.diff
    # Nothing uncommitted: the checkpoint is the branch head itself.
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "rest")
    again = checkpoint_worktree(repo, base_sha=base, ref=checkpoint_ref("T-1-impl-1-r1"))
    assert again.checkpoint_sha == git(repo, "rev-parse", "HEAD") and again.uncommitted_files == []


# -- credit exhaustion: classification and waiting -------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Insufficient Balance", "insufficient_quota", "Your credit balance is too low to access the API",
    "You have reached your spending limit", "credits exhausted", "payment required",
])
def test_credit_wording_is_recognised(text):
    assert is_credit_exhaustion(text)


@pytest.mark.parametrize("failure, credits, usage", [
    ({"class": "provider_error", "message": "402 Insufficient Balance", "code": None}, True, False),
    ({"class": "usage_limit", "message": "insufficient_quota", "resetAt": "2026-12-09T20:00:00Z"}, True, False),
    ({"class": "unknown", "code": "insufficient_quota", "message": "x"}, True, False),
    ({"class": "transport_error", "message": "insufficient balance"}, False, False),
    ({"class": "usage_limit", "message": "Claude usage limit reached", "resetAt": "2026-12-09T20:00:00Z"}, False, True),
    ({"class": "provider_error", "message": "model overloaded"}, False, False),
])
def test_t3_failures_are_read_as_credits_only_from_their_code_or_message(failure, credits, usage):
    read = read_provider_failure({"type": "error", "failure": failure})
    assert read.credits_exhausted is credits and read.is_usage_limit is usage
    if credits:
        assert read.reset_at is None  # a credit balance has no reset time


# -- end to end ----------------------------------------------------------------------------------------------------------


def policy(fixture, providers=ALL_ALIASES):
    test = fixture.ticket["required_tests"][0]["command"]
    return {"allowed_engines": [ENGINE_ALIAS], "allowed_providers": list(providers),
            "test_commands": [" ".join(test[:3])], "max_runtime_seconds": 3600}


def credits_failure(thread):
    async def fail():
        await thread.emit("turn-item.updated", {"id": "turn-item:error-1", "type": "error", "status": "failed", "failure": {
            "class": "provider_error", "message": "Insufficient Balance", "code": None, "retryable": False,
        }})
        await thread.emit("run.updated", {"id": "run-1", "ordinal": 1, "status": "failed"})
    return fail()


def script(fixture, runner, out: dict[str, object]):
    """The demo workers, except: an implementer on an instance in ``out`` writes part of the change (uncommitted) and
    then runs out (a usage limit with a reset, or ``"credits"``). Every prompt is kept in ``prompts``."""

    worker = demo_t3_worker(fixture, runner)
    prompts: list[tuple[str, str]] = []

    async def run(thread, message):
        instance = thread.launch["modelSelection"]["instanceId"]
        prompts.append((instance, message["text"]))
        if '"worker_role": "review"' not in message["text"] and instance in out:
            text = message["text"]
            authority = json.loads(text[text.index("{"): text.index("\n\nRules:")])
            (Path(authority["worktree_path"]) / "greeting.py").write_text("# half done\n")
            await thread.run_started()
            if out[instance] == "credits":
                await credits_failure(thread)
            else:
                await thread.fail_usage_limit(format_utc(out[instance]))  # type: ignore[arg-type]
            return
        await worker(thread, message)

    run.prompts = prompts  # type: ignore[attr-defined]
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
        self.prompts: list[tuple[str, str]] = []

    def limit(self, key: tuple[str, str], until: datetime | None, kind=LimitKind.USAGE_WINDOW) -> None:
        AvailabilityStore(self.store).observe_limit(key[0], LimitSignal(kind, until, "test"), account=key[1],
                                                     observation_key=key[1])

    def run(self, out=None):
        handler = script(self.fixture, self.runner, out or {})
        with FakeT3Server(handler) as server:
            document = json.loads(json.dumps(self.document))
            document["t3"].update(url=server.url, provider_timeout_seconds=60)
            engine = T3Engine(parse_t3_config(document), Secret(TOKEN))
            supervisor = TruthSliceSupervisor(
                self.store, self.fixture.repo, self.fixture.artifacts, **engine.options_for(self.ctx, "truth-slice-demo")
            )
            outcome = supervisor.run(self.fixture.ticket)
            launches = [(launch["modelSelection"]["instanceId"], launch["commandId"]) for launch in server.launches]
        self.prompts = handler.prompts  # type: ignore[attr-defined]
        return outcome, launches

    def artifacts(self, kind: str) -> list[dict]:
        return [a["payload"] for a in self.store.list_artifacts(self.task_id) if a["kind"] == kind]

    def events(self, kind: str) -> list[dict]:
        return [e for e in self.store.list_events(task_id=self.task_id) if e["event_type"] == kind]


def test_a_limit_mid_attempt_checkpoints_and_the_same_attempt_finishes_on_the_next_implementer(tmp_path):
    h = Harness(tmp_path)
    reset = soon(3)
    outcome, launches = h.run(out={"claudeAgent": reset})
    assert outcome.state == "DONE", outcome
    execution_id = f"exec-{h.task_id}-1"
    implementer_launches = [item for item in launches if item[1].startswith("exec-")]
    assert implementer_launches == [("claudeAgent", execution_id), ("codex", f"{execution_id}-r1")]
    # Both families implemented part of the candidate, so the reviewer is the third one.
    assert [item[0] for item in launches if not item[1].startswith("exec-")] == ["opencode"]
    task = h.store.get_task(h.task_id)
    assert len(task["attempts"]) == 1 and task["retry_count"] == 0  # no retry spent, no new attempt
    selections = h.artifacts("implementation_selection")
    assert [(s["slot"], s["provider"], s["attempt_execution_id"]) for s in selections] == [
        (0, "t3-claudeAgent", execution_id), (1, "t3-codex", execution_id)]
    assert selections[1]["skipped"] == [{"provider": "t3-claudeAgent", "model": "claude-sonnet-5-5", "score": 0.0,
                                         "reason": "already_tried_this_attempt"}]
    assert selections[1]["rerouted_from"][0]["failure_reason"] == "t3_usage_limit"
    [checkpoint] = h.artifacts("implementation_checkpoint")
    assert checkpoint["execution_id"] == execution_id and checkpoint["uncommitted_files"] == ["greeting.py"]
    assert checkpoint["limit_kind"] == "usage_window" and checkpoint["checkpoint_ref"].startswith("refs/orchid/checkpoints/")
    assert git(h.fixture.repo, "show", f"{checkpoint['checkpoint_sha']}:greeting.py") == "# half done"
    # The second implementer was told what the first left, in a new thread.
    codex_prompt = next(text for instance, text in h.prompts if instance == "codex")
    authority = json.loads(codex_prompt[codex_prompt.index("{"): codex_prompt.index("\n\nRules:")])
    assert authority["checkpoint"]["uncommitted_files"] == ["greeting.py"]
    assert authority["checkpoint"]["previous_workers"] == [
        {"provider": "t3-claudeAgent", "model": "claude-sonnet-5-5", "stopped_by": "usage_window"}]
    assert "Do not start over" in codex_prompt
    [rerouted] = h.events("implementer_rerouted")
    assert rerouted["details"]["from"] == {"provider": "t3-claudeAgent", "model": "claude-sonnet-5-5"}
    assert rerouted["details"]["to"] == {"provider": "t3-codex", "model": "gpt-6.2-sol"}
    assert rerouted["details"]["why"] == "t3_usage_limit"
    assert AvailabilityStore(h.store).get(*CLAUDE_KEY).retry_at == reset
    # F.R.I.D.A.Y. sees the reroute as a RUNNING -> RUNNING change with a readable reason.
    page = service.event_page(SimpleNamespace(store=h.store), h.task_id)["events"]
    reasons = [e["payload"].get("reason") or "" for e in page if e["type"] == "state_changed"]
    assert any(reason.startswith("rerouted from t3-claudeAgent/claude-sonnet-5-5 (t3_usage_limit) to t3-codex")
               for reason in reasons), reasons


def test_without_allow_switch_a_limit_waits_in_provider_wait_as_before(tmp_path):
    document = table(implementation={"candidates": [dict(CLAUDE), dict(CODEX)]})  # allow_switch defaults to false
    h = Harness(tmp_path, document=document)
    outcome, launches = h.run(out={"claudeAgent": soon(3)})
    assert outcome.state == "PROVIDER_WAIT", outcome
    assert [item[0] for item in launches] == ["claudeAgent"]
    assert outcome.reason == "provider_wait:t3-claudeAgent:limited"
    assert h.artifacts("implementation_checkpoint") == [] and h.events("implementer_rerouted") == []


def test_a_limited_implementer_is_skipped_before_dispatch_by_the_live_tracker(tmp_path):
    h = Harness(tmp_path)
    reset = soon(5)
    h.limit(CLAUDE_KEY, reset)
    outcome, launches = h.run()
    assert outcome.state == "DONE", outcome
    assert [item[0] for item in launches] == ["codex", "opencode"]  # claude, still limited, is skipped as reviewer too
    [selection] = h.artifacts("implementation_selection")
    assert selection["provider"] == "t3-codex" and selection["skipped"] == [
        {"provider": "t3-claudeAgent", "model": "claude-sonnet-5-5", "score": 0.0, "reason": "usage_limited",
         "retry_at": format_utc(reset)}]
    assert h.events("implementer_rerouted") == []


def test_credit_exhaustion_mid_attempt_reroutes_marks_the_instance_and_says_top_up(tmp_path):
    h = Harness(tmp_path)
    outcome, launches = h.run(out={"claudeAgent": "credits"})
    assert outcome.state == "DONE", outcome
    assert [item[0] for item in launches][:2] == ["claudeAgent", "codex"]
    record = AvailabilityStore(h.store).get(*CLAUDE_KEY)
    assert record.status is AvailabilityState.CREDITS_EXHAUSTED and record.retry_at is None
    [event] = h.events("provider_credits_exhausted")
    assert event["details"]["action"] == "top_up" and "orchidctl topped-up t3-claudeAgent" in event["details"]["reason"]
    [checkpoint] = h.artifacts("implementation_checkpoint")
    assert checkpoint["limit_kind"] == "credits_exhausted" and checkpoint["failure_reason"] == "t3_credits_exhausted"
    page = service.event_page(SimpleNamespace(store=h.store), h.task_id)["events"]
    assert any("credits exhausted on t3-claudeAgent" in (e["payload"].get("reason") or "") for e in page)


def test_a_task_parked_on_exhausted_credits_is_never_probed_and_resumes_on_a_confirmed_top_up(tmp_path):
    h = Harness(tmp_path, document=table(implementation={"candidates": [dict(CLAUDE), dict(CODEX)]}))
    outcome, _ = h.run(out={"claudeAgent": "credits"})  # no switching: wait, as before
    assert outcome.state == "PROVIDER_WAIT" and outcome.reason == "provider_wait:t3-claudeAgent:credits_exhausted"
    later = [datetime.now(UTC) + timedelta(days=2)]  # far past every credit probe schedule
    availability = AvailabilityStore(h.store, clock=lambda: later[0])
    reconciler = ProviderWaitReconciler(availability, RetryAtElapsedProber())
    report = reconciler.tick()
    assert report.probes == [] and report.released == [] and report.still_waiting == [h.task_id]
    assert availability.list_probes("t3-claudeAgent") == []  # never a paid real attempt as a probe
    assert h.store.get_task(h.task_id)["state"] == "PROVIDER_WAIT"
    other = ("t3", "other/m")
    h.limit(other, soon(3))
    document = service.topped_up(h.ctx, "t3-claudeAgent")
    assert sorted(document["released"]) == ["t3-claudeAgent/default", "t3/claudeAgent/claude-sonnet-5-5"]
    assert availability.get("t3-claudeAgent").source == "owner_topped_up"
    assert availability.get(*other).status is AvailabilityState.LIMITED  # not out of credit: untouched
    assert reconciler.tick().released == [h.task_id]
    assert h.store.get_task(h.task_id)["state"] == "READY"
    assert service.topped_up(h.ctx, "t3-claudeAgent")["released"] == []


def test_an_exhausted_instance_stays_out_until_the_owner_confirms_a_top_up(tmp_path):
    h = Harness(tmp_path)
    h.limit(CLAUDE_KEY, None, kind=LimitKind.CREDITS_EXHAUSTED)
    with FakeT3Server(script(h.fixture, h.runner, {})) as server:
        document = json.loads(json.dumps(h.document))
        document["t3"].update(url=server.url, provider_timeout_seconds=60)
        engine = T3Engine(parse_t3_config(document), Secret(TOKEN))
        supervisor = TruthSliceSupervisor(h.store, h.fixture.repo, h.fixture.artifacts,
                                          **engine.options_for(h.ctx, "truth-slice-demo"))
        supervisor.availability.clock = lambda: datetime.now(UTC) + timedelta(days=3)  # past every probe schedule
        outcome = supervisor.run(h.fixture.ticket)
        launches = [launch["modelSelection"]["instanceId"] for launch in server.launches]
    assert outcome.state == "DONE", outcome
    assert launches[0] == "codex"
    [selection] = h.artifacts("implementation_selection")
    assert selection["skipped"][0]["reason"] == "credits_exhausted"


def test_when_every_implementer_runs_out_the_task_waits_for_the_one_that_comes_back_first(tmp_path):
    h = Harness(tmp_path)
    reset = soon(2)
    outcome, launches = h.run(out={"claudeAgent": "credits", "codex": reset})
    assert [item[0] for item in launches] == ["claudeAgent", "codex"]
    assert outcome.state == "PROVIDER_WAIT", outcome
    assert outcome.reason == "provider_wait:t3-codex:limited"  # the usage window, not the empty account
    [event] = h.events("implementer_unavailable")
    assert [item["provider"] for item in event["details"]["tried"]] == ["t3-claudeAgent", "t3-codex"]
    assert len(h.artifacts("implementation_checkpoint")) == 2
    assert AvailabilityStore(h.store).task_open_waits(h.task_id) == [("t3-codex", "default")]


def test_with_no_implementer_ready_nothing_is_launched_and_the_task_waits_for_the_first_reset(tmp_path):
    h = Harness(tmp_path)
    early = soon(2)
    h.limit(CLAUDE_KEY, soon(6))
    h.limit(CODEX_KEY, early)
    outcome, launches = h.run()
    assert launches == []
    assert outcome.state == "PROVIDER_WAIT", outcome
    assert outcome.reason == "provider_wait:t3-codex:limited"
    record = AvailabilityStore(h.store).get("t3-codex")
    assert record.retry_at == early
    assert h.store.get_task(h.task_id)["retry_count"] == 0


def test_with_every_implementer_refused_by_policy_the_task_blocks_for_a_human(tmp_path):
    h = Harness(tmp_path, providers=[provider_alias("opencode")])
    outcome, launches = h.run()
    assert launches == []
    assert outcome.state == "BLOCKED" and outcome.reason == "no_implementer_available"
    [event] = h.events("implementer_unavailable")
    assert all(item["reason"].startswith("policy_refused:") for item in event["details"]["skipped"])


def test_an_api_billed_implementer_is_never_selected_without_the_policy_allowing_the_spend():
    api = ImplementerCandidate("t3-paid", "paid", "m", "fa", billing_mode="api", rank=0)
    plan = ImplementerCandidate("t3-plan", "plan", "m", "fb", rank=1)
    availability = SimpleNamespace(now=lambda: datetime.now(UTC), get=lambda *key: SimpleNamespace(
        status="available", retry_at=None, next_probe_at=None))
    selector = SimpleNamespace(refusal=lambda candidate, task: None)  # even a selector that forgot the policy
    fake = SimpleNamespace(availability=availability, implementation_selector=selector)
    chosen, skipped = TruthSliceSupervisor._select_implementer(fake, {"risk": "ordinary"}, [api, plan], set())
    assert chosen[0] is plan and skipped == [
        {"provider": "t3-paid", "model": "m", "score": 0.0, "reason": "api_billing_needs_approval"}]
    selector.refusal = lambda candidate, task: "policy_refused:paid_api_spend_needs_grant"
    chosen, skipped = TruthSliceSupervisor._select_implementer(fake, {"risk": "ordinary"}, [api], set())
    assert chosen is None and skipped[0]["reason"] == "api_billing_needs_approval:policy_refused:paid_api_spend_needs_grant"


def test_the_submission_decides_allow_switch_and_narrows_the_implementers(tmp_path):
    engine = T3Engine(parse_t3_config(table(implementation={"candidates": [dict(CLAUDE), dict(CODEX)]})), Secret(TOKEN))
    contracts: dict[str, dict] = {
        "a": {"execution_api": {"provider": {"constraints": {"allow_switch": True, "allowed_providers": ["t3_codex"]}}}},
        "b": {"execution_api": {"provider": {"constraints": {"denied_models": ["gpt_6_2_sol"]}}}},
        "c": {"task_id": "c"},
    }
    store = SimpleNamespace(get_task=lambda task_id: {"contract": contracts[task_id]})
    selector = T3ImplementerSelector(engine, SimpleNamespace(get=lambda alias: None), SimpleNamespace(store=store), "p")
    claude, codex = engine.implementer_candidates()
    assert selector.allow_switch({"task_id": "a"}) is True
    assert selector.allow_switch({"task_id": "b"}) is False and selector.allow_switch({"task_id": "c"}) is False
    assert selector.refusal(claude, {"task_id": "a"}) == "constraint:provider_not_allowed"
    assert selector.refusal(codex, {"task_id": "a"}) == "provider_not_registered"  # past the constraints
    assert selector.refusal(codex, {"task_id": "b"}) == "constraint:model_denied"


def test_a_reviewer_out_of_credit_is_skipped_whatever_the_time(tmp_path):
    document = table(implementation=dict(CLAUDE), review={"candidates": [dict(CODEX), dict(OPENCODE)]})
    h = Harness(tmp_path, document=document)
    h.limit(CODEX_KEY, None, kind=LimitKind.CREDITS_EXHAUSTED)
    outcome, launches = h.run()
    assert outcome.state == "DONE", outcome
    assert [item[0] for item in launches] == ["claudeAgent", "opencode"]
    assert h.artifacts("implementation_selection") == []  # the single implementer form records nothing new
    [selection] = h.artifacts("review_selection")
    assert selection["skipped"] == [{"provider": "t3-codex", "model": "gpt-6.2-sol", "independence": "different_family",
                                     "reason": "credits_exhausted"}]


def test_a_restart_mid_reroute_resumes_the_recorded_implementer_from_the_same_checkpoint(tmp_path, monkeypatch):
    h = Harness(tmp_path)
    original = TruthSliceSupervisor._invoke_or_recover
    crashed = []

    def crash_once(self, task, *, attempt_id, request):
        if request.worker.execution_id.endswith("-r1") and request.worker.role != "review" and not crashed:
            crashed.append(request.provider_name)
            raise RuntimeError("simulated crash after the next implementer was chosen")
        return original(self, task, attempt_id=attempt_id, request=request)

    monkeypatch.setattr(TruthSliceSupervisor, "_invoke_or_recover", crash_once)
    with pytest.raises(RuntimeError, match="simulated crash"):
        h.run(out={"claudeAgent": soon(3)})
    assert crashed == ["t3-codex"]
    [before] = h.artifacts("implementation_checkpoint")
    # Meanwhile codex looks limited: a fresh pick would now choose nobody. The recorded choice stands.
    h.limit(CODEX_KEY, soon(2))
    outcome, launches = h.run(out={"claudeAgent": soon(3)})
    assert outcome.state == "DONE", outcome
    assert [item[0] for item in launches if item[1].startswith("exec-")] == ["codex"]  # slot 0 replayed from its result
    assert h.artifacts("implementation_checkpoint") == [before]  # never retaken
    assert len(h.events("implementer_rerouted")) == 1


# -- review findings ----------------------------------------------------------------------------------------------------


def test_a_limited_implementer_the_policy_refuses_is_no_wait_target_so_the_task_blocks(tmp_path):
    """Out of credit (or limited) and refused by policy: waiting for it to recover would never let it run."""

    h = Harness(tmp_path, providers=[provider_alias("opencode")])
    h.limit(CLAUDE_KEY, None, kind=LimitKind.CREDITS_EXHAUSTED)
    h.limit(CODEX_KEY, soon(1))
    outcome, launches = h.run()
    assert launches == []
    assert outcome.state == "BLOCKED" and outcome.reason == "no_implementer_available", outcome
    assert AvailabilityStore(h.store).task_open_waits(h.task_id) == []


def test_an_api_billed_limited_implementer_is_no_wait_target():
    paid = ImplementerCandidate("t3-paid", "paid", "m", "fa", availability_key=("t3", "paid/m"), billing_mode="api")
    until = datetime.now(UTC) + timedelta(hours=1)
    record = SimpleNamespace(status="limited", retry_at=until, next_probe_at=None)
    availability = SimpleNamespace(now=lambda: datetime.now(UTC), get=lambda *key: record)
    fake = SimpleNamespace(availability=availability,
                           implementation_selector=SimpleNamespace(refusal=lambda candidate, task: None))
    assert TruthSliceSupervisor._implementer_waits(fake, {"risk": "ordinary"}, [paid], set()) == []


def test_after_reroutes_the_task_waits_for_a_limited_untried_implementer_that_comes_back_sooner(tmp_path):
    h = Harness(tmp_path)
    reset = soon(1)
    h.limit(CODEX_KEY, reset)
    outcome, launches = h.run(out={"claudeAgent": "credits"})
    assert [item[0] for item in launches] == ["claudeAgent"]
    assert outcome.state == "PROVIDER_WAIT", outcome
    assert outcome.reason == "provider_wait:t3-codex:limited"  # not the empty account, which only a top-up ends
    assert AvailabilityStore(h.store).task_open_waits(h.task_id) == [("t3-codex", "default")]
    assert AvailabilityStore(h.store).get("t3-codex").retry_at == reset


def test_a_checkpoint_of_the_same_worktree_has_the_same_sha_whatever_the_time(tmp_path):
    import time

    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "a.py").write_text("uncommitted\n")
    first = checkpoint_worktree(repo, base_sha=base, ref=checkpoint_ref("T-1-impl-1"))
    time.sleep(1.1)  # commit-tree stamps the current second unless the dates are pinned
    second = checkpoint_worktree(repo, base_sha=base, ref=checkpoint_ref("T-1-impl-1"))
    assert first.checkpoint_sha == second.checkpoint_sha != git(repo, "rev-parse", "HEAD")


def test_a_crash_between_writing_and_recording_a_checkpoint_recovers_on_restart(tmp_path, monkeypatch):
    import time

    class Crash(Exception):  # not one the checkpoint step handles: the process dies here
        pass

    h = Harness(tmp_path)
    original = StateStore.record_artifact
    crashed: list[str] = []

    def crash_once(self, *args, **kwargs):
        if str(kwargs.get("artifact_id", "")).startswith("implementation-checkpoint-") and not crashed:
            crashed.append(kwargs["artifact_id"])
            raise Crash("simulated crash after checkpoint.json was written")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(StateStore, "record_artifact", crash_once)
    reset = soon(3)
    with pytest.raises(Crash):
        h.run(out={"claudeAgent": reset})
    assert crashed
    time.sleep(1.1)
    outcome, launches = h.run(out={"claudeAgent": reset})
    assert outcome.state == "DONE", outcome
    [checkpoint] = h.artifacts("implementation_checkpoint")
    assert git(h.fixture.repo, "show", f"{checkpoint['checkpoint_sha']}:greeting.py") == "# half done"


def test_a_report_from_an_earlier_slot_of_the_attempt_is_not_accepted(tmp_path, monkeypatch):
    import dataclasses

    import supervisor.supervisor as supervisor_module

    h = Harness(tmp_path)
    original = supervisor_module.validate_worker_output
    execution_id = f"exec-{h.task_id}-1"

    def stale(value):
        output = original(value)
        if output.execution_id == f"{execution_id}-r1":
            return dataclasses.replace(output, execution_id=execution_id)  # what slot 0 would have written
        return output

    monkeypatch.setattr(supervisor_module, "validate_worker_output", stale)
    h.run(out={"claudeAgent": soon(3)})
    verification = next(a for a in h.store.list_artifacts(h.task_id) if a["id"] == f"verification-{execution_id}")
    payload = json.loads(Path(verification["path"]).read_text())
    [check] = [item for item in payload["checks"] if item["name"] == "worker_report"]
    assert check["passed"] is False


@pytest.mark.parametrize("provider, account", [
    ("t3-claudeAgent", None), ("t3-claudeAgent", "default"), ("t3", "claudeAgent/claude-sonnet-5-5"),
])
def test_topped_up_clears_both_records_of_the_instance_however_it_is_named(tmp_path, provider, account):
    h = Harness(tmp_path)
    availability = AvailabilityStore(h.store)
    h.limit(("t3-claudeAgent", "default"), None, kind=LimitKind.CREDITS_EXHAUSTED)
    h.limit(CLAUDE_KEY, None, kind=LimitKind.CREDITS_EXHAUSTED)
    h.limit(CODEX_KEY, None, kind=LimitKind.CREDITS_EXHAUSTED)
    document = service.topped_up(h.ctx, provider, account)
    assert sorted(document["released"]) == ["t3-claudeAgent/default", "t3/claudeAgent/claude-sonnet-5-5"]
    assert availability.get("t3-claudeAgent").status is AvailabilityState.AVAILABLE
    assert availability.get(*CLAUDE_KEY).status is AvailabilityState.AVAILABLE
    assert availability.get(*CODEX_KEY).status is AvailabilityState.CREDITS_EXHAUSTED  # another instance: untouched


@pytest.mark.parametrize("text", [
    "billing_hard_limit_reached", "out_of_credits", "credit_balance_too_low", "payment_required",
    "credits_exhausted", "exceeded_your_current_quota", "spending_limit_reached", "budget_exceeded",
])
def test_underscored_credit_codes_are_recognised(text):
    assert is_credit_exhaustion(text)
