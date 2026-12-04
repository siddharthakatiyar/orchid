"""Driving PROVIDER_WAIT with RetryAtElapsedProber and the ``provider-wait-tick`` CLI."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from contracts.limits import format_utc
from state import StateStore
from state.availability import AvailabilityStore
from state.cli import main
from supervisor.provider_wait import ProviderWaitReconciler, RetryAtElapsedProber
from tests.availability.helpers import JITTER, T0, FakeClock
from tests.availability.test_provider_wait import RESET, TASK, fixture, limited_run  # noqa: F401


@pytest.fixture
def clock():
    return FakeClock()


class Counting(RetryAtElapsedProber):
    def __init__(self):
        self.calls = 0

    def probe(self, provider, account):
        self.calls += 1
        return super().probe(provider, account)


def test_prober_not_consulted_before_retry_at_then_releases_to_ready(fixture, clock):  # noqa: F811
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    store = StateStore(fixture.database)
    prober = Counting()
    rec = ProviderWaitReconciler(AvailabilityStore(store, clock=clock.now, jitter=lambda: JITTER), prober)
    clock.advance(hours=5)  # exactly retry_at: jitter still ahead
    rec.tick()
    clock.advance(seconds=JITTER - 1)
    report = rec.tick()
    assert prober.calls == 0 and report.released == [] and report.still_waiting == [TASK]
    assert store.get_task(TASK)["state"] == "PROVIDER_WAIT"
    clock.advance(seconds=2)
    report = rec.tick()
    assert prober.calls == 1 and report.released == [TASK]
    assert store.get_task(TASK)["state"] == "READY"
    assert rec.tick().released == [] and prober.calls == 1  # idempotent


def run_cli(fixture, clock, capsys):  # noqa: F811
    assert main(["--db", str(fixture.database), "provider-wait-tick"], clock=clock.now) == 0
    return json.loads(capsys.readouterr().out)


def test_cli_prints_tick_report_json(fixture, clock, capsys):  # noqa: F811
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    early = run_cli(fixture, clock, capsys)
    assert early["released"] == [] and early["probes"] == [] and early["skipped"] is None
    assert early["still_waiting"] == [TASK] and early["recovered"] == []
    clock.advance(hours=5, minutes=5)
    late = run_cli(fixture, clock, capsys)
    assert late["released"] == [TASK] and late["probes"][0]["result"] == "ok"
    assert StateStore(fixture.database).get_task(TASK)["state"] == "READY"
    assert run_cli(fixture, clock, capsys)["released"] == []


@pytest.mark.parametrize("mode", ["PAUSED", "STOPPED"])
def test_cli_skips_when_not_running(fixture, clock, capsys, mode):  # noqa: F811
    limited_run(fixture, clock, retry_at=format_utc(T0 + RESET))
    store = StateStore(fixture.database)
    store.set_control_mode(mode)
    clock.advance(hours=6)
    out = run_cli(fixture, clock, capsys)
    assert out["skipped"] == f"control_mode:{mode}" and out["released"] == [] and out["probes"] == []
    assert store.get_task(TASK)["state"] == "PROVIDER_WAIT"
