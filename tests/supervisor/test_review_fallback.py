"""``supervisor.review_fallback`` with deterministic mock providers: the generic reviewer chain, independent of T3."""

from __future__ import annotations

from providers import DeterministicMockProvider, ProviderGateway, ProviderRegistry
from execution.process import LocalProcessRunner
from state import StateStore
from state.availability import AvailabilityStore
from supervisor.demo import create_demo_fixture
from supervisor.review_fallback import DIFFERENT_FAMILY, SAME_FAMILY_LAST_RESORT, ReviewerCandidate, is_provider_outage
from supervisor.supervisor import TruthSliceSupervisor

LIMITED_PLAN = {"summary": "limited", "outcome": "RATE_LIMITED", "failure_reason": "usage_limit",
                "limit_kind": "usage_window", "retry_after_seconds": 3600}


class Selector:
    def __init__(self, *candidates: ReviewerCandidate, refused: dict[str, str] | None = None) -> None:
        self._candidates = candidates
        self._refused = refused or {}

    def candidates(self):
        return self._candidates

    def refusal(self, candidate):
        return self._refused.get(candidate.provider)


def candidate(provider: str, org: str, independence: str = DIFFERENT_FAMILY) -> ReviewerCandidate:
    return ReviewerCandidate(provider, provider, "m", org, independence, (provider, "default"))


def build(tmp_path, reviewers: dict[str, tuple[str, dict]], selector: Selector):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    runner = LocalProcessRunner(tmp_path / "logs")
    registry = ProviderRegistry()
    registry.register("worker", DeterministicMockProvider("worker", "alpha", process_runner=runner, plan=fixture.worker_plan))
    for name, (org, plan) in reviewers.items():
        registry.register(name, DeterministicMockProvider(name, org, process_runner=runner, plan=plan or fixture.review_plan))
    supervisor = TruthSliceSupervisor(
        store, fixture.repo, fixture.artifacts, implementation_plan=fixture.worker_plan, review_plan=fixture.review_plan,
        gateway=ProviderGateway(registry), implementation_provider="worker", review_provider=next(iter(reviewers)),
        provider_timeout_seconds=20, review_selector=selector,
    )
    return fixture, store, supervisor


def test_only_a_provider_limit_is_an_outage():
    assert is_provider_outage({"status": "provider_failed", "failure_kind": "provider_quota"})
    for kind in ("provider_unavailable", "unknown_provider_failure", "timeout", "invalid_output", None):
        assert not is_provider_outage({"status": "provider_failed", "failure_kind": kind})
    assert not is_provider_outage({"status": "succeeded", "failure_kind": None})


def test_a_limited_reviewer_falls_over_and_the_supervisor_records_the_limit(tmp_path):
    selector = Selector(candidate("busy", "beta"), candidate("spare", "gamma"))
    fixture, store, supervisor = build(tmp_path, {"busy": ("beta", LIMITED_PLAN), "spare": ("gamma", {})}, selector)
    outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "DONE", outcome
    task_id = fixture.ticket["task_id"]
    reviews = [row for row in store.list_executions(task_id) if row["role"] == "review"]
    assert [(row["provider"], row["status"]) for row in reviews] == [("busy", "provider_failed"), ("spare", "succeeded")]
    assert store.get_task(task_id)["retry_count"] == 0
    assert AvailabilityStore(store).get("busy", "default").status.value == "limited"


def test_a_refused_candidate_is_skipped(tmp_path):
    selector = Selector(candidate("nope", "beta"), candidate("spare", "gamma"), refused={"nope": "policy_refused:provider"})
    fixture, store, supervisor = build(tmp_path, {"nope": ("beta", {}), "spare": ("gamma", {})}, selector)
    assert supervisor.run(fixture.ticket).state == "DONE"
    reviews = [row["provider"] for row in store.list_executions(fixture.ticket["task_id"]) if row["role"] == "review"]
    assert reviews == ["spare"]


def test_a_same_organisation_reviewer_is_refused_unless_it_is_the_recorded_last_resort(tmp_path):
    fixture, _, supervisor = build(tmp_path / "plain", {"twin": ("alpha", {})}, Selector(candidate("twin", "alpha")))
    outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "BLOCKED" and outcome.reason == "reviewer_not_independent", outcome

    selector = Selector(candidate("twin", "alpha", SAME_FAMILY_LAST_RESORT))
    fixture, store, supervisor = build(tmp_path / "last", {"twin": ("alpha", {})}, selector)
    outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "DONE", outcome
