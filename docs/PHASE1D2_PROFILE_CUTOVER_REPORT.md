# Phase 1D2 Profile Cutover Report

## Checkpoints

- Checkpoint A: `df40988fd0ca14b835b4c394862755a06f669559` (`feat(supervisor): integrate config-driven execution routing`).
- Checkpoint B: the commit containing this report (`feat(supervisor): cut over mock truth slice to profile routing`); its non-self-referential hash is recorded in the final implementation response.

## Profile-run setup

`tests/supervisor/test_profile_cutover.py` creates completely independent repositories, artifact
roots, and SQLite databases for `mock_a` and `mock_b`. Both receive the same logical ticket (the
repository-authority path necessarily identifies its own disposable repository), task policy,
implementation plan, review plan, supervisor code, verification, and integration logic. Fixture
base commits are date-pinned so their base SHA and every non-path ticket field are identical. The
only routing-policy difference is the explicitly selected profile.

The normal `DemoFixture.supervisor(profile=...)`, `run_demo(profile=...)`, and CLI `--profile`
path now build `ConfiguredExecutionService`. The CLI accepts only `mock_a` and `mock_b` and defaults
explicitly to the safe mock profile `mock_a`; it cannot silently select a real-provider profile.

## Expected and actual selections

All expected selections matched:

| Profile | Logical role | Provider | Independence group | Model alias | Native model ID |
|---|---|---|---|---|---|
| `mock_a` | `parent_orchestrator` | `mock_a_provider` | `mock_group_a` | `mock_model_a` | `mock-a` |
| `mock_a` | `implementation_worker` | `mock_b_provider` | `mock_group_b` | `mock_model_b` | `mock-b` |
| `mock_a` | `standard_reviewer` | `mock_c_provider` | `mock_group_c` | `mock_model_c` | `mock-c` |
| `mock_b` | `parent_orchestrator` | `mock_c_provider` | `mock_group_c` | `mock_model_c` | `mock-c` |
| `mock_b` | `implementation_worker` | `mock_a_provider` | `mock_group_a` | `mock_model_a` | `mock-a` |
| `mock_b` | `standard_reviewer` | `mock_b_provider` | `mock_group_b` | `mock_model_b` | `mock-b` |

The parent role is resolved and asserted but is not invoked.

## Lifecycle and evidence equivalence

Both runs produced exactly:

```text
READY -> RUNNING -> SELF_TEST -> REVIEW -> INTEGRATION -> DONE
```

The source diff, candidate/integration deterministic test command and result evidence, reviewer
`APPROVED` verdict with zero findings, integration booleans, exact-SHA verification, and final Git
tree are equal. Provider and model identities differ exactly as the profiles require. No state was
added, skipped, or reordered.

## Snapshot proof

Every implementation and review execution has a full verified snapshot and immutable artifact.
The tests verify artifact ID/hash linkage, resolved-config hash, selected profile, logical and
lifecycle roles, `mock_local` engine, selected provider/group/model/native ID, subscription billing,
candidate alias and selected trace, ready availability records, zeroed initial retry context, and
empty credential references. Review snapshots name the exact persisted implementation snapshot as
their contributor constraint. Snapshot values agree with execution columns and convenience
metadata.

## Invocation counts

Each successful profile run has exactly two gateway calls:

- one call to its selected implementation provider;
- one call to its selected review provider.

No unused mock provider is called. Composition instantiates only configured local-mock adapters;
no disabled or real adapter is constructed or invoked.

## Restart and retry proof

The dedicated profile-change recovery test persists a `mock_a` implementation snapshot and intent,
simulates process death at the uncertain-outcome boundary, rebuilds the supervisor with `mock_b`,
and observes no new adapter call, no `mock_b` substitution, no snapshot replacement, and the
existing fail-closed `ESCALATED` result. Task revision count remains zero. The recovered execution
keeps the original `mock_a` provider and snapshot facts.

The known-terminal retry test enables a contained two-invocation policy, supplies persisted timeout
history and invocation counts, and proves the next invocation gets a distinct ID and snapshot while
both artifacts remain verifiable and immutable.

## Independence proof

For each profile, a controlled config mutation gives its configured reviewer the implementation
independence group. Resolver rejection occurs before review invocation, only the implementation
adapter is called, the task becomes `BLOCKED`, and neither review nor integration evidence exists.
The unchanged state-store defense-in-depth test separately proves that an artificially persisted
same-organization approval cannot enter `INTEGRATION`.

## Secret-absence proof

The two-profile test supplies explicit OpenAI, Anthropic, DeepSeek, AWS, and unrelated secret
sentinels. Mock routes select no credential reference, and observed adapter environments contain
only `ORCHID_EXECUTION_ID` and `ORCHID_INVOCATION_ROLE`. Sentinel values are absent from task and
worker representations, worker reports, snapshots and snapshot artifacts, invocation/result
artifacts, execution metadata, events, diagnostics represented in the run, test/review/integration
evidence, process logs, captured provider requests, and captured provider results.

## Compatibility and normal cutover

`DemoFixture.legacy_supervisor()` is the deprecated one-window wrapper. It continues to construct
`mock-worker` and `mock-reviewer`, has no configuration snapshot, and remains covered by a complete
successful run. `TruthSliceSupervisor` rejects mixing legacy inputs with a configured service.
Normal demo/factory construction no longer accepts or chooses provider names; it requires the
explicit/safe-default mock profile and resolves every implementation and review call.

Provider timeout under configured routing remains normalized as `timed_out`; when its configured
route has no further invocation authority, the role's `provider_wait` decision is used without
consuming a task revision retry. Product test failure and review rejection retain the existing
`RETRYABLE` task-revision semantics.

## Files and tests

Checkpoint B creates:

- `docs/PHASE1D2_PROFILE_CUTOVER_REPORT.md`
- `tests/supervisor/test_profile_cutover.py`

It modifies:

- `docs/TRUTH_SLICE_REPORT.md`
- `src/supervisor/demo.py`
- `src/supervisor/supervisor.py`
- `tests/supervisor/test_truth_slice.py`

The completion gate passed with 284 full-suite tests, 11 independently run truth-slice tests,
6 execution tests, and `git diff --check`.

## Rollback and remaining work

Rollback is a normal revert of the Checkpoint B commit, restoring the explicit Checkpoint A test
factory while leaving the legacy wrapper available. There is no database or serialized-contract
migration to reverse.

Before a real Codex adapter: define and implement only the already-configured process-backed adapter
boundary, real preflight/auth behavior, OS-process uncertain-outcome reconciliation, qualification
evidence, and the deferred concurrency admission policy. This phase does not implement or start a
Codex, Claude Code, OpenCode, DeepSeek, or direct API adapter.
