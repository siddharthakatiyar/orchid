# Orchid MVP Frozen Contracts

## Purpose and compatibility rule

These contracts are the minimum stable boundary between tickets, the supervisor, workers,
provider adapters, verification, review, and integration. They are frozen for the first truth
slice so three implementation workers can build against them without coordinating through
unwritten assumptions.

Every serialized contract carries `contract_version: "1"`. During P0:

- fields marked required may not be removed, renamed, or change meaning;
- enum members may not be silently reinterpreted;
- producers must ignore unknown optional fields and reject unknown enum values;
- additions must be optional unless this document and all affected acceptance fixtures change in
  the same reviewed integration; and
- provider-native payloads must not cross the gateway boundary.

JSON examples below define shape, not a requirement to use JSON as the in-process representation.
Persisted worker and review artifacts are JSON.

## Common identities and evidence

Identifiers are opaque non-empty strings. A SHA field is a full Git object id, never a branch
name. A path in a contract is repository-relative unless its name ends in `_path` and explicitly
states that it is an absolute control-plane path.

An evidence reference has this shape:

```json
{
  "kind": "execution_result|worker_report|test_result|review|diff|integration_result|commit",
  "id": "opaque-id",
  "sha256": "lowercase-hex-or-null",
  "git_sha": "full-git-sha-or-null",
  "path": "artifact-path-or-null"
}
```

At least one of `sha256` or `git_sha` is required. State transitions cite evidence references;
free-form text is never transition evidence by itself.

## 1. Task contract

The task contract is the complete authority granted to an implementation worker. The supervisor
rejects incomplete tasks rather than filling gaps from repository context.

```json
{
  "contract_version": "1",
  "task_id": "CP-0001",
  "project_id": "orchid",
  "repo_path": "/absolute/path/to/repository",
  "default_branch": "main",
  "base_sha": "full-git-sha",
  "risk": "ordinary",
  "objective": "One outcome stated in one or two sentences.",
  "requirements": ["Required observable behavior."],
  "owned_files": ["src/component/**", "tests/component/**"],
  "prohibited_files": ["migrations/**", ".github/**"],
  "frozen_interfaces": [
    {
      "interface_id": "worker-output-v1",
      "locations": ["schemas/worker-output.schema.json"],
      "rule": "May be consumed but not changed by this task."
    }
  ],
  "non_goals": ["No dashboard work."],
  "acceptance_criteria": ["A deterministic assertion that can be independently checked."],
  "required_tests": [
    {
      "test_id": "unit",
      "command": ["make", "test-unit"],
      "timeout_seconds": 900,
      "required": true
    }
  ],
  "required_commit": {
    "minimum_count": 1,
    "message_subject": "imperative summary",
    "trailers": {
      "Orchid-Task": "CP-0001",
      "Orchid-Execution": "${execution_id}"
    }
  },
  "required_report": {
    "schema": "worker_output/v1",
    "relative_path": ".orchid/worker-output.json"
  }
}
```

### Required fields and semantics

| Field | Rule |
|---|---|
| `task_id` | Stable across attempts and revisions. |
| `project_id` | Resolves to exactly one local repository in P0. |
| `repo_path` | Absolute path resolved by the supervisor, not supplied to a provider as authority. |
| `default_branch` | The only integration target. |
| `base_sha` | Resolved and persisted before dispatch; all task diffs are measured from it. |
| `risk` | `ordinary` or `high_risk`. The P0 autonomous truth slice accepts only `ordinary`; `high_risk` blocks for human authorization and may select a strong model. |
| `objective` | One outcome, not a procedure or broad roadmap item. |
| `requirements` | Non-empty list of mandatory product or code behavior. |
| `owned_files` | Non-empty allowlist of repository-relative files or globs the worker may change. No negated globs, `..`, absolute paths, or symlink escapes. |
| `prohibited_files` | Non-empty denylist. Deny wins over ownership. Control-plane policy may add prohibitions but never remove ticket prohibitions. |
| `frozen_interfaces` | Non-empty list of interfaces the worker must preserve. Each entry identifies concrete locations and a plain-language compatibility rule. |
| `non_goals` | Non-empty list that bounds attractive adjacent work. |
| `acceptance_criteria` | Non-empty, independently checkable assertions. They may cite a required test but cannot be only “tests pass.” |
| `required_tests` | Non-empty ordered command list. Commands are argv arrays, not shell strings. The supervisor runs every entry marked required. |
| `required_commit` | Defines minimum commit count, required message behavior, and exact trailers. |
| `required_report` | Defines the worker output schema and repository-relative report location. The report file may be excluded from the integrated diff by policy. |

### Validation invariants

- `base_sha` must be reachable and belong to `default_branch` when the task becomes `READY`.
- Every path named by a frozen interface must be readable from the base commit.
- A path matching both owned and prohibited rules is prohibited.
- The ticket may permit an intentional frozen-interface change only by replacing that interface's
  rule with an explicit, reviewable change requirement before dispatch. Workers cannot self-amend
  the contract.
- Worker prompts repeat the task contract verbatim; summaries may accompany it but cannot replace
  it.

## 2. Worker input/output contract

### Worker input

The supervisor constructs worker input. The worker cannot select its role, branch, worktree,
provider, permissions, or output schema.

```json
{
  "contract_version": "1",
  "execution_id": "exec-opaque",
  "task": {"contract_version": "1", "task_id": "CP-0001"},
  "role": "implement|revise|review",
  "attempt": 1,
  "branch": "task/CP-0001/exec-opaque",
  "worktree_path": "/absolute/isolated/worktree",
  "input_sha": "full-git-sha",
  "candidate_sha": null,
  "context_manifest": {
    "manifest_id": "ctx-opaque",
    "sha256": "lowercase-hex",
    "items": [
      {"source": "repo:src/component/api.py", "sha256": "lowercase-hex", "purpose": "owned implementation"}
    ],
    "omissions": []
  },
  "accepted_findings": [],
  "output_schema": "worker_output/v1",
  "deadline_at": "RFC-3339 timestamp"
}
```

Rules:

- `task` is the complete task contract in the actual artifact; it is abbreviated above only for
  readability.
- `input_sha` is the commit checked out when execution begins.
- `candidate_sha` is required for `review` and is null for the first `implement` execution.
- `accepted_findings` is non-empty only for `revise`; every entry is a frozen review finding.
- The `review` role gets a separate branch/worktree at `candidate_sha` and no write authority.
- Credentials and provider-native model names are absent. The gateway injects credentials and
  records provider selection outside the prompt.

### Worker output

Every worker writes one report even when blocked. Failure to produce a valid report is an
execution failure, never an implicit success.

```json
{
  "contract_version": "1",
  "schema": "worker_output/v1",
  "execution_id": "exec-opaque",
  "task_id": "CP-0001",
  "role": "implement|revise|review",
  "status": "completed|blocked|failed",
  "input_sha": "full-git-sha",
  "head_sha": "full-git-sha-or-null",
  "commit_shas": ["full-git-sha"],
  "changed_files": ["src/component/api.py"],
  "summary": "Concise description of produced work.",
  "requirements_addressed": ["requirement text or stable local index"],
  "tests_claimed": [
    {"test_id": "unit", "command": ["make", "test-unit"], "claimed_exit_code": 0}
  ],
  "findings": [],
  "blockers": [],
  "open_questions": []
}
```

Rules:

- `head_sha` and `commit_shas` are required for completed implementation/revision output and must
  resolve on the assigned branch.
- `findings` is permitted only for `review` and each entry must satisfy the review finding
  contract below.
- `changed_files`, `tests_claimed`, and `summary` are assertions to check, not trusted evidence.
- `status: blocked` requires at least one blocker. `status: failed` means the worker could not
  produce a candidate or valid review; it does not mark the task `FAILED` by itself.
- The supervisor computes the authoritative diff and test results independently.

## 3. Provider adapter contract

All provider calls go through `ProviderGateway.invoke`. Provider adapters implement the following
logical interface and are never called directly by supervisors, runners, or context builders.

```text
ProviderAdapter
  identity() -> AdapterIdentity
  preflight() -> PreflightResult
  invoke(GatewayRequest) -> RawProviderResult
  classify(RawProviderResult) -> AdapterOutcome
```

### Gateway request

```json
{
  "contract_version": "1",
  "invocation_id": "invoke-opaque",
  "execution_id": "exec-opaque",
  "role": "implement|revise|review",
  "model_class": "cheap|strong",
  "cwd": "/absolute/isolated/worktree",
  "prompt_path": "/absolute/generated/prompt",
  "context_manifest_path": "/absolute/generated/manifest",
  "output_schema": "worker_output/v1",
  "output_path": "/absolute/isolated/worktree/.orchid/worker-output.json",
  "deadline_at": "RFC-3339 timestamp"
}
```

### Adapter identity and outcome

`AdapterIdentity` returns stable `provider`, `provider_org`, `adapter_version`, and
`qualified_model_classes`. `provider_org` is control-plane configuration and is the source of
review-independence checks.

`PreflightResult` is `ready`, `unavailable`, or `misconfigured`, with a stable reason code. It
must not make a billable model call.

`AdapterOutcome` returns:

- normalized status: `succeeded`, `provider_failed`, `timed_out`, or `cancelled`;
- normalized failure kind from the execution result contract;
- process exit code when available;
- report path and raw-output artifact paths;
- provider-reported usage when available; and
- stable provider/model identity actually used.

### Adapter invariants

- Same normalized request plus the same captured raw result must classify identically.
- Adapters do not create worktrees, mutate task state, run acceptance tests, decide retries,
  approve review, or integrate code.
- Unknown non-zero provider behavior classifies as `unknown_provider_failure`; it never becomes
  success or an automatic strong-model escalation.
- The adapter may map `model_class` to provider-native names, but native names do not appear in
  task or worker contracts.
- Usage and worker reports are parsed separately. A valid report cannot turn a non-successful
  process result into success.
- The gateway persists invocation identity before the adapter is called and the execution result
  after it returns.

## 4. Execution result contract

The execution result is generated by the gateway/runner, not by the model. It is the authoritative
record of what process ran.

```json
{
  "contract_version": "1",
  "execution_result_id": "result-opaque",
  "invocation_id": "invoke-opaque",
  "execution_id": "exec-opaque",
  "task_id": "CP-0001",
  "role": "implement|revise|review",
  "attempt": 1,
  "status": "succeeded|provider_failed|timed_out|cancelled|invalid_output",
  "failure_kind": null,
  "provider": "configured-provider",
  "provider_org": "configured-organization",
  "model": "actual-provider-model",
  "model_class": "cheap|strong",
  "adapter_version": "adapter-version",
  "started_at": "RFC-3339 timestamp",
  "finished_at": "RFC-3339 timestamp",
  "exit_code": 0,
  "input_sha": "full-git-sha",
  "observed_head_sha": "full-git-sha-or-null",
  "worker_report": {
    "path": "/absolute/path",
    "sha256": "lowercase-hex",
    "schema_valid": true
  },
  "stdout": {"path": "/absolute/path", "sha256": "lowercase-hex"},
  "stderr": {"path": "/absolute/path", "sha256": "lowercase-hex"},
  "usage": {
    "input_tokens": 0,
    "output_tokens": 0,
    "cost_usd": null,
    "provider_reported": false
  }
}
```

`failure_kind` is null only on `succeeded` and is otherwise one of:

```text
provider_unavailable
provider_auth
provider_quota
provider_transient
timeout
cancelled
invalid_output
worker_blocked
worker_failed
unknown_provider_failure
```

Deterministic test failures, scope violations, review findings, and integration conflicts are not
provider execution failures. They are separate evidence handled by the supervisor.

The gateway may report `succeeded` only when the provider process exits successfully and the
required worker report exists and validates. This still does not mean the task or candidate is
correct.

## 5. Review finding contract

Review output is a set of findings about one exact candidate commit. A review verdict is derived
by the supervisor: any `blocking: true` finding prevents integration.

```json
{
  "contract_version": "1",
  "finding_id": "review-local-stable-id",
  "task_id": "CP-0001",
  "review_execution_id": "exec-review-opaque",
  "candidate_sha": "full-git-sha",
  "severity": "critical|major|minor|nit",
  "blocking": true,
  "category": "correctness|security|tests|scope|interface|maintainability|documentation",
  "file": "src/component/api.py",
  "line": 42,
  "summary": "Specific defect statement.",
  "evidence": "Why the exact diff produces the defect.",
  "required_change": "Observable correction, without prescribing unrelated work.",
  "acceptance_test": "Optional deterministic test that would expose the defect."
}
```

Rules:

- `critical` and `major` findings are always blocking. `minor` and `nit` are non-blocking unless
  the reviewer supplies a task-specific justification and the supervisor accepts it.
- `file` is required; `line` may be null only for cross-file or missing-file findings.
- A finding must cite behavior in the candidate diff, an unmet task requirement, a frozen
  interface, or a missing deterministic test. General style preference is at most `nit`.
- Findings must not expand the ticket. Out-of-scope improvements become non-blocking notes or a
  separate future ticket.
- The supervisor rejects findings whose `candidate_sha`, task id, or review execution does not
  match the current review.
- Independence is determined from the execution result's `provider_org`, never from a field the
  reviewer can author.

## 6. Supervisor action contract

Every control-plane decision that can cause a side effect is persisted before the effect is
attempted.

```json
{
  "contract_version": "1",
  "action_id": "action-opaque",
  "idempotency_key": "stable-key-for-task-state-action-input-sha",
  "task_id": "CP-0001",
  "kind": "DISPATCH_IMPLEMENTER",
  "from_state": "READY",
  "to_state": "EXECUTING",
  "candidate_sha": null,
  "reason_code": "ticket_ready",
  "evidence": [{"kind": "commit", "id": "base", "git_sha": "full-git-sha", "sha256": null, "path": null}],
  "created_at": "RFC-3339 timestamp",
  "applied_at": null,
  "status": "planned|applied|failed"
}
```

Allowed `kind` values are:

```text
ACCEPT_TASK
DISPATCH_IMPLEMENTER
DISPATCH_REVIEWER
RUN_VERIFICATION
REQUEST_REVISION
APPROVE_INTEGRATION
INTEGRATE
MARK_DONE
BLOCK_TASK
UNBLOCK_TASK
FAIL_TASK
```

### Required preconditions

| Action | Preconditions |
|---|---|
| `ACCEPT_TASK` | Task contract validates; base SHA is pinned. |
| `DISPATCH_IMPLEMENTER` | State is `READY` or `REVISING`; implementation-worker cap has capacity; unique branch/worktree are recorded. |
| `RUN_VERIFICATION` | Successful implementation/revision execution; schema-valid report; resolvable candidate SHA. |
| `DISPATCH_REVIEWER` | All deterministic candidate checks pass; isolated review branch/worktree exists at candidate SHA; independent adapter is available. |
| `REQUEST_REVISION` | Current candidate has red deterministic evidence or at least one accepted blocking finding. |
| `APPROVE_INTEGRATION` | Tests pass on current candidate; independent review matches it; zero blocking findings; supervisor has validated the exact diff and evidence. |
| `INTEGRATE` | Prior `APPROVE_INTEGRATION` exists for the same SHA; serialized integration slot is free. |
| `MARK_DONE` | Integration tests pass on rebased SHA; fast-forward succeeded; default branch equals that SHA. |
| `BLOCK_TASK` | Progress needs authority or information unavailable to the control plane; reason and evidence are present. |
| `UNBLOCK_TASK` | State is `BLOCKED`; the recorded blocking condition is demonstrably cleared or an amended task contract validates. |
| `FAIL_TASK` | Retry policy is exhausted or a non-recoverable invariant is violated; reason and evidence are present. |

An action is idempotent. Reapplying its `idempotency_key` may reconcile the recorded side effect
but must not dispatch a second worker, run tests twice concurrently, or advance a branch twice.

## 7. Task state machine

### States

| State | Meaning |
|---|---|
| `DRAFT` | Contract exists but has not passed validation. |
| `READY` | Contract and base are valid; eligible for implementation dispatch. |
| `EXECUTING` | One implementation or revision worker owns an isolated branch/worktree. |
| `VERIFYING` | The supervisor is independently checking the candidate diff and required tests. |
| `REVIEWING` | An independent reviewer is examining the verified candidate SHA. |
| `REVISING` | Actionable deterministic failures or blocking findings require a new worker execution. |
| `INTEGRATING` | The approved candidate is being rebased, tested, and fast-forwarded serially. |
| `BLOCKED` | Progress requires human authority, missing information, provider recovery, or repository repair. |
| `FAILED` | Retry authority is exhausted or an unrecoverable invariant failed. Terminal for P0. |
| `DONE` | The tested integrated SHA is the default-branch head and all required evidence exists. Terminal and immutable. |

### Legal transitions

| From | To | Trigger and guard |
|---|---|---|
| `DRAFT` | `READY` | `ACCEPT_TASK`; full task contract valid and base pinned. |
| `DRAFT` | `BLOCKED` | Contract invalid or requires a decision; no worker dispatched. |
| `READY` | `EXECUTING` | `DISPATCH_IMPLEMENTER` persisted; isolated worktree/branch created; concurrency below three. |
| `EXECUTING` | `VERIFYING` | Execution succeeded, report validates, and candidate commit resolves. |
| `EXECUTING` | `READY` | Retryable provider/harness failure with retry authority remaining; no model-class escalation unless failure is capability-related. |
| `EXECUTING` | `BLOCKED` | Auth/quota/manual-input failure or no independent provider path. |
| `EXECUTING` | `FAILED` | Retry policy exhausted or output invariant violated repeatedly. |
| `VERIFYING` | `REVIEWING` | Scope, frozen-interface, commit, and all required test checks pass on the same candidate SHA. |
| `VERIFYING` | `REVISING` | A deterministic failure is actionable and revision authority remains. |
| `VERIFYING` | `BLOCKED` | Scope/prohibited-path breach or unsafe evidence mismatch. |
| `REVIEWING` | `INTEGRATING` | Independent review matches candidate, zero blocking findings, and supervisor records `APPROVE_INTEGRATION`. |
| `REVIEWING` | `REVISING` | At least one accepted blocking finding and revision authority remains. |
| `REVIEWING` | `BLOCKED` | Independence cannot be established, review is malformed repeatedly, or findings require task clarification. |
| `REVISING` | `EXECUTING` | New execution, branch, and worktree are recorded; prior candidate and findings are explicit context. |
| `REVISING` | `FAILED` | Revision/attempt authority exhausted. |
| `INTEGRATING` | `DONE` | Rebase succeeds, required tests pass on rebased SHA, fast-forward succeeds, and default branch equals it. |
| `INTEGRATING` | `REVISING` | Rebase conflict or integration test failure is actionable and revision authority remains. |
| `INTEGRATING` | `BLOCKED` | Default branch moved unexpectedly, repository integrity is uncertain, or safe fast-forward is impossible. |
| `BLOCKED` | `READY` | `UNBLOCK_TASK`; the blocker is cleared. Prior candidate evidence is retained for audit but is not reused to skip implementation or verification. |
| any non-terminal state except `BLOCKED` | `BLOCKED` | Supervisor records a specific missing authority, unsafe condition, or external dependency. |
| any non-terminal except `DRAFT` | `FAILED` | Supervisor records exhausted retry authority or unrecoverable invariant failure. |

There is no direct transition from `EXECUTING` to `REVIEWING`, from `VERIFYING` to
`INTEGRATING`, or from a worker/reviewer result to `DONE`.

### State record invariants

- Exactly one current task state is durable.
- At most one live implementation/revision execution exists per task.
- At most three live implementation workers exist globally, including provider subagents counted
  against the same allowance.
- Every live model execution has one unique branch and worktree; no writable path is shared.
- A candidate SHA change invalidates all prior deterministic test, review, and supervisor approval
  evidence.
- A review is independent only when reviewer `provider_org` differs from every implementation
  execution that contributed commits to the candidate.
- `DONE` requires a successful `MARK_DONE` action and cannot be reopened. A later defect is a new
  task.
- `BLOCKED` and `FAILED` never imply that code was integrated.
