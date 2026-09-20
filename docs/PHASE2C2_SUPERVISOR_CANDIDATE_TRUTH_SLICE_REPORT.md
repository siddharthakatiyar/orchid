# Phase 2C2 — blocked offline supervisor candidate checkpoint

**Partial implementation; the supervisor-owned candidate truth slice did not run
and DONE is not claimed.** The current host's Bubblewrap executable fails the
existing pinned launch identity. The existing qualification refresh mechanism
rejects that same identity before creating its qualification directory. This
checkpoint retains the tested preparation API and STOP_ALL ordering correction;
it does not connect an unvalidated candidate route to the lifecycle.

Starting branch: `integration/mvp-foundation`.
Starting HEAD: `d020aa23a32aed29a2f6330bd297ec328327a588`.
The branch, exact HEAD and clean tree were verified before editing. The original
mock defaults and production routing remain unchanged.

## Concrete blocker and stopping state

`providers.codex_launch.observe_parent_launch` requires the reviewed executable
at `/usr/bin/bwrap` to match:

```text
expected SHA-256: 0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0
observed SHA-256: 523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6
```

The observed file is root-owned, mode `0755`, 80,424 bytes. Ownership and mode do
not substitute for the required byte identity. Both direct launch observation
and `run_codex_host_qualification` fail with **`Bubblewrap identity changed`**.
The refresh stops before its version/probe commands and before creating its
output directory. No pin, qualification hash, expiry, native binary, host setting
or authentication setting was changed to work around this failure.

The new native-retirement prerequisite fixture stops in **DRAFT**, with zero
attempts, executions and reviews. There is no C2 implementation assignment,
worker completion, candidate SHA, reviewed SHA, integrated SHA, main advance or
DONE record. The principal supervisor candidate proof was not started. This is
not the historical C1 RUNNING fixture, and C1 was not manually advanced.

The scaffold and managed-transport helpers also ran during preparation, using
only generated fixture data and zero-turn/non-generation helpers. They cannot
establish the missing launch qualification. Their interim code bindings are not
advertised as final-checkpoint qualifications. No real model or API invocation
occurred and no live allowance was created or reused.

Retained root:
`/home/<USER>/.orchid-supervisor-candidate-20260920`.
`host-blocker.json` records both rejections; `retirement.log` records the actual
prerequisite failure; `state-at-blocker.json` records the stopping state.

## Completed preparation API

`prepare_candidate_proposal` accepts optional `selected_operation` and
`configured_service` arguments. Without them, its existing implementation-only
smoke configuration requirement remains in force.

Trusted offline composition can pass a `PreparedInvocation` already selected by
its normal `ConfiguredExecutionService`. Preparation then:

- preserves that service, resolver result, selected target, invocation ID,
  original immutable snapshot, child environment and composition gateway;
- requires a persisted `local_mock` implementation operation belonging to the
  source task/project/execution, with the selected target reconstructed from the
  same snapshot;
- retains the existing single-invocation, subscription/no-credential and adapter
  restrictions;
- keeps enabled reviewer configuration and policy intact, without generating a
  second implementation snapshot or constructing an unrelated routing config;
- rejects contradictory target, execution, service or resolved configuration,
  and rejects a selected real-provider operation.

The tests exercise the real configuration loader, resolver, composition and
snapshot persistence. They prove one unchanged implementation snapshot across
preparation, then a separate reviewer snapshot with a different independence
group. They perform no provider invocation and do not claim an approved review.
This API is preparation for the supervisor connection; no lifecycle dispatch
strategy is enabled by this checkpoint and no strict YAML field was added.

## STOP_ALL ordering correction

The reported `CANCELLED -> RETRYABLE` gap exists in the previous code: the failure
handler's cancellation check and its transition were separate store transactions.
STOP_ALL could win between them. The earlier C1 timing failure is consistent with
this window; its exact scheduling is not recoverable from the old log. The new
barrier tests force that ordering through the actual transition boundary.

`StateStore.transition_task(unless_stopped=True)` checks terminal state and
STOPPED mode inside the same write transaction as the proposed transition. If
stop authority has won, it preserves state/retry count and appends only a
`late_transition_suppressed` diagnostic. It does not catch or suppress an
invalid-transition exception. Supervisor retry, block, routing-exhaustion and
uncertain-invocation failure handlers use this guard and do not mark a suppressed
transition as applied.

Successful execution ingestion adds an optional transactional `expected_state`
guard; review persistence adds `require_active`. Supervisor ingestion uses these
checks so a late provider success or review approval cannot acquire authority
after STOP_ALL. Lost active-stage authority raises `ClaimUnavailableError`.
The supervisor returns STOP_ALL for this explicit exception only when the global
control mode is STOPPED; other claim errors still propagate.

Before a new configured dispatch, the normal control checkpoint applies.
Registering a cancellation token after STOP_ALL immediately cancels it, closing
the late-registration window. Both configured and legacy dispatch reject an
already-cancelled token. Existing process cleanup and PAUSE/RESUME machinery are
retained; PAUSE does not invalidate completion evidence already persisted.

Deterministic tests cover:

- STOP_ALL after the handler reads state but before its RETRYABLE/BLOCKED write;
- the real failed mock-fixture verifier returning into that ordering;
- configured implementation and reviewer failures returning after cancellation;
- implementation success, reviewer success and review approval arriving at their
  persistence boundaries after cancellation;
- unchanged CANCELLED state, zero new retries, no late approval/integration or
  restarted provider dispatch, and empty supervisor active-token ownership;
- normal RETRYABLE behavior when cancellation does not occur.

The original truth-slice module independently covers cancellation of an active
owned mock process and PAUSE/RESUME. Its mock_a/mock_b lifecycle and existing
native-review SHA guard were not replaced.

## Historical preservation

All **488 C4 files and nine dependencies** and **290 C1 files and one dependency**
matched their retained hashes. Original code bindings were verified against their
historical Git objects, not rewritten for current code. SQLite task facts were
read from copied database/WAL bytes; original database hashes remained unchanged.

| Historical fixture | State | Attempts | Executions | Reviews | Candidate |
| --- | --- | --- | --- | --- | --- |
| C4 | DRAFT | 0 | 0 | 0 | `3f9c7f7ae1549caf2d1ac53fe6c83a3e818739c8` |
| C1 | RUNNING | 1 | 1 | 0 | `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7` |

Both historical main/control refs remain
`fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`. C1's assigned ref remains its candidate.
No native proposal, worker report, candidate ref, historical task or consumed
allowance was modified. `historical-preservation.json` records the independent
hash, code-object, state and ref checks. This is preservation evidence, not a new
claim of current-host contained qualification or C2 final-chain reopening.

## Validation

**The full-suite gate failed: 930 passed, 157 failed and 51 setup errors in
743.99 seconds.** Code and tests were frozen before the single requested final
run, which exited with status 1:

```text
PYTHONPATH=src python -m pytest -q --durations=15
```

Final focused gate: **110 passed in 45.59 seconds**, covering new cancellation
and selected-operation tests, configured execution, profile cutover, state,
original truth slice and candidate proposal tests. Independent original truth
slice: **11 passed in 6.03 seconds**. The new tests total 17; repeated development
and supplemental runs are not counted as additional unique tests.

The 151 provider/runtime failures raise the unchanged `Bubblewrap identity
changed` guard directly. The remaining six failures and all 51 setup errors are
in the existing candidate-completion and contained-completion modules: required
checks are `not_run` with `applicable_qualification_unavailable`, so positive
completion/setup assertions cannot succeed. No new selected-operation or
cancellation test failed. These results do not constitute a green full-suite
gate; the affected real contained route remains blocked.

| Existing module | Failures | Setup errors |
| --- | --- | --- |
| Candidate completion | 1 | 38 |
| Contained completion | 5 | 13 |
| Codex account runtime | 37 | 0 |
| Native retirement | 22 | 0 |
| Restricted trial authorization | 39 | 0 |
| Restricted trial successor | 21 | 0 |
| Second writer trial | 19 | 0 |
| Third writer trial | 13 | 0 |

Logs: `focused-final.log`, `truth-slice.log`, `full-suite.log` under the retained
root. `full-suite-analysis.json` lists all failed/error case identities and
retained not-run disposition examples. `git diff --check` passes. The
[evidence index](phase2c2_supervisor_candidate_evidence.json) binds these actual
results, the blocker, historical preservation and current changed code. No
second full-suite run or qualification bypass was used.

## Remaining C2 work and final checkpoint

The full sequence remains unproved: supervisor-owned candidate assignment and
dispatch; external worktree composition; contained SELF_TEST and integration
checks; independently grouped mock review through normal persistence; exact
approved main CAS and DONE; authorized-ref reopening and the requested restart/
tampering matrix. No C2 reviewed or integrated SHA can be reported.

Resuming that sequence requires an explicitly approved applicable launch identity
and successful existing qualification refresh. This checkpoint grants no host
repair, security-policy change or live provider activation. Candidate completion
remains restricted to the original C1 offline route. Independent behavioral
acceptance still does not substitute for provider review.

Final HEAD is the single commit containing this report, resolvable with
`git log -1 --format=%H -- docs/PHASE2C2_SUPERVISOR_CANDIDATE_TRUTH_SLICE_REPORT.md`.
Its actual hash is returned in the completion message. Finish on
`integration/mvp-foundation` with a clean tree and no push.

## Subsequent maintenance review

The [Bubblewrap requalification report](PHASE2C2_BUBBLEWRAP_REQUALIFICATION_REPORT.md)
records the later authenticated package review and security prerequisite stop.
The failed full-suite outcome and partial C2 status above remain historical facts.
