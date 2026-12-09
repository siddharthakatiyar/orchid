"""Reviewer fallback: a ranked chain of reviewers for one review step (docs/T3_ENGINE.md, "Reviewer chain").

An engine that can review on more than one provider gives the supervisor a ``ReviewerSelector``: the ordered candidates
(the last of which may be the implementer's own model, explicitly allowed by the owner) and, per candidate, whether it can
be used right now (``refusal``: adapter preflight, the project's standing policy). The supervisor adds the availability
tracker (a candidate whose limit has not reset yet is skipped), records which reviewer it chose *before* dispatching it,
and falls over to the next candidate when a review attempt ends in a provider limit. That outage is not a review verdict
and consumes no task retry; each candidate is used at most once per review step.

Durable records, all per review step (``review-<task>-<attempt>``):

* ``review-selection-<slot execution id>`` (kind ``review_selection``): the chosen reviewer, its independence
  (``different_family`` or ``same_family_last_resort``) and why earlier candidates were skipped. Slot 0 uses the review
  execution id itself, so a step with one reviewer looks exactly as before; a fallover slot is ``<review id>-r<n>``.
  On restart the recorded selection is reused, never re-picked.
* task events ``reviewer_selected``, ``reviewer_fallover``, ``reviewer_unavailable`` (shown as REVIEW -> REVIEW
  ``state_changed`` events with a readable reason in ``orchidctl events`` and the execution API).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from contracts.limits import format_utc

DIFFERENT_FAMILY = "different_family"
SAME_FAMILY_LAST_RESORT = "same_family_last_resort"
SELECTION_KIND = "review_selection"
# Bounded by the chain anyway (each candidate at most once per step); this is a hard stop against a broken selector.
MAX_REVIEW_SLOTS = 16


@dataclass(frozen=True)
class ReviewerCandidate:
    """One link of the chain. ``provider`` is the registered provider alias the request is sent to."""

    provider: str
    instance_id: str
    model: str
    independence_group: str
    independence: str = DIFFERENT_FAMILY
    # ``(provider, account)`` of the availability tracker record that says whether this reviewer is limited.
    availability_key: tuple[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "instance_id": self.instance_id,
            "model": self.model,
            "independence_group": self.independence_group,
            "independence": self.independence,
            "availability_key": "/".join(self.availability_key) if self.availability_key else None,
        }

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"


class ReviewerSelector(Protocol):
    def candidates(self) -> Sequence[ReviewerCandidate]:
        """The ranked chain, last resort (if any) last."""

    def refusal(self, candidate: ReviewerCandidate) -> str | None:
        """``None`` when the candidate may be dispatched now (preflight, policy); otherwise a short reason code."""


def slot_execution_id(review_execution_id: str, slot: int) -> str:
    return review_execution_id if slot == 0 else f"{review_execution_id}-r{slot}"


def is_provider_outage(normalized: Mapping[str, Any]) -> bool:
    """A review attempt that ended because its provider is out of usage (a usage window, a rate limit): no verdict was
    given, nothing the reviewer did is wrong, and another reviewer may take the step. Policy refusals, needs-human
    refusals, timeouts, invalid output and an unconfirmed remote stop are never outages."""

    return normalized.get("status") == "provider_failed" and normalized.get("failure_kind") == "provider_quota"


def limited_until(availability: Any, candidate: ReviewerCandidate, now: datetime) -> datetime | None:
    """When the candidate's recorded limit resets, if that is still in the future; ``None`` when it is usable.

    A limit with no known reset is honoured until the tracker's next probe time."""

    if availability is None or candidate.availability_key is None:
        return None
    record = availability.get(*candidate.availability_key)
    if str(getattr(record.status, "value", record.status)) not in {"limited", "credits_exhausted"}:
        return None
    until = record.retry_at or record.next_probe_at
    return until if until is not None and until > now else None


def credits_exhausted(availability: Any, candidate: Any) -> bool:
    """The candidate's account is out of credit (or over a spend cap): unusable, whatever the time, until the owner
    confirms a top-up (``AvailabilityStore.confirm_topped_up``) or a free balance probe succeeds. Never retried on a
    schedule, since a retry on a paid account would spend money."""

    key = getattr(candidate, "availability_key", None)
    if availability is None or key is None:
        return False
    record = availability.get(*key)
    return str(getattr(record.status, "value", record.status)) == "credits_exhausted"


def stamp(value: datetime | None) -> str | None:
    return format_utc(value) if value is not None else None


__all__ = [
    "DIFFERENT_FAMILY",
    "MAX_REVIEW_SLOTS",
    "SAME_FAMILY_LAST_RESORT",
    "SELECTION_KIND",
    "ReviewerCandidate",
    "ReviewerSelector",
    "credits_exhausted",
    "is_provider_outage",
    "limited_until",
    "slot_execution_id",
    "stamp",
]
