from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from contracts import LimitKind, LimitSignal, parse_limit_message, signal_from_fields
from contracts import CancellationToken, NormalizedOutcome
from providers import AdapterStatus, DeterministicMockProvider
from tests.availability.helpers import classify, provider_request

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)


def at(**delta) -> datetime:
    return NOW + timedelta(**delta)


@pytest.mark.parametrize(
    ("text", "kind", "retry_at"),
    [
        ("You've hit your usage limit. Try again in 2 hours 30 minutes.", LimitKind.USAGE_WINDOW, at(hours=2, minutes=30)),
        ("Claude usage limit reached. Your limit will reset at 3pm (UTC)", LimitKind.USAGE_WINDOW, datetime(2026, 12, 4, 15, 0, tzinfo=UTC)),
        ("5-hour limit reached - resets 9am UTC", LimitKind.USAGE_WINDOW, datetime(2026, 12, 5, 9, 0, tzinfo=UTC)),
        ("usage limit reached, try again at Dec 5th, 2026 3:04 PM", LimitKind.USAGE_WINDOW, datetime(2026, 12, 5, 15, 4, tzinfo=UTC)),
        ("Rate limit exceeded. Retry after 45 seconds", LimitKind.RATE_LIMIT, at(seconds=45)),
        ("HTTP 429 Too Many Requests; retry-after: 30", LimitKind.RATE_LIMIT, at(seconds=30)),
        ("rate limit hit, resets 2026-12-04T12:30:00Z", LimitKind.RATE_LIMIT, datetime(2026, 12, 4, 12, 30, tzinfo=UTC)),
        ("weekly limit reached, try again in 3 days", LimitKind.USAGE_WINDOW, at(days=3)),
        (f"rate limit, x-ratelimit-reset-requests resets {int(NOW.timestamp()) + 3600}", LimitKind.RATE_LIMIT, at(hours=1)),
    ],
)
def test_limit_messages_become_retry_at(text, kind, retry_at):
    signal = parse_limit_message(text, NOW)
    assert signal is not None and signal.kind is kind
    assert signal.retry_at == retry_at


@pytest.mark.parametrize(
    "text",
    ["error: insufficient_quota", "Your credit balance is too low", "DeepSeek: Insufficient Balance"],
)
def test_credit_exhaustion_has_no_reset_time(text):
    signal = parse_limit_message(text + " try again in 5 minutes", NOW)
    assert signal == LimitSignal(LimitKind.CREDITS_EXHAUSTED, None, "message")


@pytest.mark.parametrize(
    "text",
    ["", "All good", "The build failed with exit code 2", "Segmentation fault"],
)
def test_ordinary_text_is_not_a_limit(text):
    assert parse_limit_message(text, NOW) is None


def test_limit_without_usable_reset_has_no_retry_at():
    assert parse_limit_message("Too many requests", NOW).retry_at is None
    # A reset in the past or beyond the horizon is not a usable hint.
    assert parse_limit_message("rate limit, resets 2020-01-01T00:00:00Z", NOW).retry_at is None
    assert parse_limit_message("rate limit, try again in 400 days", NOW).retry_at is None


def test_signal_round_trips_and_normalises_to_utc():
    local = datetime(2026, 12, 4, 20, 0, tzinfo=timezone_plus(5))
    signal = LimitSignal(LimitKind.USAGE_WINDOW, local, "structured")
    assert signal.retry_at == datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    assert LimitSignal.from_dict(signal.to_dict()) == signal
    with pytest.raises(ValueError):
        LimitSignal(LimitKind.RATE_LIMIT, datetime(2026, 12, 4, 10, 0))


def timezone_plus(hours: int):
    from datetime import timezone

    return timezone(timedelta(hours=hours))


def test_structured_fields_prefer_explicit_reset_over_message():
    fields = {"limit_message": "try again in 1 hour", "retry_after_seconds": 90}
    assert signal_from_fields(fields, NOW).retry_at == at(seconds=90)
    assert signal_from_fields({"limit_message": "try again in 1 hour usage limit"}, NOW).retry_at == at(hours=1)
    assert signal_from_fields({"limit_kind": "credits_exhausted", "retry_at": at(hours=1).isoformat()}, NOW) == LimitSignal(
        LimitKind.CREDITS_EXHAUSTED, None, "structured"
    )


def test_mock_provider_surfaces_the_signal_on_the_raw_outcome_using_its_clock(tmp_path):
    plan = {"outcome": "RATE_LIMITED", "failure_reason": "usage_limit", "retry_after_seconds": 600}
    provider = DeterministicMockProvider(plan=plan, clock=lambda: NOW)
    raw = provider.invoke_raw(provider_request(tmp_path), CancellationToken())
    assert raw.adapter_status is AdapterStatus.RATE_LIMITED
    assert raw.limit_signal == LimitSignal(LimitKind.RATE_LIMIT, at(minutes=10), "retry_after")


def test_raw_outcome_signal_only_survives_classification_for_limit_outcomes():
    limited = classify(AdapterStatus.CAPACITY_EXHAUSTED, LimitSignal(LimitKind.USAGE_WINDOW, at(hours=1)))
    assert limited.outcome is NormalizedOutcome.SESSION_LIMIT
    assert limited.limit_signal.retry_at == at(hours=1)
    other = classify(AdapterStatus.PROCESS_FAILED, LimitSignal(LimitKind.USAGE_WINDOW, at(hours=1)))
    assert other.limit_signal is None

