# MVP Foundation Integration Report

## Decision

**Foundation status: not accepted. The repository is not ready for the vertical truth slice.**

The available implementation commits merge cleanly and the repository's 24 deterministic tests
pass after a test-discovery integration fix. Acceptance is nevertheless blocked by material
violations of `docs/FROZEN_CONTRACTS.md`, missing worker reports and task authority records, and
missing contract-level tests. Green component tests do not prove the frozen end-to-end boundary.

This integration did not add a dashboard or a real provider adapter.

## Inputs inspected

- `docs/CONTROL_PLANE_MVP.md`
- `docs/FROZEN_CONTRACTS.md`
- Provider gateway/mock diff: `c5b4b95f6dfc25aabe78580633aaa045c8d73942`
- Git/tmux/process diff: `aacb908c66c1f56295e3d39ede050c35e81a26cf`
- Persistent state diff: `37b36dc43d268a348477df62b3ed21f5719d0971`
- All files and tests added by those three commits

No worker output reports, worker task contracts, or surviving isolated worker worktrees were
available in the repository, reachable refs, or reflogs. There was only one worker-named branch,
`agent/execution/worktree-tmux-process`, containing all three commits sequentially. Consequently,
the reports requested for this audit could not be read, and formal comparison against each
worker's `owned_files`, `prohibited_files`, claimed tests, execution id, and reported head SHA was
not possible.

## Integration result

An integration branch, `integration/mvp-foundation`, was created from `main` at
`db633209a84654381588b63edb8be950f0cecf92`. The only available aggregate worker branch was merged
with `--no-ff` as `dbb8d14` (`merge: integrate MVP foundation workers`). There were no textual
conflicts. The final integration/report commit is the head of this branch.

The three commit-level file sets are disjoint:

| Worker area | Files changed | Ownership assessment |
|---|---:|---|
| Persistent state | 6 | Confined to `migrations/`, `src/state/`, and `tests/state/`. |
| Git/tmux/process | 12 | Confined to `src/execution/process/`, `src/git/`, `src/tmux/`, and their tests. |
| Provider gateway/mock | 10 | Confined to `src/contracts/`, `src/providers/`, and `tests/providers/`. |

No worker modified the frozen documents, dashboard code, or a real provider adapter. Component
boundaries were respected by inspection and no files overlap. Formal ownership compliance is
**unverified**, not confirmed, because the authoritative task contracts and worker reports are
missing.

## Tests run and results

Before the integration fix:

| Command | Result |
|---|---|
| `PYTHONPATH=src python -m unittest discover -s tests -v` | Failed: 3 import errors; the directory/package layout also prevented the other suites from being discovered. |
| `python -m pytest -q` | Failed during collection: 3 import errors in execution, Git, and tmux tests. |

After the integration fix:

| Command | Result |
|---|---|
| `python -m unittest discover -v` | Passed: 24 tests. |
| `python -m pytest -q` | Passed: 24 tests. |
| `git diff --check` | Passed: no whitespace errors. |

The passing tests cover component behaviors only. They do not remove the contract blockers below.

## Contract violations found

### Worker evidence and integration provenance

- All three required worker reports are unavailable. The frozen contract requires one report per
  worker, including blocked or failed workers.
- None of the three worker commits contains `Orchid-Task` or `Orchid-Execution` trailers. Exact
  required values cannot be recovered because the task contracts are also unavailable.
- The workers did not leave three isolated branch/worktree records. All changes appear as three
  sequential commits on one branch, so isolated execution and exact report-to-head correspondence
  cannot be established.

### Persistent state

- The persisted state enum uses `RUNNING`, `SELF_TEST`, `REVIEW`, `INTEGRATION`, `PROVIDER_WAIT`,
  `RETRYABLE`, `ESCALATED`, and `CANCELLED`. The frozen P0 states are `EXECUTING`, `VERIFYING`,
  `REVIEWING`, `REVISING`, `INTEGRATING`, `FAILED`, and the other documented members. This changes
  both enum names and transition meanings.
- The schema has no `supervisor_actions` or `integration_results` rows. The generic immutable event
  ledger does not implement the frozen supervisor action fields, allowed kinds, idempotency key,
  planned/applied/failed lifecycle, or integration result evidence.
- A generic `INTEGRATION -> DONE` transition does not require a successful `MARK_DONE` action,
  integration tests on the rebased SHA, a successful fast-forward, or proof that the default
  branch equals that SHA.
- Readiness accepts an incomplete task payload. It does not validate the full task contract,
  owned/prohibited paths, frozen interface locations, required tests, or required commit/report
  policy before `DRAFT -> READY`.
- Review findings are stored without validating the frozen finding shape or severity/blocking
  rules. Review approval is not bound to the current candidate and verified test SHA, and a
  candidate change does not invalidate prior review/approval evidence.
- Execution roles and statuses are free-form database strings and do not enforce the frozen
  worker or execution-result enums.

### Git/worktree/process boundary

- Worktree branches are `agent/<domain>/<task-id>` and paths/journals are keyed only by task. The
  frozen names are `task/<task-id>/<execution-id>` and `review/<task-id>/<execution-id>`, with a
  new unique branch/worktree for every implementation, revision, and review execution.
- Worktree records use `owner_id` and `domain` rather than the contract's execution identity and
  role, and they cannot represent simultaneous retained attempts for one task.
- Reviewer worktrees are not made read-only at the policy boundary.
- Base resolution proves only that an object is a commit; it does not prove that the base belongs
  to the configured default branch.
- `WorktreeManager.diff()` omits untracked files even though the method describes a complete
  base-to-current-tree diff. An untracked out-of-scope change can therefore be absent from the
  supervisor's diff evidence.
- The process runner is not connected to the provider gateway, so gateway results do not derive
  from the runner's PID, exit, timeout, stdout, or stderr evidence.

### Provider gateway and mock provider

- `ProviderRequest`/`WorkerInput` do not implement the frozen `GatewayRequest` and worker-input
  shapes. Required fields are renamed, nested differently, or absent, including `cwd`,
  `prompt_path`, `context_manifest_path`, `branch`, the frozen `context_manifest`, and
  `accepted_findings`.
- The adapter protocol returns a normalized result directly and accepts a cancellation argument;
  it has no `classify(RawProviderResult) -> AdapterOutcome` step. This violates the frozen adapter
  interface and removes the required deterministic classification boundary.
- `NormalizedOutcome` uses uppercase values such as `SUCCESS`, `FAILED`, `RATE_LIMITED`, and
  `NEEDS_HUMAN`. These are not the frozen adapter or execution-result status enums, and the result
  has no frozen `failure_kind` classification.
- `ProviderExecutionResult` omits required execution-result fields and artifact hashes, including
  `execution_result_id`, task/role/attempt, normalized status/failure kind, observed head SHA,
  worker-report hash/schema validity, and stdout/stderr hashes.
- The gateway does not persist invocation identity before adapter invocation or persist the
  execution result after it returns.
- Worker-output validation makes non-frozen additions (`assumptions`, `unresolved_risks`,
  `acceptance_status`, `logs_artifacts`, and `provider_metadata`) required while treating several
  frozen required fields as optional. Completed output is not required to contain a resolvable
  `head_sha` and commit list, and role/finding contracts are not validated.
- Internal names `files_changed` and `test_results` differ from serialized `changed_files` and
  `tests_claimed`. The mock also places provider/model metadata in the worker report even though
  provider-native model identity must stay outside task and worker contracts.
- Provider selection is caller-directed by `provider_name`; there is no configured cheapest-
  qualified routing or recorded escalation policy.

## Duplicated or divergent interfaces

- Execution outcome is represented three ways: `ProcessResult`, `ProviderExecutionResult`, and the
  SQLite `executions` row. A raw process result can remain a lower-level type, but the gateway and
  persistent execution record need one canonical frozen execution-result mapping. They currently
  use different status vocabularies and identifiers.
- Worker/execution ownership is represented independently by `WorkerInput` and `WorktreeRecord`
  with incompatible names (`repository_path`/`repo_path`, `owner_id`/`execution_id`, and
  `domain`/`role`).
- Cancellation exists as both a cooperative `CancellationToken` and process-runner cancellation,
  but there is no adapter integration that guarantees a gateway timeout terminates the actual
  process group.
- Frozen evidence validation exists only as private state-store logic rather than a shared
  contract type, leaving other producers free to emit incompatible evidence.

## Missing tests

The following deterministic coverage is required before foundation acceptance:

- Exact serialization/validation fixtures for every frozen task, worker input/output, gateway,
  execution result, review finding, evidence, and supervisor action enum and required field.
- The complete frozen task state transition table, explicit forbidden edges, `FAILED` behavior,
  `DONE` immutability, candidate-evidence invalidation, action idempotency, and `MARK_DONE` guards.
- Persistence ordering tests proving an invocation/action is durable before its side effect and
  proving the frozen execution/integration result is durable afterward.
- Worktree tests for implementation/revision/review branch names, unique execution paths, retained
  prior attempts, reviewer read-only enforcement, default-branch ancestry, and untracked files in
  scope checks/diff evidence.
- Provider adapter contract tests for preflight variants, raw-result classification, every frozen
  status/failure kind, unknown non-zero failures, output/report hashes, late timeout mutation, and
  cheap-first/independent routing.
- Review tests for exact candidate SHA, provider-organization independence across every
  contributing execution, finding schema/severity rules, and blocking findings preventing
  integration.
- End-to-end integration tests connecting state, worktree, process runner, gateway, report
  validation, deterministic verification, review, supervisor approval, rebase/test/fast-forward,
  and all four negative truth-slice cases from the MVP document.

## Fixes applied

- Merged the only available aggregate worker branch into a branch created from `main`; no source
  conflict resolution was needed.
- Added a repository test-package boundary so source packages are imported consistently and all
  five component suites are discovered together. Added the missing provider/state test package
  markers.
- Added minimal ignore rules for Python and pytest-generated cache artifacts.
- Made no worker-component behavior changes. Correcting the violations above would be worker-level
  contract implementation, not minimal integration conflict resolution.

## Remaining blockers

1. Recover or regenerate valid worker task/report evidence and establish auditable per-worker
   execution provenance.
2. Bring the state schema and state machine onto the frozen P0 vocabulary and implement durable
   supervisor action and integration result contracts.
3. Bring the gateway, adapter, worker report, and execution result onto the exact frozen v1 shapes
   and persistence ordering.
4. Make worktrees execution-scoped, role-correct, and read-only for review; include untracked
   changes in authoritative scope evidence.
5. Add and pass the missing contract and cross-component deterministic tests.

Until those blockers are resolved and the full deterministic suite remains green, this foundation
must not be accepted and must not be used as the basis of a vertical truth-slice run.
