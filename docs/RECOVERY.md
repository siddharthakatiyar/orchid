# Recovery after a reboot or crash

Durable state can say a task is `RUNNING` and a job is alive long after both stopped being true: a power cut, a
crash, or a laptop that slept and restarted. `orchidctl recover` (library: `supervisor.recovery.recover_after_restart`)
reads the state back, asks the process-journal reconciler what is really alive, and moves every task and
worktree to a state that is true. It is idempotent; run it at every start (a launchd agent or cron `@reboot` entry
is enough). It never guesses and never redispatches a provider call.

## What it uses

- `reconcile_process_journal` (the `/proc` implementation on Linux, the `ps` implementation on macOS) for each
  `<execution-id>/process.json` journal found under `--log-root` (default `<root>/journals`, `<root>/logs`). A job is
  *verified live* only if pid, process group, start time, executable and command hash still agree.
- A boot marker (`<root>/state/boot.json`, `host.boot`): the kernel boot id on Linux, `kern.boottime` on macOS. If
  the boot changed, nothing a previous boot recorded as running can be alive, even if a pid happens to match.
- The existing store: `transition_task` (so the usual guards, claim release and event apply) and the worktree
  records. Nothing is added to the schema.

Linux managed (systemd) jobs keep their own boot-id identity check in `execution.process.managed`; recovery does not
replace it.

## Decisions

For every task in `RUNNING`:

| Journals found | Result | Why |
| --- | --- | --- |
| any job verified live (same boot) | left `RUNNING` (`left_live`) | the supervisor may adopt it |
| any journal unreadable or incomplete | `BLOCKED` (`recovery:process_journal_uncertain`) | fail closed; `BLOCKED -> READY` is legal for an operator |
| all gone or finished, and a persisted `execution_result` exists | left `RUNNING` (`resumable`) | the supervisor's restart path consumes the result without spending a retry |
| all gone or finished, no result, retries left | `RETRYABLE` (`recovery:process_gone` / `recovery:previous_boot`) | |
| same, retry budget spent | `BLOCKED` (`recovery:retry_exhausted`) | |
| no journal at all (crashed before spawn) | as the two rows above | nothing can be running |

Each decision is written as a `recovery_report` artifact and cited as evidence on the transition, whose event actor is
`recovery`.

A `SELF_TEST` task waiting for its owner's answer to a scope amendment ([SCOPE_AMENDMENTS.md](SCOPE_AMENDMENTS.md)) is
not driven by `serve --loop` until the owner answers, so recovery re-checks its gate: if the amendment's worktree no longer
sits at the recorded candidate commit (`void:candidate_drift`) or is gone (`void:candidate_unavailable`), the amendment
is denied (`scope_amendment_closed` in the report) and the next pass blocks the task. A queued owner answer is never
applied by recovery; the supervisor applies it with its own checks.

For every `active` worktree whose task no longer owns it (`RUNNING`, `SELF_TEST`, `REVIEW` and `INTEGRATION` do):

- clean checkout: removed (`git worktree remove`), branch kept for forensics, record `retired`;
- directory already gone: Git's stale registration is pruned, record `retired` (`already_gone`);
- uncommitted work, or a directory Git does not list as a worktree of the repository: left untouched, record
  `retained`, reported;
- task `BLOCKED` or `ESCALATED`: kept for the operator, record `retained`.

Exit code 0, or 1 if any step errored (the rest of the pass still ran and the boot marker is not advanced).

## Not covered

An orphan worktree on disk with no state record (a crash between `git worktree add` and the record write) is not
searched for; a resumed task recreates it idempotently. Stale `SELF_TEST`, `REVIEW` and `INTEGRATION` tasks need no
process reconciliation: the supervisor re-enters those stages from durable state.
