"""Live provider availability: the durable model, the polling policy and the tracker store.

This is the availability model: one record per provider account, owned by whoever makes the
calls. It replaces the fixed
"everything is ready" view used by fixtures: the supervisor writes what it observes
(``observe_limit``), the ``PROVIDER_WAIT`` reconciler writes what its probes observe, and the
resolver reads the result through ``supervisor.provider_wait.build_live_availability_view``.

Persistence follows the rest of ``state``: SQLite, one ``BEGIN IMMEDIATE`` write per
mutation, forward-only migration ``0003``, and task events in the immutable ``events`` journal.
Every timestamp is UTC and every time-dependent function takes the clock from the store, so a
fake clock drives the whole thing in tests.

Probing is guarded here, at the storage boundary, not only in the reconciler:
``begin_probe`` refuses to start a probe before ``retry_at``, before ``next_probe_at``, or while
another probe for the same key is in flight. That is what makes "no probe before ``retry_at``"
and "probes for one key are serialized" structural facts rather than conventions.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from contracts.limits import LimitKind, LimitSignal, format_utc, parse_utc

from .store import StateStore, ValidationError, _json, _json_from_db, _new_id

DEFAULT_ACCOUNT = "default"


class AvailabilityState(StrEnum):
    AVAILABLE = "available"
    LIMITED = "limited"
    CREDITS_EXHAUSTED = "credits_exhausted"
    UNKNOWN = "unknown"


class ProbeResult(StrEnum):
    STARTED = "started"
    OK = "ok"
    LIMITED = "limited"
    FAILED = "failed"
    ABANDONED = "abandoned"


# --- polling policy ---------------------------------------------
# Reset time known: wake at retry_at plus 1 to 3 minutes of jitter and run one probe.
RESET_JITTER_SECONDS = (60.0, 180.0)
# Rate limit without a reset hint: exponential backoff from 30 s, capped at 15 minutes.
RATE_BACKOFF_BASE_SECONDS = 30.0
RATE_BACKOFF_CAP_SECONDS = 15 * 60.0
# Credits exhausted: balance endpoint every 15 minutes; otherwise a minimal paid probe at
# 15 min, 30 min, 1 h, capped at 1 h.
CREDITS_BALANCE_INTERVAL_SECONDS = 15 * 60.0
CREDITS_PAID_PROBE_SCHEDULE_SECONDS = (15 * 60.0, 30 * 60.0, 60 * 60.0)
# A probe that started and never finished (crash) is abandoned after this long.
STALE_PROBE_AFTER = timedelta(minutes=10)


def default_jitter() -> float:
    return random.uniform(*RESET_JITTER_SECONDS)


def schedule_next_probe(
    kind: LimitKind | None,
    *,
    now: datetime,
    retry_at: datetime | None,
    limit_count: int,
    balance_endpoint: bool = False,
    jitter_seconds: float = 0.0,
) -> datetime:
    """When may the next probe run? Pure. Never earlier than ``retry_at``."""

    if kind is LimitKind.CREDITS_EXHAUSTED:
        if balance_endpoint:
            delay = CREDITS_BALANCE_INTERVAL_SECONDS
        else:
            schedule = CREDITS_PAID_PROBE_SCHEDULE_SECONDS
            delay = schedule[min(max(limit_count, 1), len(schedule)) - 1]
        return now + timedelta(seconds=delay)
    if retry_at is not None:
        return max(now, retry_at + timedelta(seconds=jitter_seconds))
    exponent = min(max(limit_count, 1) - 1, 16)
    delay = min(RATE_BACKOFF_BASE_SECONDS * (2**exponent), RATE_BACKOFF_CAP_SECONDS)
    return now + timedelta(seconds=delay)


# --- model -------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ProviderAvailability:
    provider: str
    account: str
    status: AvailabilityState
    source: str
    observed_at: datetime | None
    limit_kind: LimitKind | None = None
    reason: str | None = None
    retry_at: datetime | None = None
    next_probe_at: datetime | None = None
    last_probe_at: datetime | None = None
    probe_count: int = 0
    limit_count: int = 0
    probing_since: datetime | None = None
    last_observation_key: str | None = None

    @property
    def key(self) -> str:
        return f"{self.provider}/{self.account}"

    def to_dict(self) -> dict[str, Any]:
        def stamp(value: datetime | None) -> str | None:
            return format_utc(value) if value else None

        return {
            "provider": self.provider,
            "account": self.account,
            "status": self.status.value,
            "limit_kind": self.limit_kind.value if self.limit_kind else None,
            "reason": self.reason,
            "source": self.source,
            "retry_at": stamp(self.retry_at),
            "next_probe_at": stamp(self.next_probe_at),
            "last_probe_at": stamp(self.last_probe_at),
            "probe_count": self.probe_count,
            "limit_count": self.limit_count,
            "observed_at": stamp(self.observed_at),
        }


def _opt(value: str | None) -> datetime | None:
    return parse_utc(value) if value else None


def _record_from_row(row: sqlite3.Row) -> ProviderAvailability:
    return ProviderAvailability(
        provider=row["provider"],
        account=row["account"],
        status=AvailabilityState(row["status"]),
        limit_kind=LimitKind(row["limit_kind"]) if row["limit_kind"] else None,
        reason=row["reason"],
        source=row["source"],
        retry_at=_opt(row["retry_at"]),
        next_probe_at=_opt(row["next_probe_at"]),
        last_probe_at=_opt(row["last_probe_at"]),
        probe_count=row["probe_count"],
        limit_count=row["limit_count"],
        probing_since=_opt(row["probing_since"]),
        last_observation_key=row["last_observation_key"],
        observed_at=_opt(row["observed_at"]),
    )


def _stamp(value: datetime | None) -> str | None:
    return format_utc(value) if value else None


def _require(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{name} must be a non-empty string")


class AvailabilityStore:
    """Durable per-provider, per-account availability plus the tasks waiting on it."""

    def __init__(
        self,
        store: StateStore,
        *,
        clock: Callable[[], datetime] | None = None,
        jitter: Callable[[], float] | None = None,
    ) -> None:
        self.store = store
        self.clock = clock or (lambda: datetime.now(UTC))
        self.jitter = jitter or default_jitter

    def now(self) -> datetime:
        return parse_utc(self.clock())

    # -- reads ------------------------------------------------------------------------------
    def get(self, provider: str, account: str = DEFAULT_ACCOUNT) -> ProviderAvailability:
        """The current record, or an ``unknown`` placeholder when nothing was ever observed."""

        conn = self.store._connect()
        try:
            row = self._row(conn, provider, account)
        finally:
            conn.close()
        if row is None:
            return ProviderAvailability(provider, account, AvailabilityState.UNKNOWN, "none", None)
        return _record_from_row(row)

    def list_records(self) -> list[ProviderAvailability]:
        conn = self.store._connect()
        try:
            return [
                _record_from_row(row)
                for row in conn.execute("SELECT * FROM provider_availability ORDER BY provider, account")
            ]
        finally:
            conn.close()

    def list_probes(self, provider: str, account: str = DEFAULT_ACCOUNT) -> list[dict[str, Any]]:
        conn = self.store._connect()
        try:
            return [
                {
                    "id": row["id"],
                    "provider": row["provider"],
                    "account": row["account"],
                    "reason": row["reason"],
                    "result": row["result"],
                    "cost_usd": row["cost_usd"],
                    "detail": _json_from_db(row["detail_json"]),
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                }
                for row in conn.execute(
                    "SELECT * FROM provider_probes WHERE provider = ? AND account = ? "
                    "ORDER BY started_at, id",
                    (provider, account),
                )
            ]
        finally:
            conn.close()

    def blocked_providers(self) -> dict[str, ProviderAvailability]:
        """Providers every recorded account of which is limited or out of credits.

        An ``available`` or ``unknown`` account keeps the provider usable, so this is what the
        resolver overlay needs. The returned record is the account that resets first.
        """

        by_provider: dict[str, list[ProviderAvailability]] = {}
        for record in self.list_records():
            by_provider.setdefault(record.provider, []).append(record)
        blocked: dict[str, ProviderAvailability] = {}
        for provider, records in by_provider.items():
            if all(
                record.status in {AvailabilityState.LIMITED, AvailabilityState.CREDITS_EXHAUSTED}
                for record in records
            ):
                blocked[provider] = min(
                    records,
                    key=lambda r: (r.retry_at is None, r.retry_at or datetime.max.replace(tzinfo=UTC), r.account),
                )
        return blocked

    # -- observations ----------------------------------------------------------------------
    def observe_limit(
        self,
        provider: str,
        signal: LimitSignal,
        *,
        account: str = DEFAULT_ACCOUNT,
        observation_key: str | None = None,
        balance_endpoint: bool = False,
    ) -> ProviderAvailability:
        """Record a limit seen on a real call. Idempotent per ``observation_key``."""

        _require("provider", provider)
        _require("account", account)

        def operation(conn: sqlite3.Connection) -> ProviderAvailability:
            existing = self._row(conn, provider, account)
            if (
                observation_key is not None
                and existing is not None
                and existing["last_observation_key"] == observation_key
            ):
                return _record_from_row(existing)
            self._apply_limit(
                conn,
                provider,
                account,
                signal,
                existing,
                source=signal.source,
                observation_key=observation_key,
                balance_endpoint=balance_endpoint,
                clear_probe=False,
            )
            return _record_from_row(self._row(conn, provider, account))  # type: ignore[arg-type]

        return self.store._write(operation)

    def mark_available(
        self,
        provider: str,
        *,
        account: str = DEFAULT_ACCOUNT,
        source: str = "observation",
        reason: str | None = None,
    ) -> ProviderAvailability:
        _require("provider", provider)

        def operation(conn: sqlite3.Connection) -> ProviderAvailability:
            self._set_available(conn, provider, account, source=source, reason=reason)
            return _record_from_row(self._row(conn, provider, account))  # type: ignore[arg-type]

        return self.store._write(operation)

    def notify_topped_up(self, provider: str, account: str = DEFAULT_ACCOUNT) -> bool:
        """A human says credits were added: make the next probe due immediately.

        The probe still has to pass; this only removes the schedule wait. It never releases tasks
        on its own and is a no-op for a provider that is not waiting on credits.
        """

        def operation(conn: sqlite3.Connection) -> bool:
            row = self._row(conn, provider, account)
            if row is None or row["status"] != AvailabilityState.CREDITS_EXHAUSTED.value:
                return False
            now = self.now()
            conn.execute(
                "UPDATE provider_availability SET next_probe_at = ?, updated_at = ? "
                "WHERE provider = ? AND account = ?",
                (_stamp(now), _stamp(now), provider, account),
            )
            return True

        return self.store._write(operation)

    def confirm_topped_up(self, provider: str, account: str | None = None) -> list[ProviderAvailability]:
        """The owner says the account was topped up (or its spend cap raised): every ``credits_exhausted`` record of
        ``provider`` (one ``account``, or all of them) becomes available again, ``source = owner_topped_up``.

        This is the explicit owner action that ends a credit exhaustion when no free probe exists (an API-billed
        account is never probed with a paid call). Records in any other state are left alone; returns the changed ones."""

        _require("provider", provider)

        def operation(conn: sqlite3.Connection) -> list[ProviderAvailability]:
            rows = conn.execute(
                "SELECT * FROM provider_availability WHERE provider = ? AND status = ? ORDER BY account",
                (provider, AvailabilityState.CREDITS_EXHAUSTED.value),
            ).fetchall()
            changed = []
            for row in rows:
                if account is not None and row["account"] != account:
                    continue
                self._set_available(conn, provider, row["account"], source="owner_topped_up", reason="owner_topped_up")
                changed.append(_record_from_row(self._row(conn, provider, row["account"])))  # type: ignore[arg-type]
            return changed

        return self.store._write(operation)

    # -- probes ----------------------------------------------------------------------------
    def begin_probe(
        self, provider: str, account: str = DEFAULT_ACCOUNT, *, reason: str = "scheduled"
    ) -> str | None:
        """Claim the right to run one probe, or return ``None`` if one may not run now.

        Refuses when the key is available, before ``retry_at``, before ``next_probe_at``, or while
        another probe for the key is in flight.
        """

        def operation(conn: sqlite3.Connection) -> str | None:
            row = self._row(conn, provider, account)
            if row is None or row["status"] == AvailabilityState.AVAILABLE.value:
                return None
            now = self.now()
            record = _record_from_row(row)
            if record.probing_since is not None:
                return None
            if record.retry_at is not None and now < record.retry_at:
                return None
            if record.next_probe_at is not None and now < record.next_probe_at:
                return None
            probe_id = _new_id("probe")
            stamp = _stamp(now)
            conn.execute(
                "INSERT INTO provider_probes(id, provider, account, reason, result, started_at) "
                "VALUES (?, ?, ?, ?, 'started', ?)",
                (probe_id, provider, account, reason, stamp),
            )
            conn.execute(
                "UPDATE provider_availability SET probing_since = ?, last_probe_at = ?, "
                "probe_count = probe_count + 1, updated_at = ? WHERE provider = ? AND account = ?",
                (stamp, stamp, stamp, provider, account),
            )
            return probe_id

        return self.store._write(operation)

    def finish_probe(
        self,
        probe_id: str,
        result: ProbeResult | str,
        *,
        signal: LimitSignal | None = None,
        cost_usd: float | None = None,
        detail: Mapping[str, Any] | None = None,
        balance_endpoint: bool = False,
    ) -> ProviderAvailability:
        outcome = ProbeResult(result)
        if outcome in {ProbeResult.STARTED, ProbeResult.ABANDONED}:
            raise ValidationError("a probe finishes as ok, limited or failed")
        if outcome is ProbeResult.LIMITED and signal is None:
            raise ValidationError("a limited probe result requires a limit signal")

        def operation(conn: sqlite3.Connection) -> ProviderAvailability:
            probe = conn.execute(
                "SELECT * FROM provider_probes WHERE id = ?", (probe_id,)
            ).fetchone()
            if probe is None or probe["result"] != ProbeResult.STARTED.value:
                raise ValidationError(f"probe {probe_id} is not in flight")
            provider, account = probe["provider"], probe["account"]
            now = self.now()
            conn.execute(
                "UPDATE provider_probes SET result = ?, cost_usd = ?, detail_json = ?, finished_at = ? "
                "WHERE id = ?",
                (outcome.value, cost_usd, _json(dict(detail or {})), _stamp(now), probe_id),
            )
            existing = self._row(conn, provider, account)
            if outcome is ProbeResult.OK:
                self._set_available(conn, provider, account, source="probe", reason=None)
            elif outcome is ProbeResult.LIMITED:
                assert signal is not None
                self._apply_limit(
                    conn, provider, account, signal, existing,
                    source="probe", observation_key=None,
                    balance_endpoint=balance_endpoint, clear_probe=True,
                )
            else:
                limit_count = (existing["limit_count"] if existing else 0) + 1
                conn.execute(
                    "UPDATE provider_availability SET status = 'unknown', reason = 'probe_failed', "
                    "source = 'probe', limit_count = ?, next_probe_at = ?, probing_since = NULL, "
                    "observed_at = ?, updated_at = ? WHERE provider = ? AND account = ?",
                    (
                        limit_count,
                        _stamp(
                            schedule_next_probe(
                                LimitKind.RATE_LIMIT, now=now, retry_at=None, limit_count=limit_count
                            )
                        ),
                        _stamp(now), _stamp(now), provider, account,
                    ),
                )
            return _record_from_row(self._row(conn, provider, account))  # type: ignore[arg-type]

        return self.store._write(operation)

    def recover_probes(self, *, stale_after: timedelta = STALE_PROBE_AFTER) -> list[str]:
        """After a crash: mark probes that started and never finished as abandoned.

        The key becomes probe-able again (``retry_at`` still applies, because ``begin_probe`` only
        ever ran after it). The abandoned probe stays in the journal.
        """

        def operation(conn: sqlite3.Connection) -> list[str]:
            now = self.now()
            abandoned: list[str] = []
            for probe in conn.execute(
                "SELECT * FROM provider_probes WHERE result = 'started' ORDER BY started_at, id"
            ).fetchall():
                if now - parse_utc(probe["started_at"]) < stale_after:
                    continue
                conn.execute(
                    "UPDATE provider_probes SET result = 'abandoned', finished_at = ?, "
                    "detail_json = ? WHERE id = ?",
                    (_stamp(now), _json({"abandoned": "no result recorded before restart"}), probe["id"]),
                )
                conn.execute(
                    "UPDATE provider_availability SET probing_since = NULL, updated_at = ? "
                    "WHERE provider = ? AND account = ?",
                    (_stamp(now), probe["provider"], probe["account"]),
                )
                abandoned.append(probe["id"])
            return abandoned

        return self.store._write(operation)

    # -- waits -----------------------------------------------------------------------------
    def register_wait(self, task_id: str, provider: str, account: str = DEFAULT_ACCOUNT) -> None:
        """Note that ``task_id`` waits on this key. The key must already have a record."""

        def operation(conn: sqlite3.Connection) -> None:
            if self._row(conn, provider, account) is None:
                raise ValidationError(f"no availability record for {provider}/{account}")
            conn.execute(
                "INSERT INTO provider_waits(task_id, provider, account, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(task_id, provider, account) DO UPDATE SET "
                "released_at = NULL, release_reason = NULL, created_at = excluded.created_at "
                "WHERE provider_waits.released_at IS NOT NULL",
                (task_id, provider, account, _stamp(self.now())),
            )

        self.store._write(operation)

    def register_waits_for_unavailable(self, task_id: str) -> list[tuple[str, str]]:
        """Register ``task_id`` on every key that is currently limited or out of credits."""

        keys = [
            (record.provider, record.account)
            for record in self.list_records()
            if record.status in {AvailabilityState.LIMITED, AvailabilityState.CREDITS_EXHAUSTED}
        ]
        for provider, account in keys:
            self.register_wait(task_id, provider, account)
        return keys

    def waiting_keys(self) -> list[tuple[str, str]]:
        conn = self.store._connect()
        try:
            return [
                (row["provider"], row["account"])
                for row in conn.execute(
                    "SELECT DISTINCT provider, account FROM provider_waits "
                    "WHERE released_at IS NULL ORDER BY provider, account"
                )
            ]
        finally:
            conn.close()

    def open_waits(self, provider: str, account: str = DEFAULT_ACCOUNT) -> list[dict[str, Any]]:
        """Open waits on one key in release order: priority (higher first), then age, then id."""

        conn = self.store._connect()
        try:
            rows = conn.execute(
                "SELECT w.task_id, w.created_at, t.state, t.contract_json FROM provider_waits w "
                "JOIN tasks t ON t.id = w.task_id "
                "WHERE w.provider = ? AND w.account = ? AND w.released_at IS NULL",
                (provider, account),
            ).fetchall()
        finally:
            conn.close()
        waits = []
        for row in rows:
            contract = _json_from_db(row["contract_json"])
            priority = contract.get("priority", 0) if isinstance(contract, Mapping) else 0
            waits.append(
                {
                    "task_id": row["task_id"],
                    "created_at": row["created_at"],
                    "state": row["state"],
                    "priority": priority if isinstance(priority, (int, float)) else 0,
                }
            )
        return sorted(waits, key=lambda w: (-w["priority"], w["created_at"], w["task_id"]))

    def task_open_waits(self, task_id: str) -> list[tuple[str, str]]:
        conn = self.store._connect()
        try:
            return [
                (row["provider"], row["account"])
                for row in conn.execute(
                    "SELECT provider, account FROM provider_waits "
                    "WHERE task_id = ? AND released_at IS NULL ORDER BY provider, account",
                    (task_id,),
                )
            ]
        finally:
            conn.close()

    def release_wait(self, task_id: str, provider: str, account: str, reason: str) -> None:
        def operation(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE provider_waits SET released_at = ?, release_reason = ? "
                "WHERE task_id = ? AND provider = ? AND account = ? AND released_at IS NULL",
                (_stamp(self.now()), reason, task_id, provider, account),
            )

        self.store._write(operation)

    def append_task_event(
        self,
        task_id: str,
        event_type: str,
        *,
        actor: str,
        evidence: Iterable[Mapping[str, Any]],
        details: Mapping[str, Any],
    ) -> None:
        """Journal ``provider_wait`` / ``provider_ready`` style events in the immutable log."""

        def operation(conn: sqlite3.Connection) -> None:
            self.store._append_event(
                conn,
                task_id=task_id,
                event_type=event_type,
                from_state=None,
                to_state=None,
                actor=actor,
                evidence=evidence,
                details=details,
            )

        self.store._write(operation)

    # -- internals -------------------------------------------------------------------------
    @staticmethod
    def _row(conn: sqlite3.Connection, provider: str, account: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM provider_availability WHERE provider = ? AND account = ?",
            (provider, account),
        ).fetchone()

    def _set_available(
        self, conn: sqlite3.Connection, provider: str, account: str, *, source: str, reason: str | None
    ) -> None:
        stamp = _stamp(self.now())
        conn.execute(
            "INSERT INTO provider_availability(provider, account, status, source, reason, observed_at, updated_at) "
            "VALUES (?, ?, 'available', ?, ?, ?, ?) "
            "ON CONFLICT(provider, account) DO UPDATE SET status = 'available', limit_kind = NULL, "
            "reason = excluded.reason, source = excluded.source, retry_at = NULL, next_probe_at = NULL, "
            "probe_count = 0, limit_count = 0, probing_since = NULL, observed_at = excluded.observed_at, "
            "updated_at = excluded.updated_at",
            (provider, account, source, reason, stamp, stamp),
        )

    def _apply_limit(
        self,
        conn: sqlite3.Connection,
        provider: str,
        account: str,
        signal: LimitSignal,
        existing: sqlite3.Row | None,
        *,
        source: str,
        observation_key: str | None,
        balance_endpoint: bool,
        clear_probe: bool,
    ) -> None:
        now = self.now()
        credits = signal.kind is LimitKind.CREDITS_EXHAUSTED
        was_limited = existing is not None and existing["status"] in {
            AvailabilityState.LIMITED.value,
            AvailabilityState.CREDITS_EXHAUSTED.value,
        }
        limit_count = (existing["limit_count"] if was_limited else 0) + 1
        retry_at = None if credits else signal.retry_at
        previous_retry = _opt(existing["retry_at"]) if existing is not None else None
        if (
            not credits
            and was_limited
            and previous_retry is not None
            and previous_retry > now
            and (retry_at is None or retry_at < previous_retry)
        ):
            # A reset never moves earlier: a hint-less or earlier repeat must not shorten the wait.
            retry_at = previous_retry
        previous_next = _opt(existing["next_probe_at"]) if existing is not None else None
        if (
            not credits and retry_at is not None and retry_at == previous_retry
            and previous_next is not None and previous_next >= retry_at
            and not clear_probe
        ):
            next_probe = previous_next  # same reset: keep the jitter already drawn (restart-stable)
        else:
            next_probe = schedule_next_probe(
                signal.kind,
                now=now,
                retry_at=retry_at,
                limit_count=limit_count,
                balance_endpoint=balance_endpoint,
                jitter_seconds=self.jitter() if retry_at is not None else 0.0,
            )
        status = AvailabilityState.CREDITS_EXHAUSTED if credits else AvailabilityState.LIMITED
        stamp = _stamp(now)
        conn.execute(
            "INSERT INTO provider_availability(provider, account, status, limit_kind, reason, source, "
            "retry_at, next_probe_at, limit_count, last_observation_key, observed_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(provider, account) DO UPDATE SET status = excluded.status, "
            "limit_kind = excluded.limit_kind, reason = excluded.reason, source = excluded.source, "
            "retry_at = excluded.retry_at, next_probe_at = excluded.next_probe_at, "
            "limit_count = excluded.limit_count, "
            "last_observation_key = COALESCE(excluded.last_observation_key, last_observation_key), "
            "probing_since = CASE WHEN ? THEN NULL ELSE probing_since END, "
            "observed_at = excluded.observed_at, updated_at = excluded.updated_at",
            (
                provider, account, status.value, signal.kind.value, signal.kind.value, source,
                _stamp(retry_at), _stamp(next_probe), limit_count, observation_key, stamp, stamp,
                1 if clear_probe else 0,
            ),
        )


__all__ = [
    "AvailabilityState",
    "AvailabilityStore",
    "DEFAULT_ACCOUNT",
    "ProbeResult",
    "ProviderAvailability",
    "default_jitter",
    "schedule_next_probe",
]
