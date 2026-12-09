"""The ``PROVIDER_WAIT`` reconciler and the live availability view for routing.

A task that hits a provider limit is parked in ``PROVIDER_WAIT`` by the supervisor (see
``TruthSliceSupervisor._park_for_provider_limit``). ``ProviderWaitReconciler`` is what brings it
back, with no human action:

* It acts only on keys that have a waiting task, and only while the control mode is ``RUNNING``.
* It never probes before ``retry_at``. ``AvailabilityStore.begin_probe`` enforces that, so even a
  buggy caller cannot spend a probe early.
* A probe runs at ``retry_at`` plus 1 to 3 minutes of jitter when the reset time is known, on an
  exponential backoff (30 s up to 15 min) when it is not, and on the credit schedule (15 min,
  30 min, 1 h) when credits are exhausted and the prober can check them for free (a balance
  endpoint). ``RetryAtElapsedProber``, whose probe is a real attempt, never probes exhausted
  credits: those wait for the owner's top-up (``AvailabilityStore.confirm_topped_up``). The
  schedule lives in the database, so a restart neither re-rolls the jitter nor probes sooner.
* Probes for one key are serialized, however many tasks wait on it.
* When a probe succeeds the key becomes ``available`` and waiting tasks are released gradually in
  priority order through a token bucket per key, as ``PROVIDER_WAIT -> READY``. That transition
  does not consume a task retry. The supervisor then dispatches them as for any READY task.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from config import AvailabilityRecord, AvailabilityStatus, AvailabilityView, RoutingReasonCode
from contracts.limits import LimitKind, LimitSignal, format_utc
from providers.outcome import AdapterStatus, RawAdapterOutcome
from state import NotFoundError, StateStoreError, TaskState
from state.availability import (
    DEFAULT_ACCOUNT,
    AvailabilityState,
    AvailabilityStore,
    ProbeResult,
    ProviderAvailability,
)

ACTOR = "provider_reconciler"


@dataclass(frozen=True)
class ProbeOutcome:
    result: ProbeResult
    signal: LimitSignal | None = None
    cost_usd: float | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)


class ProviderProber(Protocol):
    """Runs one cheap probe for one provider account. Implementations must be side-effect-light.

    ``has_balance_endpoint`` is optional: a provider with a balance API can be polled every
    15 minutes instead of paying for a 1-token call.
    """

    def probe(self, provider: str, account: str) -> ProbeOutcome: ...


class RawOutcomeProber:
    """Adapt an adapter-level probe call (returning ``RawAdapterOutcome``) to ``ProviderProber``."""

    def __init__(
        self,
        invoke: Callable[[str, str], RawAdapterOutcome],
        *,
        balance_endpoint_providers: frozenset[str] = frozenset(),
        cost_usd: float | None = None,
    ) -> None:
        self._invoke = invoke
        self._balance = balance_endpoint_providers
        self._cost = cost_usd

    # Its probe is an adapter call, which may be billed: exhausted credits are probed only through a balance endpoint.
    probes_exhausted_credits = False

    def has_balance_endpoint(self, provider: str) -> bool:
        return provider in self._balance

    def probe(self, provider: str, account: str) -> ProbeOutcome:
        raw = self._invoke(provider, account)
        if raw.adapter_status is AdapterStatus.COMPLETED:
            return ProbeOutcome(ProbeResult.OK, cost_usd=self._cost)
        if raw.adapter_status in {AdapterStatus.RATE_LIMITED, AdapterStatus.CAPACITY_EXHAUSTED}:
            kind = (
                LimitKind.RATE_LIMIT
                if raw.adapter_status is AdapterStatus.RATE_LIMITED
                else LimitKind.USAGE_WINDOW
            )
            signal = raw.limit_signal or LimitSignal(kind, None, "probe")
            return ProbeOutcome(ProbeResult.LIMITED, signal, self._cost, {"adapter_status": raw.adapter_status.value})
        return ProbeOutcome(
            ProbeResult.FAILED, None, self._cost,
            {"adapter_status": raw.adapter_status.value, "error": raw.safe_error_code},
        )


class RetryAtElapsedProber:
    """Prober for providers with no balance or probe endpoint (roadmap 7.4).

    The probe is the next real attempt: once the reconciler is allowed to probe at all (never before
    ``retry_at``, enforced by ``AvailabilityStore.begin_probe``), this reports the provider as
    available and releases the task to ``READY``. If the real attempt hits the limit again, the
    supervisor re-parks it with the new signal. It makes no network call and costs nothing.
    """

    # Its "probe" is a real attempt, which on an API-billed account spends money. Exhausted credits are therefore never
    # probed this way (owner decision 12: never spend money without asking): they wait for the owner's top-up
    # (``orchidctl topped-up``) or for a prober with a free balance endpoint.
    probes_exhausted_credits = False

    def has_balance_endpoint(self, provider: str) -> bool:
        return False

    def probe(self, provider: str, account: str) -> ProbeOutcome:
        return ProbeOutcome(ProbeResult.OK, detail={"prober": "retry_at_elapsed"})


@dataclass
class TickReport:
    skipped: str | None = None
    probes: list[dict[str, Any]] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
    still_waiting: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class _TokenBucket:
    def __init__(self, capacity: int, interval_seconds: float, now: datetime) -> None:
        self.capacity = float(capacity)
        self.interval = interval_seconds
        self.tokens = float(capacity)
        self.updated = now

    def take(self, now: datetime) -> bool:
        elapsed = max((now - self.updated).total_seconds(), 0.0)
        self.updated = now
        self.tokens = min(self.capacity, self.tokens + elapsed / self.interval)
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class ProviderWaitReconciler:
    """Wake ``PROVIDER_WAIT`` tasks when their provider is usable again."""

    def __init__(
        self,
        availability: AvailabilityStore,
        prober: ProviderProber,
        *,
        resume: Callable[[Mapping[str, Any]], None] | None = None,
        release_burst: int = 2,
        release_interval_seconds: float = 30.0,
    ) -> None:
        if release_burst < 1 or release_interval_seconds <= 0:
            raise ValueError("release_burst must be >= 1 and release_interval_seconds > 0")
        self.availability = availability
        self.store = availability.store
        self.prober = prober
        self.resume = resume
        self._burst = release_burst
        self._interval = release_interval_seconds
        self._buckets: dict[tuple[str, str], _TokenBucket] = {}

    def recover(self) -> list[str]:
        """Run once at startup: abandon probes a crash left half-finished."""

        return self.availability.recover_probes()

    def tick(self) -> TickReport:
        report = TickReport()
        mode = self.store.get_control_mode()["mode"]
        if mode != "RUNNING":
            report.skipped = f"control_mode:{mode}"
            return report
        for provider, account in self.availability.waiting_keys():
            try:
                self._service_key(provider, account, report)
            except StateStoreError as exc:
                report.errors.append(f"{provider}/{account}: {exc}")
        return report

    # -- one key ---------------------------------------------------------------------------
    def _service_key(self, provider: str, account: str, report: TickReport) -> None:
        record = self.availability.get(provider, account)
        if record.status is AvailabilityState.CREDITS_EXHAUSTED and not self._may_probe_credits(provider):
            # No free way to learn that credits are back: nothing is probed and nothing is released until the owner
            # confirms a top-up (the record then reads available, and the waiting tasks are released below).
            report.still_waiting.extend(w["task_id"] for w in self.availability.open_waits(provider, account))
            return
        if record.status is not AvailabilityState.AVAILABLE:
            reason = (record.limit_kind.value if record.limit_kind else "unknown") + ":scheduled"
            probe_id = self.availability.begin_probe(provider, account, reason=reason)
            if probe_id is not None:
                record = self._run_probe(probe_id, provider, account, record, report)
        if record.status is AvailabilityState.AVAILABLE:
            self._release(provider, account, record, report)
        else:
            report.still_waiting.extend(w["task_id"] for w in self.availability.open_waits(provider, account))

    def _may_probe_credits(self, provider: str) -> bool:
        """A credit exhaustion is probed only through a free balance endpoint, or by a prober that explicitly says its
        probe costs nothing (``probes_exhausted_credits = True``). Any other probe may be a billable real call against an
        empty account, so the default is never to probe."""

        balance = getattr(self.prober, "has_balance_endpoint", None)
        if callable(balance) and balance(provider):
            return True
        return getattr(self.prober, "probes_exhausted_credits", False) is True

    def _run_probe(
        self, probe_id: str, provider: str, account: str, record: ProviderAvailability, report: TickReport
    ) -> ProviderAvailability:
        try:
            outcome = self.prober.probe(provider, account)
        except Exception as exc:  # a failing probe is a recorded result, not a crashed reconciler
            outcome = ProbeOutcome(ProbeResult.FAILED, detail={"error": type(exc).__name__})
        signal = outcome.signal
        if outcome.result is ProbeResult.LIMITED and signal is None:
            signal = LimitSignal(record.limit_kind or LimitKind.RATE_LIMIT, None, "probe")
        balance = getattr(self.prober, "has_balance_endpoint", None)
        updated = self.availability.finish_probe(
            probe_id,
            outcome.result,
            signal=signal,
            cost_usd=outcome.cost_usd,
            detail=outcome.detail,
            balance_endpoint=bool(balance(provider)) if callable(balance) else False,
        )
        report.probes.append({"provider": provider, "account": account, "probe_id": probe_id,
                              "result": outcome.result.value})
        return updated

    def _release(
        self, provider: str, account: str, record: ProviderAvailability, report: TickReport
    ) -> None:
        now = self.availability.now()
        bucket = self._buckets.setdefault((provider, account), _TokenBucket(self._burst, self._interval, now))
        for wait in self.availability.open_waits(provider, account):
            task_id = wait["task_id"]
            try:
                task = self.store.get_task(task_id)
            except NotFoundError:
                self.availability.release_wait(task_id, provider, account, "task_missing")
                continue
            if task["state"] != TaskState.PROVIDER_WAIT.value:
                # Cancelled, blocked or already resumed by someone else: nothing to wake.
                self.availability.release_wait(task_id, provider, account, "task_not_waiting")
                continue
            if self.store.is_task_paused(task_id):
                # A paused task stays parked until it is resumed (its wait stays open); the next tick after the resume wakes it.
                report.still_waiting.append(task_id)
                continue
            if self.availability.task_open_waits(task_id) != [(provider, account)]:
                self.availability.release_wait(task_id, provider, account, "provider_ready")
                continue  # still waiting on another key
            if not bucket.take(now):
                report.still_waiting.append(task_id)
                continue
            evidence = [self._evidence(record)]
            try:
                resumed = self.store.transition_task(
                    task_id, TaskState.READY, evidence=evidence, actor=ACTOR, reason="provider_ready", unless_stopped=True
                )
            except StateStoreError as exc:
                report.errors.append(f"{task_id}: {exc}")
                bucket.tokens = min(bucket.capacity, bucket.tokens + 1.0)
                continue
            self.availability.release_wait(task_id, provider, account, "provider_ready")
            if resumed["state"] != TaskState.READY.value:
                continue  # stopped: late transition suppressed, nothing to resume
            self.availability.append_task_event(
                task_id, "provider_ready", actor=ACTOR, evidence=evidence,
                details={"provider": provider, "account": account,
                         "waited_until": format_utc(record.retry_at) if record.retry_at else None},
            )
            report.released.append(task_id)
            if self.resume is not None:
                try:
                    self.resume(resumed)
                except Exception as exc:  # the task is READY and durable; surface, don't crash
                    report.errors.append(f"{task_id}: resume failed: {type(exc).__name__}: {exc}")

    @staticmethod
    def _evidence(record: ProviderAvailability) -> dict[str, Any]:
        digest = hashlib.sha256(
            repr(sorted(record.to_dict().items())).encode("utf-8")
        ).hexdigest()
        return {
            "kind": "execution_result",
            "id": f"availability:{record.provider}/{record.account}:{record.observed_at and format_utc(record.observed_at)}",
            "sha256": digest,
            "git_sha": None,
            "path": None,
        }


def build_live_availability_view(base: AvailabilityView, tracker: AvailabilityStore) -> AvailabilityView:
    """Overlay tracker state on ``base`` for routing.

    A provider whose every recorded account is limited routes as ``COOLDOWN`` (with the earliest
    reset as ``retry_at``); out of credits routes as ``CAPACITY_EXHAUSTED``. ``available`` and
    ``unknown`` leave the base record alone, and a base record that is already not ready is never
    weakened.
    """

    providers = dict(base.providers)
    for provider, record in tracker.blocked_providers().items():
        current = providers.get(provider)
        if current is None or current.status is not AvailabilityStatus.READY:
            continue
        retry_at = format_utc(record.retry_at) if record.retry_at else None
        if record.status is AvailabilityState.CREDITS_EXHAUSTED:
            providers[provider] = AvailabilityRecord(
                AvailabilityStatus.CAPACITY_EXHAUSTED, RoutingReasonCode.CAPACITY_EXHAUSTED, retry_at
            )
        else:
            providers[provider] = AvailabilityRecord(
                AvailabilityStatus.COOLDOWN, RoutingReasonCode.COOLDOWN, retry_at
            )
    return AvailabilityView(base.engines, providers, base.models, base.adapters)


__all__ = [
    "ACTOR",
    "DEFAULT_ACCOUNT",
    "ProbeOutcome",
    "ProviderProber",
    "ProviderWaitReconciler",
    "RawOutcomeProber",
    "RetryAtElapsedProber",
    "TickReport",
    "build_live_availability_view",
]
