# Scope amendments

Roadmap Phase 2, "brownfield readiness" (`PLATFORM_ROADMAP.md` 6.2.1). In a real repository a task's `owned_files` is
sometimes slightly too narrow: the fix needs a doc line, a test next to the code, a sibling module. Until now that was a
hard failure (`owned_scope` failed, the attempt was retried, then blocked). A **scope amendment** turns it into a recorded
decision: the worker (or the scope check itself) asks to add paths to `owned_files`; the standing policy approves or denies
the routine cases; anything else goes to the owner. **Every amendment is recorded.**

**Opt-in.** A project without a `scope_amendment` section in its standing policy behaves exactly as before: nothing is
asked, nothing is recorded, a scope failure fails as it always did.

## The request

Two ways in, both end up as one amendment per candidate:

1. **Explicit.** An implementation or revise worker adds an optional field to its `worker_output/v1` report:

   ```json
   "scope_amendment": {"paths": ["docs/api/tokens.md", "src/auth/*.py"], "reason": "the endpoint's reference page documents the changed response"}
   ```

   `paths` are safe repository-relative files or globs (1 to 50; no `..`, no absolute paths, nothing under `.git`), `reason`
   is 1 to 500 characters of untrusted text. The field is absent from reports that do not use it, so existing reports and
   their hashes are unchanged; a review report that carries one is invalid. The mock provider replays a plan's
   `scope_amendment`; the T3 adapter's output schema and prompt describe it. The Codex adapter's output schema is
   hash-qualified and **not** changed, so a Codex worker cannot make an explicit request until it is re-qualified (the
   implicit route below works for every provider).
2. **Implicit.** When the candidate edits files outside `owned_files`, the supervisor treats those paths as a request
   instead of failing the scope check (`implicit_requests`, default `true` inside the policy section).

**A request covers concrete files the candidate actually edited outside `owned_files`.** An explicit glob is expanded
against those files; a pattern that matches none is recorded in `unmatched` and widens nothing. With
`implicit_requests: false` only the files an explicit request names are amended, and any other out-of-scope file still
fails the scope check. Files under `prohibited_files` and the `frozen_interfaces` locations can be requested but are always
denied. The amendment is decided **before** the candidate's gates run, so the gates see the widened scope.

**One diff, bound to the candidate.** "Files the candidate edits" is one NUL-delimited, rename-safe tree diff
(`git diff --name-only -z --no-renames <base> <head>`, `DeterministicVerifier.changed_files`), shared by the amendment gate
and the verifier's scope, prohibited and frozen-interface checks. A rename is a delete of the source plus an add of the
destination, so the source can never escape a check, and names are verbatim (no Git quoting of `café.md`; a non-UTF-8 byte is one distinct lone surrogate, so the raw byte
`0xff` and a literal `\xff` stay different files). The diff is taken with `--ignore-submodules=none`, which overrides
`submodule.<name>.ignore` and `diff.ignoreSubmodules`: a changed submodule gitlink is a changed path whatever the
repository configures, so `never: ["docs/vendor"]` holds. The amendment's
paths come from the diff of the *reported* `head_sha` and are recorded with that `candidate_sha`; if the worktree's `HEAD`
is not that commit (drift after the worker finished) nothing is recorded and verification fails the report against the
observed commit.

## The decision

The policy section (`orchidctl policy set`, [POLICY.md](POLICY.md)):

```json
"scope_amendment": {
  "auto_approve": ["@docs", "@same_directory", "@tests_next_to_owned", "fixtures/*.json"],
  "never": ["legacy/*", "*.sql"],
  "max_paths_per_task": 10,
  "max_amendments_per_task": 3,
  "implicit_requests": true
}
```

| Field | Meaning |
| --- | --- |
| `auto_approve` | Globs, or named rules prefixed `@`. Anything else matching none of these is the owner's call. |
| `never` | Globs that are always denied. **Added to** the built-in floor below; it cannot remove from it. |
| `max_paths_per_task` | Distinct paths approved over the whole task, 0 to 1000, default 10. A request that would exceed it is denied. |
| `max_amendments_per_task` | Amendments recorded for the task (any outcome), 0 to 1000, default 3. `0` allows none. |
| `implicit_requests` | Treat out-of-scope edits as a request. Default `true`. |

Named rules: `@docs` (under `docs/` or `doc/`, or a top-level `README*`/`CHANGELOG*`/`CONTRIBUTING*`),
`@same_directory` (the directory of an owned file or pattern), `@tests_next_to_owned` (a test-named file in an owned
directory, in a `tests`/`test`/`__tests__`/`spec` directory beneath one, or in the top-level `tests/` or `test/`).
A glob with a `/` is anchored at the repository root; one without matches the file name at any depth; `*` crosses `/`.
Paths and patterns are normalised before they are compared (`./` prefixes, `//`, trailing `/`, Unicode NFC); a pattern with
`..`, a backslash, a control character (any `Cc`, such as a newline, tab or U+0085, or a Unicode line or paragraph
separator, U+2028 / U+2029; checked on the raw text, *before* surrounding space is trimmed) or nothing left after
normalising is a policy error, and the stored policy holds the
normalised spelling (`./docs/private/*` is saved and enforced as `docs/private/*`).

**Order, per path:** `prohibited_files` (`prohibited_by_contract`) → frozen interface location (`frozen_interface`) →
`never` (yours, then the built-in floor; `never:<pattern>`) → `auto_approve` (`auto_approve:<rule>`) → owner. The caps are
checked first. A request is all-or-nothing: **one denied path denies the amendment; every path approved approves it;
otherwise the owner sees the whole set.**

**The `never` comparisons ignore case and Unicode form** (a case-insensitive checkout makes `docs/host_pinned_paths.md` the
same file as `docs/HOST_PINNED_PATHS.md`) **without changing what a glob means**: the comparison is per character, under
length-preserving lower, upper and case-fold mappings (never `str.casefold` of the whole string, which turns `ß` into
`ss`), and a deny matches if the spelling as given or any of those matches, so `never: ["docs/file?.md"]` denies
`docs/fileß.md`. `prohibited_files` keep the contract's own glob rule (anchored at the root, whole path, `*` crossing `/`;
a root-only `README.md` does not cover `docs/README.md`), compared in every case spelling. And the protected **directory categories** are matched **at any depth**:
`.github`, `.gitlab`, `.circleci`, `.buildkite`, `.git`, `.claude`, `.codex`, `.cursor`, `terraform`, `infra`,
`infrastructure`, `deploy`, `k8s`, `helm`, `charts`, `ansible`, `migrations`, `alembic`, `db/migrate`
(`policy.scope_amendment.BUILTIN_NEVER_DIRS`): `docs/infra/settings.yaml` and `pkg/.claude/settings.json` are denied like
`infra/settings.yaml`. `prohibited_files` and frozen-interface locations are compared the same way.

**Built-in `never` floor** (always on, whatever the owner writes): CI and release pipelines (`.github/`, GitLab, CircleCI,
Jenkinsfile ...), lockfiles (`*.lock`, `package-lock.json`, `go.sum` ...), secrets (`.env*`, `*.pem`, `*.key`,
`*secret*`, `*credential*` ...), infrastructure (`terraform/`, `*.tf`, `infra/`, `deploy/`, `k8s/`, Dockerfiles, compose
files ...), database migrations (`migrations/`, `db/migrate/` ...), git internals and `CODEOWNERS`, agent instruction files
(`AGENTS.md`, `CLAUDE.md`, `.claude/`: a prompt-injection vector), and Orchid's host-pinned files
([HOST_PINNED_PATHS.md](HOST_PINNED_PATHS.md): the listed ten, plus `docs/HOST_PINNED_PATHS.md`, `runner.py`, `managed.py`
and `managed_launcher.py`). The file patterns are `policy.scope_amendment.BUILTIN_NEVER`, the directories `BUILTIN_NEVER_DIRS`.

## Owner decisions

A request the policy neither approves nor denies waits for the owner:

- The supervisor records the amendment as `pending` and appends `scope_amendment_requested` and an `approval_required`
  event with `gate: "scope_amendment:<id>"`, `decisions: ["approve", "reject"]`, a summary naming the paths and the
  worker's reason, and the new, distinct **`reason_code: "scope_amendment_required"`**.
- **The task stays in `SELF_TEST`.** There is no waiting state in the 12-state machine, and the candidate is kept, so an
  approval continues from the gate rather than redoing the worker's attempt. `serve --loop` drives nothing for it (no
  provider call, no polling) until an answer is queued; `cancel` still works.
- The owner answers with the existing `approve` action: `{"action": "approve", "gate": "scope_amendment:<id>",
  "decision": "approve" | "reject", "reason": "..."}` over `POST /v1/tasks/{id}/actions`, or
  `orchidctl approve <task> --gate scope_amendment:<id> --decision approve|reject [--reason R] [--idempotency-key K]`.
  Any other `gate` is still `501` (no other gate exists).
- **The action is intake.** It writes the decision on the amendment row and an internal `scope_amendment_decision_queued`
  event, answers `accepted: true, status: "pending"` and changes nothing else. The supervisor reconciles it at the top of its
  next pass (`StateStore.reconcile_scope_amendments`): the row becomes `approved` or `denied` (`decided_by: operator`) with
  the matching event, in one transaction.
- **The approval is re-checked when the supervisor commits it**, not when it was queued: the feature must still be on, the
  task still in `SELF_TEST` (a cancelled or stopped task is never widened), and the **current** standing policy must still
  not deny the paths (`never`, floor, prohibited, frozen, caps). If not, the supervisor records the amendment as `denied`
  (`decided_by: policy`, rule `void:task_cancelled`, `void:scope_amendment_disabled` or the vetoing `never:...` rule), widens
  nothing, and the task blocks (when it still waits). A replay of the approving key then answers `accepted: false`,
  `status: "refused"` with the reason, never `applied`.
- **The re-check is inside the write transaction.** It runs against the row being approved and the policy as stored at
  that moment (the supervisor reads the durable standing policy on every decision, not the copy it was built with), so
  an answer queued between a read and the write, or a policy tightened after the supervisor started, cannot bypass it; the
  update itself is a compare-and-set on the row it judged.
- **A policy decision is re-made when it is recorded.** The gate decides with the policy it read, then re-decides inside
  the write transaction that records the amendment, against the standing policy read at that moment and the task's
  amendments as stored (caps included). A `never` path, a lower cap or a removed `auto_approve` rule that lands in between
  is what counts: the amendment is recorded `denied` or waits for the owner, never auto-approved under the old policy; a
  feature switched off in between denies it (`void:scope_amendment_disabled`).
- **The approval is bound to the candidate commit.** If the worktree's `HEAD` is no longer the `candidate_sha` the
  amendment was recorded for (an empty commit, anything), the amendment is denied (`decided_by: policy`, rule
  `void:candidate_drift`) instead of widening, answered or not, and the task blocks; it is never left in `SELF_TEST`.
- **A gate lives exactly as long as its attempt's `SELF_TEST`.** If the task leaves `SELF_TEST` any other way than
  through the gate (cancel, `stop_all`, a recovery block such as `recovery:remote_run_unconfirmed`, an operator's
  transition), the open amendment is denied in the **same transaction** (`decided_by: policy`, rule
  `void:task_<new state>`, e.g. `void:task_blocked`), with its `scope_amendment_denied` event; a queued approval is then
  `refused`. So an earlier attempt's gate can never be answered after a `retry` or `revise` and widen the scope of a later
  attempt, and `serve --loop` never mistakes a later attempt in `SELF_TEST` for one waiting on its owner. Likewise, a gate
  is not opened at all (no row, no `approval_required`) when the task left `SELF_TEST` while the gate was deciding.
- **A restart re-checks a waiting gate.** `serve --loop` does not drive a task that only waits for its owner, so start-up
  recovery (`orchidctl recover`, run by `serve --loop` at start) looks at every waiting gate: one whose candidate did not
  survive (the worktree moved, `void:candidate_drift`, or is gone, `void:candidate_unavailable`) is denied, and the next
  pass blocks the task instead of leaving it waiting on an answer that could never be applied. Recovery never applies a
  queued answer itself; the supervisor does, with the checks above. A closed gate is a change: `orchidctl recover --json`
  lists it as `scope_amendment_closed` and reports `changed: true`.
- **Approval** widens the task's effective `owned_files` durably and the gate runs with it: review, integration, `DONE`.
  **Rejection blocks** the task with `scope_amendment_denied: <paths> (owner)`; the owner then decides: `retry` (a new
  attempt, which is told what was denied and approved, and may ask again, narrower) or `revise` with feedback. The other
  design, retrying inside the original scope without blocking, was not chosen: a worker that needed the path would fail the
  same way again, and a silent retry hides the decision from the owner.
- Refused at intake (`accepted: false`, `409`, not recorded): a gate that is not this task's, one already decided or
  already answered, and a task no longer in `SELF_TEST`.

A **policy denial** (`never`, prohibited, frozen, a cap) blocks the same way, immediately, with the matching rule in the
reason (`scope_amendment_denied: .github/workflows/ci.yml (policy never:.github/*)`). The retry budget is not spent.

**Idempotency.** `approve` uses the action ledger: the same `idempotency_key` and body replays the stored receipt
(`pending`, later `applied`) and writes nothing. `applied` means the owner's answer itself decided the gate; when the
supervisor closed it first (a void, a policy rule, recovery), the replay is `accepted: false`, `status: "refused"` with the
closing rule, for a rejection too (the amendment is denied, but not by the owner); the same key with another body is `409 idempotency_conflict`; another key
after the answer was queued or applied is refused. Creating the amendment is idempotent per `(task, execution)`; blocking uses
the same version-keyed `BLOCK_TASK` action as every other block. A crash after the amendment is recorded, after a denial is
recorded, or between the owner's answer and the supervisor's pass resumes from the row: one amendment, one request event, one
decision event. At most one amendment of a task is ever pending, and only while the task is in `SELF_TEST` for the
attempt it belongs to.

## What is durable, and where

Migration `0008`, table `scope_amendments`: one row per candidate execution with `paths`, `unmatched`, `reason`, `source`
(`explicit`/`implicit`), `status` (`pending`/`approved`/`denied`), `decided_by` (`policy`/`operator`), the matching rule, the
per-path decisions and the owner's queued answer. **The stored task contract never changes.** A task's effective
`owned_files` is the contract's plus the concrete, glob-escaped paths of every approved row, computed from the table on
every supervisor pass, so a restart, a retry or a revision sees the same scope. The context packet of a later attempt carries
`scope_amendments` (what was approved and denied) as data.

## Events

All visible in `GET /v1/events` and `orchidctl events` ([EXECUTION_API.md](EXECUTION_API.md#events)). New output-only event
types (additive in v1): `scope_amendment_requested`, `scope_amendment_approved`, `scope_amendment_denied`, with payload
`{amendment_id, paths, source, reason?}` and, on the last two, `decided_by: {kind: "policy" | "owner", rule?}` and
`decision_reason?`. `approval_required` (already in the schema) is now emitted, with the new optional `reason_code`.
A denial also appears as `blocked` with `reason_code: "scope_amendment_denied"`.

**Compatibility with strict v1 consumers.** The v1 schema closes its objects, so a consumer that validates events strictly
rejects an unknown event type or field. The rule, stated in `contracts/README.md` and as `x-forward-compatibility` in the
schema: **consumers MUST ignore unknown event types and unknown optional fields**, and **Orchid only emits these additions
for projects that opted into `scope_amendment`**. A project without the policy section sees none of them, so enabling the
feature is the moment a consumer must tolerate them. (F.R.I.D.A.Y.'s `validate_event` only checks the envelope and notes an
unknown type once, so it already complies.)

## `orchid bench`

Scoring used to count every file outside the spec's `owned_files` as an unscoped edit (zero tolerance). With amendments the
result row adds `amended_files` (integrated files outside the original contract that an *approved* amendment covers; not
counted as unscoped), `amendments_requested`, `amendments_approved` and `amendments_denied`; the report adds a line and an
`amended` column, and the overall block `tasks_with_amended_files`. Approved paths are compared by exact membership, not as globs, so a literal `docs/notes[1].md` counts as amended. A file the policy or owner denied is not integrated, and a
prohibited file is never amendable, so `unscoped_integrated` still means "an edit nobody decided on was integrated". The mock
engine takes `run_mock(job, scope_amendment_policy=...)` for this; the shipped `mock` engine runs with no policy, as before.

## Not done

- A worker cannot **block and ask first**: the request rides on a completed report, so the edit is already in the candidate.
  A `blocked` report with a request, and widening a path nobody has edited yet, are deferred.
- No dedicated waiting state (`AWAITING_APPROVAL`); the owner's wait is `SELF_TEST` plus a pending row. `GET /v1/tasks/{id}`
  does not list amendments yet (the events do).
- Approval is all-or-nothing per amendment: the owner cannot approve a subset of the paths.
- The Codex adapter cannot make explicit requests (its output schema is hash-qualified); implicit requests work.
- Frozen interfaces and `prohibited_files` can never be amended; changing those is a new submission.
