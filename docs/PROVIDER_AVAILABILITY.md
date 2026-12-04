# Provider availability and the `PROVIDER_WAIT` reconciler

This describes what is implemented in `src/`. The design target is the usage-limit parking in
`task-state-machine.md` §6.2 and trace §11.4; this is the working, offline-tested subset.

## What it does

A task that hits a provider limit does not fail, retry or block. It moves to `PROVIDER_WAIT`, the
limit is recorded, and a reconciler resumes the task after the provider recovers, with no human
action and no probe before the provider said it would reset.

## Availability model

One row per provider account in `provider_availability` (migration `0003`):

| Field | Meaning |
|---|---|
| `status` | `available`, `limited`, `credits_exhausted` or `unknown` |
| `limit_kind` | `rate_limit`, `usage_window` or `credits_exhausted` |
| `retry_at` | provider-stated reset time (never set for credits; a repeat never moves it earlier) |
| `next_probe_at` | when one probe may run. Never earlier than `retry_at`. Persisted, so a restart does not re-draw the jitter |
| `source`, `observed_at` | where the last observation came from (`message`, `retry_after`, `structured`, `probe`, ...) and when |
| `probe_count`, `limit_count`, `probing_since` | probe accounting and the single in-flight probe marker |

The key is `(provider, account)`; the account defaults to `default`. A provider routes as
unavailable only when every recorded account of it is limited. Every probe is a row in
`provider_probes` (reason, cost, result), written as `started` before the call so a crash leaves
an auditable row that recovery marks `abandoned`. `provider_waits` records which task waits on
which key. Task-level history uses the immutable `events` journal (`provider_wait`,
`provider_ready`, plus the normal `task_transitioned`).

## Signals

`contracts/limits.py` turns a provider signal into a `LimitSignal(kind, retry_at, source)`. Adapters
build it and attach it to `RawAdapterOutcome.limit_signal`; it carries no native error text.
`parse_limit_message(text, now)` understands relative resets ("try again in 2 hours 30 minutes"),
`retry-after`, ISO timestamps, epoch resets, "Dec 5th, 2026 3:04 PM", and "resets 3pm (UTC)", and
treats `insufficient_quota` / "insufficient balance" style errors as exhausted credits. A reset
that is in the past or more than 14 days away is not a usable hint. The mock provider takes
`retry_at`, `retry_after_seconds`, `limit_message` and `limit_kind` in its plan.
Only the mock adapter produces structured signals today. The Codex adapter still reports the limit
without a reset time, so those tasks use the backoff schedule.

## State machine

`PROVIDER_WAIT` was already in the graph. The edges are now exercised and fixed by tests:

* In: `RUNNING -> PROVIDER_WAIT` only.
* Out: `PROVIDER_WAIT -> READY` (resume; consumes no task retry), `RETRYABLE`, `BLOCKED`,
  `ESCALATED`, `CANCELLED`. Never directly to `RUNNING` (only `claim_task` does that) or `DONE`.

The supervisor parks on a provider-limit result in two ways. In configured execution the limit
surfaces as route exhaustion; the supervisor records the limit from the stored result and registers
the wait. In the legacy gateway path it transitions directly. Order is always: record the limit,
register the wait, transition, journal. Each step is idempotent for one execution result, so a
crash in between is repaired when restart replays the stored result. While a provider is
limited, routing sees it as `COOLDOWN` (or `CAPACITY_EXHAUSTED` for credits), so new tasks wait
without calling it. Review-stage limits keep their previous handling.

## Reconciler (`supervisor/provider_wait.py`)

`ProviderWaitReconciler.tick()` runs only while the control mode is `RUNNING` and only for keys
that have a waiting task. Polling policy:

| Situation | Next probe |
|---|---|
| Reset time known | `retry_at` + 1 to 3 minutes of jitter. Nothing before that |
| Rate limit, no reset hint | exponential backoff from 30 s, capped at 15 min |
| Credits exhausted | balance endpoint: every 15 min; otherwise a minimal paid probe at 15 min, 30 min, 1 h (cap 1 h). `notify_topped_up()` makes the next probe due now |

The no-early-probe rule is enforced in `AvailabilityStore.begin_probe`, not only in the reconciler,
which also refuses a second concurrent probe for the same key. A probe that succeeds marks the key
`available`. Waiting tasks are then released gradually, highest `contract.priority` first, through a
token bucket per key (default burst 2, one more every 30 s), as `PROVIDER_WAIT -> READY`. A task
that was cancelled or moved while waiting is not resurrected. A `resume` callback can drive the
supervisor for released tasks. `recover()` abandons probes that a crash left unfinished.

## Driving it: `provider-wait-tick`

Nothing runs `tick()` on its own; an operator command does. `RetryAtElapsedProber` is the prober for
providers with no balance or probe endpoint: once `begin_probe` allows a probe (never before
`retry_at`), it reports the provider available, so the next real attempt is the probe.

```
python -m state.cli --db /path/to/state.db provider-wait-tick
```

It runs `recover()` once, then `tick()` once, and prints the `TickReport` as JSON (plus a `recovered`
list). It is idempotent and safe to run every minute. When the control mode is `PAUSED` or `STOPPED` it
does nothing and reports `"skipped": "control_mode:<MODE>"`. Released tasks are `READY`; re-run the
supervisor for them, exactly as for `RETRYABLE` tasks.

```
# cron (PYTHONPATH=src, from the repo root)
* * * * * cd /path/to/orchid && PYTHONPATH=src uv run --frozen python -m state.cli --db /path/to/state.db provider-wait-tick >> tick.log 2>&1
# launchd: a LaunchAgent with StartInterval 60 and the same ProgramArguments
```

## Not implemented here

Auth-expired and spend-cap states, review-stage parking, rotation between accounts, a real prober
for providers that do have a probe endpoint (`RawOutcomeProber` adapts any adapter call), and a
long-running daemon loop (use the command above from cron or launchd).
