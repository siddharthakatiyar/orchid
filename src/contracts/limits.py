"""Turn provider limit signals into one structured, clock-independent value.

An adapter (or a probe) that sees a rate limit, a usage-window limit or an exhausted-credit
error builds a :class:`LimitSignal`. The signal carries only the closed kind, a UTC ``retry_at``
when the provider said when the limit resets, and the signal's source. It never carries native
error text, so it can be stored and journaled safely.

``parse_limit_message`` is the one place that understands provider wording. It is pure: the
caller passes ``now``, so relative phrases ("try again in 2 hours") are resolved against the
caller's clock and tests can use a fake one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Mapping

# A reset further away than this is treated as "no usable reset hint". Weekly windows are the
# longest real subscription windows, so 14 days is generous.
MAX_RESET_HORIZON = timedelta(days=14)


class LimitKind(StrEnum):
    """What kind of exhaustion was observed."""

    RATE_LIMIT = "rate_limit"
    USAGE_WINDOW = "usage_window"
    CREDITS_EXHAUSTED = "credits_exhausted"


@dataclass(frozen=True)
class LimitSignal:
    kind: LimitKind
    retry_at: datetime | None = None
    source: str = "message"

    def __post_init__(self) -> None:
        if not isinstance(self.kind, LimitKind):
            object.__setattr__(self, "kind", LimitKind(self.kind))
        if self.retry_at is not None:
            if self.retry_at.tzinfo is None:
                raise ValueError("retry_at must be timezone-aware")
            object.__setattr__(self, "retry_at", self.retry_at.astimezone(UTC))
        if self.kind is LimitKind.CREDITS_EXHAUSTED and self.retry_at is not None:
            # A credit balance has no reset time; a supplied one would be a guess.
            object.__setattr__(self, "retry_at", None)
        if not self.source or len(self.source) > 64:
            raise ValueError("source must be a short non-empty label")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "retry_at": format_utc(self.retry_at) if self.retry_at else None,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "LimitSignal":
        retry_at = value.get("retry_at")
        return cls(
            kind=LimitKind(value["kind"]),
            retry_at=parse_utc(retry_at) if retry_at else None,
            source=str(value.get("source") or "message"),
        )


def format_utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_utc(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


_CREDITS = re.compile(
    # Words may be separated by a space or an underscore, so error codes (``billing_hard_limit_reached``) match too.
    r"insufficient[_ ](?:quota|balance|credits?|funds)|credit[_ ]balance[_ ](?:is[_ ])?(?:too[_ ]low|exhausted)"
    r"|out[_ ]of[_ ]credits|exceeded[_ ]your[_ ]current[_ ]quota|billing[_ ](?:hard[_ ])?limit|payment[_ ]required"
    # Credits and spend caps (an owner-set cap on an API account): no reset time, only a top-up or a raised cap helps.
    r"|credits?[_ ](?:are[_ ]|is[_ ]|have[_ ]been[_ ])?(?:exhausted|depleted|used[_ ]up)|no[_ ](?:remaining[_ ])?credits"
    r"|spend(?:ing)?[_ ]?(?:cap|limit)|budget[_ ](?:exceeded|exhausted)",
    re.IGNORECASE,
)
_WINDOW = re.compile(
    r"usage limit|limit reached|session limit|5[- ]hour|five[- ]hour|weekly limit|weekly usage"
    r"|reached your .{0,40}limit|plan limit",
    re.IGNORECASE,
)
_RATE = re.compile(
    r"rate[_ -]?limit|too many requests|\b429\b|throttl|resource[_ ]exhausted|quota exceeded|retry-after",
    re.IGNORECASE,
)
_UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", re.I)
_RELATIVE = re.compile(
    r"(?:try again|retry|resets?|available|wait|come back)\s+(?:again\s+)?(?:in|after)\s+"
    r"((?:\d+(?:\.\d+)?\s*[a-z]+[\s,]*(?:and\s+)?)+)",
    re.IGNORECASE,
)
_RETRY_AFTER = re.compile(r"retry[-_ ]after(?:[-_ ]seconds)?\s*[:=]?\s*\"?(\d+(?:\.\d+)?)", re.IGNORECASE)
_ISO = re.compile(
    r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)"
)
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_MONTH_DAY = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?:,?\s+(\d{4}))?,?\s+(?:at\s+)?(\d{1,2}):(\d{2})\s*(am|pm)?",
    re.IGNORECASE,
)
_CLOCK = re.compile(
    r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:\((?:utc|gmt)\)|utc|gmt)?",
    re.IGNORECASE,
)
_EPOCH = re.compile(r"reset[a-z_ ]*[\"':=\s]+(\d{10})\b", re.IGNORECASE)


def _hour24(hour: int, meridiem: str | None) -> int | None:
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem.lower() == "pm" else 0)
    return hour if 0 <= hour <= 23 else None


def _duration_seconds(text: str) -> float | None:
    parts = _DURATION_PART.findall(text)
    if not parts:
        return None
    return sum(float(number) * _UNIT_SECONDS[unit[0].lower()] for number, unit in parts)


def _find_retry_at(text: str, now: datetime) -> tuple[datetime | None, str]:
    match = _RETRY_AFTER.search(text)
    if match:
        return now + timedelta(seconds=float(match.group(1))), "retry_after"
    match = _RELATIVE.search(text)
    if match:
        seconds = _duration_seconds(match.group(1))
        if seconds is not None:
            return now + timedelta(seconds=seconds), "message"
    match = _EPOCH.search(text)
    if match:
        return datetime.fromtimestamp(int(match.group(1)), UTC), "message"
    match = _ISO.search(text)
    if match:
        try:
            return parse_utc(match.group(1)), "message"
        except ValueError:
            pass
    match = _MONTH_DAY.search(text)
    if match:
        month = _MONTHS[match.group(1).lower()]
        hour = _hour24(int(match.group(4)), match.group(6))
        if hour is not None:
            year = int(match.group(3)) if match.group(3) else now.year
            try:
                found = datetime(year, month, int(match.group(2)), hour, int(match.group(5)), tzinfo=UTC)
            except ValueError:
                found = None
            if found is not None:
                if match.group(3) is None and found <= now:
                    found = found.replace(year=year + 1)
                return found, "message"
    match = _CLOCK.search(text)
    if match:
        hour = _hour24(int(match.group(1)), match.group(3))
        minute = int(match.group(2) or 0)
        if hour is not None and minute < 60:
            found = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if found <= now:
                found += timedelta(days=1)
            return found, "message"
    return None, "message"


def is_credit_exhaustion(text: str | None) -> bool:
    """Whether a provider's error text or code says the account is out of credit or over a spend cap ("insufficient
    balance", ``insufficient_quota``, "credit balance is too low", "spending limit"...). Such a limit has no reset time and
    is never a rate limit. Pure; the text is only matched, never kept."""

    return bool(text) and _CREDITS.search(str(text)) is not None


def parse_limit_message(text: str, now: datetime, *, source: str | None = None) -> LimitSignal | None:
    """Parse one provider message. Returns ``None`` when the text is not a limit signal."""

    if not text:
        return None
    now = parse_utc(now)
    if _CREDITS.search(text):
        return LimitSignal(LimitKind.CREDITS_EXHAUSTED, None, source or "message")
    window = _WINDOW.search(text) is not None
    if not window and _RATE.search(text) is None:
        return None
    retry_at, found_source = _find_retry_at(text, now)
    if retry_at is not None and (retry_at <= now or retry_at - now > MAX_RESET_HORIZON):
        retry_at = None
    return LimitSignal(
        LimitKind.USAGE_WINDOW if window else LimitKind.RATE_LIMIT,
        retry_at,
        source or (found_source if retry_at is not None else "message"),
    )


def signal_from_fields(fields: Mapping[str, Any], now: datetime) -> LimitSignal | None:
    """Build a signal from structured data (mock plans, SDK rate-limit events, HTTP headers)."""

    now = parse_utc(now)
    raw_kind = fields.get("limit_kind")
    message = fields.get("limit_message")
    parsed = parse_limit_message(message, now, source="message") if isinstance(message, str) else None
    retry_at: datetime | None = None
    source = "structured"
    if fields.get("retry_at"):
        retry_at = parse_utc(fields["retry_at"])
    elif fields.get("retry_after_seconds") is not None:
        retry_at = now + timedelta(seconds=float(fields["retry_after_seconds"]))
        source = "retry_after"
    elif parsed is not None and parsed.retry_at is not None:
        retry_at, source = parsed.retry_at, parsed.source
    if retry_at is not None and (retry_at <= now or retry_at - now > MAX_RESET_HORIZON):
        retry_at = None
    if raw_kind:
        kind = LimitKind(raw_kind)
    elif parsed is not None:
        kind = parsed.kind
    else:
        kind = LimitKind.RATE_LIMIT
    return LimitSignal(kind, retry_at, source if retry_at is not None else "structured")


__all__ = [
    "LimitKind",
    "LimitSignal",
    "MAX_RESET_HORIZON",
    "format_utc",
    "is_credit_exhaustion",
    "parse_limit_message",
    "parse_utc",
    "signal_from_fields",
]
