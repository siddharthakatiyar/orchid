"""Shared fixtures for the availability tests: a fake clock, a counting prober, manual parking."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from contracts import AdapterIdentity, ProviderRequest, WorkerInput
from contracts.limits import LimitSignal
from providers import (
    AdapterStatus,
    DeterministicMockProvider,
    OutcomeClassificationContext,
    RawAdapterOutcome,
    classify_adapter_outcome,
)
from state.availability import ProbeResult
from supervisor.provider_wait import ProbeOutcome

T0 = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
JITTER = 120.0  # inside the 60-180 s policy window; fixed so tests are exact
PROVIDER = "mock_b_provider"  # the implementation provider of the mock_a profile
EVIDENCE = {"kind": "execution_result", "id": "seed", "sha256": "0" * 64, "git_sha": None, "path": None}


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, **delta) -> datetime:
        self.current += timedelta(**delta)
        return self.current

    def set(self, value: datetime) -> None:
        self.current = value


class ScriptedProber:
    """Returns scripted results and records the clock time of every probe."""

    def __init__(self, clock: FakeClock, results=()) -> None:
        self.clock = clock
        self.results = list(results)
        self.calls: list[tuple[datetime, str, str]] = []
        self.balance_providers: frozenset[str] = frozenset()

    def has_balance_endpoint(self, provider: str) -> bool:
        return provider in self.balance_providers

    def probe(self, provider: str, account: str) -> ProbeOutcome:
        self.calls.append((self.clock.now(), provider, account))
        if self.results:
            return self.results.pop(0)
        return ProbeOutcome(ProbeResult.OK, cost_usd=0.0001)


def limited(signal: LimitSignal) -> ProbeOutcome:
    return ProbeOutcome(ProbeResult.LIMITED, signal, 0.0001)


def provider_request(tmp_path: Path | None = None) -> ProviderRequest:
    root = tmp_path or Path(".")
    worker = WorkerInput(
        execution_id="exec-limit",
        task={"contract_version": "1", "task_id": "CP-LIMIT", "revision": 1},
        repository_path=root,
        worktree_path=root,
        context_packet={"manifest_id": "ctx-limit"},
        permitted_tools=(),
        timeout_seconds=1,
        maximum_attempts=2,
        input_sha="a" * 40,
    )
    return ProviderRequest("invoke-limit", worker, "configured-provider")


def classify(status: AdapterStatus, signal: LimitSignal | None):
    identity = AdapterIdentity(
        "configured-provider", "configured-independence", "adapter/v1",
        frozenset({"cheap"}), {"cheap": "configured-model"},
    )
    raw = RawAdapterOutcome(
        status, "2026-08-31T00:00:00Z", "2026-08-31T00:00:01Z", limit_signal=signal
    )
    return classify_adapter_outcome(
        raw, identity, OutcomeClassificationContext(provider_request(), "adapter/v1")
    )


def limited_mock_factory(clock: FakeClock):
    """An adapter factory whose mock provider reads the fake clock (for relative resets)."""

    def factory(identity, plan):
        return DeterministicMockProvider(
            name=identity.provider_alias,
            provider_org=identity.independence_group,
            model=identity.native_model_id,
            plan=plan,
            clock=clock.now,
        )

    return factory
