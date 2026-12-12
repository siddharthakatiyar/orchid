# Orchid Execution API contracts

**Status: `v1`.** Two transports implement the contract: `orchidctl … --json`
([`docs/ORCHIDCTL.md`](../docs/ORCHIDCTL.md)) and the loopback HTTP server `orchidctl serve`
([`docs/EXECUTION_API.md`](../docs/EXECUTION_API.md)). Changes follow the versioning rules below.

Owner: Orchid. Consumers: F.R.I.D.A.Y. (and later any other client).

## Files

| File | What it is |
|---|---|
| `execution-api.v1.json` | JSON Schema (draft 2020-12) for every Execution API document. `kind` is the discriminator. |
| `plan.v1.json` | JSON Schema for the planner's documents (`plan_submission`, `plan`, `plan_list`, `plan_action_request`, `plan_action_result`, `plan_event_page` with its `plan_event` items, and the `plan_draft` a planner returns). See [docs/PLANNER.md](../docs/PLANNER.md). |
| `examples/valid/*.json` | Documents that must validate. |
| `examples/invalid/*.json` | Documents that must be rejected; each exercises one rule. |
| `validate_examples.py` | Runs both sets. `uv run --with jsonschema python3 contracts/validate_examples.py` |
| `tests/orchidctl/` | Contract tests: every document `orchidctl` and the HTTP server emit validates against the schema. |

## Surfaces

| Endpoint | Document `kind` |
|---|---|
| `POST /v1/tasks` | `task_submission` |
| `GET /v1/tasks/{id}` | `task` |
| `POST /v1/tasks/{id}/actions` | `action_request` → `action_result` |
| `GET /v1/events?since=<cursor>` | `event_page` (contains `event` items) |
| `GET /v1/capacity` | `capacity` |
| any non-2xx response | `error` |

The same documents travel over `orchidctl … --json` (`submit`, `status`, `cancel`,
`events --since`, `capacity`) and over HTTP. The HTTP layer is a transport, not a second contract;
`tests/orchidctl/test_server.py` compares the two.

## Field sources (no invented vocabulary)

- `state` and `attempts[].status` use Orchid's real `TaskState`
  (`src/state/models.py`) and the values written to `task_attempts.status`.
- `task` mirrors the frozen contract in `src/contracts/task.py`: `risk`,
  `objective`, `requirements`, `owned_files`, `prohibited_files`,
  `frozen_interfaces`, `non_goals`, `acceptance_criteria`, `required_tests`,
  `required_commit`, `required_report`, and `contract_version` = `"1"`
  (`CONTRACT_VERSION`, `src/contracts/worker.py`).
- `provider.*` aliases use Orchid's `ALIAS_PATTERN`; `required_capabilities`
  uses its `Capability` enum; `billing_mode` and `on_exhausted` use its config
  enums.
- `capacity.providers[].status` uses the seven availability states from
  roadmap §7.4, not Orchid's internal lowercase `AvailabilityStatus`.

## Scope amendments (additive in v1)

**Compatibility rule (also `x-forward-compatibility` in the schema).** Consumers MUST ignore unknown event types and MUST
ignore unknown optional fields in anything Orchid sends: the schema's closed objects document what is emitted, they are not
a licence to reject. Orchid in turn only emits the additions below to projects that **opted in**: the three
`scope_amendment_*` event types, `approval_required`, and the `reason_code` values `scope_amendment_required` and
`scope_amendment_denied` appear only when the project's standing policy has a `scope_amendment` section. A project without
it sees exactly the pre-existing vocabulary, so a strict v1 consumer keeps working until its owner turns the feature on, and
then only needs to tolerate the new types. (Events already recorded stay in the log if the section is later removed.)

[docs/SCOPE_AMENDMENTS.md](../docs/SCOPE_AMENDMENTS.md) added, without a version bump (rule 4: output-only enum values and
optional fields): the event types `scope_amendment_requested`, `scope_amendment_approved` and `scope_amendment_denied`
(`payload_scope_amendment`); an optional `reason_code` on `approval_required`; and `approve` for gates named
`scope_amendment:<id>` (the `approve` action itself, its fields and its action enum were already in v1). The worker-side
request is an optional `scope_amendment` object in `worker_output/v1` (`src/contracts/worker.py`), which is not part of this
schema. `validate_examples.py` fails if no valid example exercises these.

## What the schema deliberately does not decide

These are server-side checks that JSON Schema cannot state (or that would
duplicate Orchid's transition table). They stay in Orchid and must be covered by
contract tests once the API exists:

- `owned_files` × `prohibited_files` overlap, and duplicate `test_id` values.
- `base_sha` reachability from `base_ref`; `repo.url` must be cloneable.
- Action legality: the action × current `state` check against
  `ALLOWED_TRANSITIONS`. A schema-valid `cancel` on a `DONE` task is refused at
  runtime with `accepted: false`. A `cancel` on any other non-cancelled state is intake: `accepted: true`,
  `status: "pending"`, state unchanged until the supervisor applies or refuses it.
- Budget arithmetic (`used <= limit`), `attempts.used <= attempts.limit`, and
  monotonic event sequences across pages (per-page strict increase plus
  `next_cursor` ordering).
- `retry_at` being in the future relative to `observed_at`.

## Versioning rules

1. `schema_version` is the const `orchid.execution-api/v1` on every document.
   The URL path stays `/v1`.
2. **Additive, optional** fields may be added inside v1. Consumers MUST ignore
   unknown *fields* (and unknown event types: rule 4) — but the schemas close every object with
   `additionalProperties: false`, so a consumer that validates strictly will
   reject them. That tension is deliberate: Orchid owns the document and
   publishes the schema, so additions are announced by a schema release and
   consumers re-pin it. If third-party consumers appear, the rule flips: keep
   closed schemas for requests (Orchid must reject unknown input) and relax them
   for responses.
3. **Breaking** changes (renaming a field, changing a type, tightening a
   constraint, removing a value from an enum that a client sends) bump the const
   to `orchid.execution-api/v2` and the path to `/v2`. Orchid may serve v1 and
   v2 concurrently; there is no in-place mutation of v1.
4. Adding a value to an *output-only* enum (for example a new event `type`) is
   additive: consumers MUST ignore values they do not know, and Orchid only emits a new value to projects that opted into
   the feature behind it. Adding a value to an *input* enum (for example `action`) is
   breaking for strict clients and needs a version bump.
5. `TaskState` values are part of v1. Adding a state is a breaking change for
   consumers that switch on it.

## Open questions

1. **`kind` on the wire.** The single-file schema needs a discriminator, so every
   document carries `kind`. An HTTP server could omit or ignore it because the
   endpoint already implies the type. Keep it (self-describing documents, useful
   for logs and the CLI) or drop it and split the schema per endpoint?
2. **Idempotency.** The submission has no `Idempotency-Key` header: the pair
   (`correlation_id`, `revision`) is the key, per the roadmap. Actions do carry
   `idempotency_key` because they have no revision. Is that asymmetry right?
3. **`revision` semantics.** The doc treats a new revision of the same
   `correlation_id` as a *new task*. F.R.I.D.A.Y. might expect it to update the
   existing task (a `revise` in place). This is the biggest behavioural
   ambiguity in v1.
4. **Provider pin failure.** `allow_switch: false` plus a dead pin yields
   `PROVIDER_WAIT` forever. Should the capacity document expose the pin as an
   availability key so the client can see the wait before submitting?
5. **Event payload strictness.** Payloads are closed per event type, so a new
   provider-specific detail requires a schema release. An open `details` bag
   beside the typed fields would be cheaper; it also invites drift.
6. **Capacity granularity.** `providers[]` is keyed by
   engine/provider/account/model. A large account set makes this document big;
   is pagination or per-engine summarisation needed?
7. **Auth.** The bearer token and loopback-only binding are specified in
   `docs/EXECUTION_API.md` (transport, not schema); scopes are not modelled.
