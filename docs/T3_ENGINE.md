# T3 Code engine (`t3_thread_v1`)

An optional engine that runs an Orchid worker as a thread in a [T3 Code](https://github.com/pingdotgg/t3code) server,
behind the same provider gateway the native Codex adapter uses. The native Codex adapter stays. Pinned T3 version:
**0.1.13** (tag `v0.1.13`, commit `bc0f04da94f6`, orchestration protocol 2). **Verified live on 2026-12-04:** the wire layer
was corrected to the shapes recorded from a live 0.1.13 server (`tests/fixtures/t3/protocol-0.1.13.json`) and a tiny task
went to `DONE` through the supervisor path with approvals judged by the standing policy. Not verified live: a real `usage_limit`,
Linux headless and the wrapper launch (see the checklist at the end).

What stays in Orchid: the task contract, routing, the availability tracker, reviewer independence, the deterministic
gates on the resulting worktree (scope, required tests, independent review, rebased retest), integration and audit.
What moves to T3: account logins, launching and talking to each harness, the thread transcript. DONE is still decided
by Orchid's gates on the worktree, not by trusting the worker.

Code: `src/providers/t3_adapter.py` (engine), `t3_client.py` (WebSocket client), `t3_protocol.py` (pin, frames, readers),
`t3_approvals.py` (policy gate), `t3_config.py` (config, descriptors, routing helpers).

## Setup

1. Install and pin T3 Code **0.1.13** on the host. Do not auto-update it (`T3CODE_VERSION=0.1.13`); nightlies ship every
   few hours and the orchestration API is unversioned.
2. Add the repository (or each worktree's repository) as a T3 project and note the project id.
3. Issue a **scoped session** for Orchid (next section) and give Orchid its bearer token either in the environment
   (`ORCHID_T3_TOKEN`, or the variable named by `token_env`) or in a file named by `token_file` (a regular file, not a
   symlink, owned by the Orchid user, mode `0600`). The token is never read from, or accepted in, the config file, and is
   never printed or logged.
4. Write the engine config (TOML shown; JSON with a top-level `"t3"` object works too). Unknown keys are refused, so a typo
   cannot silently fall back to a default:

   ```toml
   [t3]
   url = "ws://127.0.0.1:3773/ws"     # the orchestrationProtocol=2 query parameter is added for you
   token_env = "ORCHID_T3_TOKEN"      # default; or: token_file = "/home/orchid/.config/orchid/t3-token" (0600)
   project_id = "<T3 project id>"
   state_dir = "~/.orchid/t3"         # durable attempt records, audit and usage ledgers (mode 0700);
                                      # under `orchidctl serve` the default is <ORCHID_HOME>/t3
   approval_timeout_seconds = 120
   provider_timeout_seconds = 1800    # per attempt, used by `orchidctl serve`
   # allow_plaintext_network = true   # only for ws:// to a non-loopback host (see "Orchid in a VM" below)
   # accepted_server_versions = ["0.1.13", "0.1.15-nightly.20261205.5786"]
   #                                  # exact T3 versions you approved (default: the built-in pin); see "Upgrading the T3 pin"

   [[t3.instances]]
   instance_id = "claudeAgent"        # the T3 provider instance id
   provider_family = "anthropic"      # Orchid independence group: reviewer must differ
   models = ["claude-sonnet-5-5"]
   approval_support = ["approval-required"]

   [[t3.instances]]
   instance_id = "codex"
   provider_family = "openai"
   models = ["gpt-5-codex"]

   # Which instance and model run each Orchid role under `orchidctl serve`.
   [t3.roles.implementation]
   instance_id = "claudeAgent"
   model = "claude-sonnet-5-5"
   # or ranked implementers (see "Implementer routing" below):
   #   candidates = [{ instance_id = "claudeAgent", model = "claude-sonnet-5-5" },
   #                 { instance_id = "codex", model = "gpt-5-codex", risk = { high_risk = -1 } }]
   #   allow_switch = true            # continue on the next one from a checkpoint after a limit (default false)

   # The review role is a ranked chain of reviewers (see "Reviewer chain" below). One reviewer:
   #   instance_id = "codex"
   #   model = "gpt-5-codex"
   # or an ordered list; with neither, every other-family instance in declaration order.
   [t3.roles.review]
   candidates = [{ instance_id = "codex", model = "gpt-5-codex" }]
   same_model_last_resort = true      # default; false = never review on the implementer's model

   # Optional: the read-only planner (docs/PLANNER.md). Without it, plans wait in GENERATING.
   # [t3.roles.plan]
   # instance_id = "claudeAgent"
   # model = "claude-sonnet-5-5"

   # Optional: Orchid project id -> T3 project id (others use project_id).
   [t3.project_ids]
   "acme-api" = "<T3 project id for acme-api>"
   ```

   An instance without `approval-required` in `approval_support` is never eligible, and a role bound to one is refused at
   load. A role must name a declared, enabled instance and one of its declared models, and every reviewer the review role
   names must be on a different `provider_family` than the implementation role (two instances of the same family do not
   count as independent); the only exception is the explicit same-model last resort below. Routing helpers read the same descriptors: `providers.t3_config.eligible_instances` filters (enabled,
   restricted mode, model), and `reviewer_candidates` / `check_independence` apply the independence rule.
5. Allow the engine in each project's standing policy. The engine alias is `t3` and each role's provider alias is
   `t3-<instance_id>`; every T3 approval is judged against this policy (anything outside it is declined):

   ```sh
   orchidctl policy set acme-api policy.json   # {"allowed_engines": ["t3"],
                                               #  "allowed_providers": ["t3-claudeAgent", "t3-codex"],
                                               #  "allowed_commands": [...], "test_commands": ["python -m pytest"], ...}
   ```

6. Start the loop on the T3 engine instead of a `--loop-plan`:

   ```sh
   export ORCHID_T3_TOKEN="$(cat /path/to/t3-token)"   # or set token_file in the config
   orchidctl serve --loop --t3-config /etc/orchid/t3.toml --token-file ~/.config/orchid/api-token
   ```

   `--t3-config` needs `--loop` and excludes `--loop-plan`. At start-up the config is validated, the token is resolved,
   each role's adapter preflight must be `ready` (declared, enabled, model, restricted mode, family, token), and the token
   variable is then removed from the process environment so no worker subprocess (git, tests) inherits it. The selected
   implementer and the review chain are printed to stderr (never the token), for example
   `t3 engine: implementation t3-claudeAgent/claude-sonnet-5-5, review chain t3-codex/gpt-6.2-sol -> t3-opencode/... ->
   last resort t3-claudeAgent/claude-sonnet-5-5 (same model, new thread)`. `require_server_config = false` is refused here: the version pin and
   the auto-routing/auto-resume refusal depend on reading `server.getConfig`. Without `--t3-config`, `serve` behaves
   exactly as before and nothing T3-related is imported.

   Each supervisor the loop builds gets a provider gateway with one `T3ThreadAdapter` for the implementer and one per
   reviewer of the chain, a reviewer selector, the project's policy as
   the approval authorizer, and the availability tracker; the deterministic gates, reviewer-independence check and the
   `PROVIDER_WAIT` path are the supervisor's own. Library use is unchanged: build `T3ThreadAdapter(selected_target=...,
   config=load_t3_config(path), instance_id=..., authorizer=policy_authorizer_factory(...), availability=tracker)` and
   register it like any other adapter (`orchidctl.t3_engine.T3Engine.options_for` is the reference wiring).

### Reviewer chain

A review step is not bound to one fixed reviewer. `[t3.roles.review]` is a ranked chain:

| Form | Chain |
| --- | --- |
| `instance_id` + `model` | that one reviewer (the form older configs use; it behaves as before) |
| `candidates = [{instance_id, model}, ...]` | the list, in order |
| neither (an empty `[t3.roles.review]` table) | every enabled, restricted-mode instance whose `provider_family` differs from the implementer's, in declaration order, each with its first declared model |

Then, unless `same_model_last_resort = false`, the implementer's own instance and model are the last link (default
`true`, an owner decision). Each instance appears with one model (its provider alias is `t3-<instance_id>`).

At each review step the supervisor (`supervisor.review_fallback`) takes the first candidate that is ready:

- its adapter preflight passes;
- the project's standing policy allows its provider call (`allowed_engines`, `allowed_providers`, runtime, billing); a
  refused candidate is skipped and the reason recorded (`policy_refused:...`), it does not fail the task;
- it is not limited per the availability tracker (`t3/<instance>/<model>`): a recorded usage limit whose reset time has
  not passed (or, without a reset time, whose next probe time has not passed) skips it.

The choice is recorded before dispatch as a `review_selection` artifact (`review-selection-<execution id>`, also
`<artifacts>/<task>/<execution id>/reviewer-selection.json`) with the reviewer, its `independence` and why earlier
candidates were skipped, and journalled as a `reviewer_selected` event.

If the review attempt ends in a provider limit (T3's `usage_limit`, a rate limit: `failure_kind = provider_quota`), the
limit is recorded in the tracker and the same step falls over to the next ready candidate, as a new slot
`<review execution id>-r<n>` in the same checkout and a new T3 thread (`reviewer_fallover` event). This spends no task
retry and does not block the task. Each candidate is used at most once per step. Anything else (a verdict, a policy
refusal, a needs-human refusal, a timeout, invalid output, a thread that may still run) ends the step exactly as before.

**Same-model last resort.** When no candidate of another family is ready, the implementer's model reviews, always in a
new thread (a review has its own execution id, so its own launch command and state file; never the implementer's thread
or session). This is an explicit owner override of the reviewer-independence floor for this case only, and it is made
visible: the selection and `review.json` carry `independence = "same_family_last_resort"`, and the `reviewer_selected`
event says so (`orchidctl events` and the execution API show it as a `REVIEW -> REVIEW` change whose reason names
`same_family_last_resort` and the new thread). The supervisor's and the state store's independence checks accept a
same-family review only with that durable selection record naming exactly that execution and provider; every other
same-family review is still refused (`reviewer_not_independent`).

**No reviewer available.** If no candidate is ready (all limited, refused or already tried in this step), the task is
`BLOCKED` with `no_reviewer_available`, followed by `:retry_at=<earliest known reset>` when a limited candidate's reset
time is known, and a `reviewer_unavailable` event lists every candidate and why it could not be used. No retry is spent;
retry the task after the reset.

**Restart.** The selection of each slot is durable, so a restart replays the step: finished slots are read from their
stored results, and the in-flight slot keeps its recorded reviewer (it is never re-picked). A review dispatched before
this version (an invocation without a selection record) keeps the provider its invocation names.

### Implementer routing

`[t3.roles.implementation]` takes one `instance_id` + `model` (exactly as before: no selection, no routing, no new records)
or a ranked `candidates` list. Each candidate is `{instance_id, model}` plus optional static priors the owner sets:

| Key | Meaning |
| --- | --- |
| `prior` | a number added to the candidate's score (default 0) |
| `risk` | task risk (`ordinary`, `high_risk`) -> number added for that risk |
| `size` | task size -> number added for that size; the size is derived from the ticket: `small` up to 3 owned files, `medium` up to 10, `large` above |

The first candidate is the primary (it is the `implementation` role binding everything else reads); at most 8 candidates;
each instance once, and an instance that both implements and reviews uses one model in both roles (one adapter per
instance). Every reviewer listed for the review role must be of a different `provider_family` than at least one
implementer; with no list, the review chain is every enabled instance that is, in declaration order.

**Selection, per attempt** (`supervisor.implementation_routing`, deterministic): candidates are ranked by score, highest
first, ties in list order. The first one that passes is used:

- not already tried in this attempt;
- not out of credit (`credits_exhausted` in the tracker, see "Credit exhaustion") and not limited until a time still in the
  future (`t3/<instance>/<model>`, as for reviewers);
- not API-billed, unless the standing policy allows that spend (owner decision 12: never spend without asking). The host must also approve estimated spending.
- adapter preflight passes; the submission's `provider.constraints` allow it (`allowed_providers`, `allowed_models`,
  `denied_models`; wire aliases are lower-case, so `t3-claudeAgent` is written `t3_claudeagent` there); and the project's
  standing policy allows the provider call.

The choice is recorded before dispatch as an `implementation_selection` artifact (`implementation-selection-<execution
id>`, also `<artifacts>/<task>/<execution id>/implementer-selection.json`: the candidate, its score, and why each better
ranked one was skipped) and journalled as `implementer_selected`. If none passes, nothing is launched: when some candidate
is only limited or out of credit and would pass every other check once it recovers, the task waits in `PROVIDER_WAIT` for
the one of those that comes back first (a known reset before a hint-less backoff, credits last) with an
`implementer_unavailable` event; when every candidate is refused (policy, preflight, constraints, API billing without a
policy that allows it), limited or not, the task is `BLOCKED` with `no_implementer_available`: waiting for a refused
candidate to recover would never let it run.

**Checkpoint and reroute.** When an implementer's attempt ends in a provider limit or credit exhaustion and the task may
switch, the same attempt continues on the next candidate instead of waiting:

1. The limit is recorded in the tracker under the candidate's key.
2. **Checkpoint:** everything the worker left is captured without changing the worktree: its commits since the base stay on
   the branch, and uncommitted and untracked changes (not ignored files, never `.orchid`) are written through a private
   index into a commit object on top of `HEAD`, kept under `refs/orchid/checkpoints/<execution id>-<digest>` in the
   repository. The branch, index and files are untouched (so the commit-format and scope gates see only workers' commits).
   An `implementation_checkpoint` artifact (`implementation-checkpoint-<execution id>`, `checkpoint.json`) records the base,
   head and checkpoint shas, the commits, the changed and uncommitted files, and the partial diff (`checkpoint.diff`, cut at
   4 MiB).
3. The next ready candidate runs as slot `<execution id>-r<n>` **in the same worktree, in a new T3 thread** (its own
   launch `commandId`), with the prompt's authority carrying `checkpoint` (earlier workers, base and head shas, commits,
   changed and uncommitted files, the checkpoint ref) and a rule to continue that work rather than start over, and to
   report the whole attempt. Verification accepts `${execution_id}` trailers of any slot of the attempt (every slot's
   commits are part of the candidate), but only the worker report of the slot that settled it: a report an earlier,
   interrupted slot left behind is stale and fails `worker_report`.
4. `implementer_rerouted` is journalled (`{from, to, why, limit_kind, checkpoint_ref, checkpoint_sha}`). No task retry is
   spent and no new attempt is started; each candidate runs at most once per attempt.

If no other candidate is ready, the task waits in `PROVIDER_WAIT` on the eligible candidate that comes back first: one that
ran out during this attempt, or one skipped before dispatch for a limit (a usage window that resets sooner beats an
implementer that ran out of credit mid-attempt). If the checkpoint
cannot be taken (a git error), nothing is handed over: `implementer_checkpoint_failed`, then `PROVIDER_WAIT` as before.

**Whether a task may switch**: the submission's `provider.constraints.allow_switch` when it says (true or false);
otherwise `[t3.roles.implementation] allow_switch` (default `false`, matching the contract). Without switching, a limit
mid-attempt parks the task in `PROVIDER_WAIT` on that provider exactly as before; the next attempt after the wait is again
routed by score.

**Review after a reroute.** Every family that implemented any part of the candidate is skipped as a reviewer
(`same_family_as_implementer` in the selection record), and the same-model last resort is the implementer that produced the
candidate. With two families both implementing, the reviewer must be a third family or that last resort.

**Restart.** Selections, results and checkpoints are durable and replayed in order: finished slots are read from their
stored results, a recorded checkpoint is reused (never retaken from a worktree another worker has since changed), and the
in-flight slot keeps its recorded implementer. The checkpoint commit's author and committer dates are pinned to the head
commit's, so the same worktree always gives the same checkpoint sha; and a `checkpoint.json` written before a crash but
never recorded is adopted as it is on disk rather than retaken.

**Events for F.R.I.D.A.Y.** `implementer_selected`, `implementer_rerouted`, `implementer_unavailable` and
`implementer_checkpoint_failed` appear in the execution API as `state_changed` RUNNING -> RUNNING with a readable reason,
for example `rerouted from t3-claudeAgent/claude-sonnet-5-5 (t3_usage_limit) to t3-codex/gpt-5-codex, continuing from
checkpoint <sha>`.

### Credit exhaustion

T3 has no failure class for an account out of credit (0.1.15: `usage_limit`, `provider_error`, `transport_error`,
`permission_error`, `validation_error`, `unknown`): drivers pass the provider's error through. So a failure of class
`usage_limit`, `provider_error` or `unknown` whose `code` or `message` says "insufficient balance", `insufficient_quota`,
"credit balance is too low", "out of credits", "spending limit"/"spend cap", "budget exceeded", "payment required" or
"billing limit" (words separated by a space or an underscore, so codes such as `billing_hard_limit_reached`,
`out_of_credits` or `payment_required` match too) is read as **credit exhaustion** (`contracts.limits.is_credit_exhaustion`; the text is matched, never
stored). It is distinct from a rate or usage limit:

- the attempt ends `CAPACITY_EXHAUSTED` with `failure_reason = t3_credits_exhausted` and a `credits_exhausted` limit signal
  with no reset time (a `resetAt` on such a failure is ignored);
- the tracker marks the instance `credits_exhausted` under `t3/<instance>/<model>`. Routing skips it (implementer and
  reviewer) **whatever the time**, until the owner confirms a top-up;
- nothing is probed: a probe that costs a real call could spend money, and T3 offers no free balance endpoint. The
  `PROVIDER_WAIT` reconciler never probes or releases an exhausted-credit key unless its prober has a free balance endpoint
  or explicitly opts in (`probes_exhausted_credits = True`, for a probe that costs nothing); the default is never.
  `RetryAtElapsedProber` (the loop's prober, whose "probe" is the next real attempt) and `RawOutcomeProber` (an adapter
  call) do not opt in;
- a `provider_credits_exhausted` event says what to do, e.g. `credits exhausted on t3-codex/gpt-5-codex: top up t3-codex,
  then run `orchidctl topped-up t3-codex``, shown by the execution API as a `state_changed` with that reason. A task parked
  on it shows `provider_wait:t3-codex:credits_exhausted`.

**The owner action:** `orchidctl topped-up <provider> [--account A]` marks every `credits_exhausted` record of that
provider available (`source = owner_topped_up`). A T3 instance's two forms of record, `t3-<instance>` (what a parked task
waits on) and `t3/<instance>/<model>` (what routing reads), are always cleared together, whichever form is named
(`t3-<instance>` with or without `--account`, or `t3 --account <instance>/<model>`). Waiting tasks resume at the next
reconcile pass and routing may pick the instance again. A record in any other state is left alone.

### Orchid in a VM, T3 on the host

When Orchid runs inside a Linux VM (for example Colima) and T3 runs on the macOS host, point `url` at the host as the VM
sees it (Colima/Lima: `host.lima.internal`, usually `192.168.5.2`) and make T3 listen on an address the VM can reach;
loopback is not assumed. A plain `ws://` URL to a non-loopback host is refused unless the config says
`allow_plaintext_network = true`, because the bearer token then crosses that link unencrypted: use it only for the
VM-to-host link, or use `wss://` (for example behind a TLS-terminating proxy on the host). All the per-attempt guards
below still run against the host server.

T3 opens each attempt's worktree by **path** (`workspaceStrategy: existing_worktree`) on the host, and the approval gate
checks requested paths against the same path. So the Orchid root (`ORCHID_HOME`, where mirrors and worktrees live) must
be on a directory the VM shares with the host **at the same absolute path** (Colima mounts the macOS home directory at
the same path by default). Orchid does not translate paths between the VM and the host.

## Scoped session (required)

Never give Orchid the owner's T3 session. The owner issues a dedicated credential with `t3 auth pairing create` (pairing
link) or `t3 auth session issue`, limited to `--scope orchestration:operate --scope orchestration:read`, which was enough for `server.getConfig`, launch, subscribe,
dispatch, approvals and interrupt (verified). Check the scope names with `t3 auth session issue --help`. Revoke it from T3 when you stop
using the engine. For example:

```sh
t3 auth session issue --scope orchestration:operate --scope orchestration:read
```

Store the printed token straight into the token file (`umask 077` first) or the service environment, never in the config
file or shell history you keep. A leaked scoped token can launch threads and answer approvals; a leaked owner session can do everything
the owner can.

## What one attempt does

0. **Policy before dispatch** (under `orchidctl serve`): the provider call (engine `t3`, provider `t3-<instance>`, the
   attempt's runtime, the instance's `billing_mode`) must be inside the project's standing policy, as on the native path.
   Otherwise nothing is sent to T3 (not even a connection), a `policy_authorization` artifact records the refusal, and the
   attempt is `MISCONFIGURED` (`t3_policy_blocked`), which blocks the task for a human instead of retrying it.
   Billing defaults to subscription. See [metered workers](#metered-workers) for explicit API approval.
1. `server.getConfig`: refuse (`MISCONFIGURED`, `t3_auto_routing_enabled`) if `loadBalancingEnabled`,
   `snoozeLimitedThreads`, `autoResumeLimitedThreads` or `continueThreadsAfterServerUpdate` is on anywhere in the visible
   config (a project override included). **`continueThreadsAfterServerUpdate` defaults to on in 0.1.15**: on a T3 restart it
   ends the running run and dispatches a continuation run by itself, so a thread Orchid saw stopped starts again. Turn it
   off in T3's settings before serving. Also refused (`t3_idle_compaction_enabled`): **idle compaction "before the cache
   expires"** on any declared `claudeAgent` instance. 0.1.15 `IdleCompactionService` dispatches `/compact` into a thread
   whose last `claudeAgent` run completed, a few minutes before its prompt cache expires (`message.dispatch`,
   `createdBy: agent`, `creationSource: server`): a run Orchid did not start, after Orchid recorded the thread finished. The
   engine mirrors `resolveIdleCompaction(settings, instanceId)`: the instance's `providerInstances[id].config.idleCompaction`
   unless absent, `default` or not a mode, else `settings.idleCompaction`, else the legacy `settings.compactIdleThreads`
   (`true` or `"beforeCacheExpires"` is on); only an instance whose `driver` is `claudeAgent` (or the id `claudeAgent` with no
   entry) compacts. The defaults are off (`compactIdleThreads: false`, no `idleCompaction` → `onReturn`). Because T3 falls back
   to the global mode whenever an instance's config fails to decode, a per-instance `off` does not lift a global
   `beforeCacheExpires` here. **The owner must have off:** `continueThreadsAfterServerUpdate` (global and every project
   override), `snoozeLimitedThreads`, `autoResumeLimitedThreads`, `loadBalancingEnabled` (client side, unseen), and
   `idleCompaction`/`compactIdleThreads` = not `beforeCacheExpires` (Providers > Advanced, and each Claude instance's
   "Compact idle threads"). Orchid never settles or archives its threads to stop such timers: `thread.settle` (which would
   stop idle compaction, pull request wakes and limit recovery) runs the project's settle script on the worktree, closes its
   terminals and makes the worktree eligible for settled-worktree cleanup, and the worktree is what Orchid's gates read next.
   **Live:** `settings` shows
   `snoozeLimitedThreads` and `autoResumeLimitedThreads` (and `serverVersion` under `environment`), so those two are guarded; but
   `loadBalancingEnabled` is a *client* setting and is absent from the server config, so the guard cannot see it and the owner
   must keep it off. If the config cannot be
   read the attempt is refused unless `require_server_config = false`. A reported `serverVersion` that is not in
   `accepted_server_versions` (default: the built-in pin) is refused (`t3_version_not_pinned`); the execution result records
   `failure_reason` and `failure_detail.server_version`, and the BLOCKED reason (`orchidctl events`) reads
   `provider_provider_failed:needs_human:t3_version_not_pinned server_version=<reported>`. Only an exact version
   (`MAJOR.MINOR.PATCH[-pre][+build]`, bounded) that shares nothing with the bearer token is recorded; anything else is
   recorded as `unrecognized`. The check runs on every connection, a reconnect included: a server replaced by another
   version while the connection was down gets no approval answer, no interrupt and nothing else, and the attempt is reported
   as possibly still running (`t3_thread_may_be_running`, with the version) for a human. So is a missing or non-string one (`t3_version_unknown`) unless
   `require_server_config = false` (which `orchidctl serve` refuses).
2. `orchestration.launchThread` with an explicit `instanceId` and model, `runtimeMode: "approval-required"`,
   `workspaceStrategy: existing_worktree` on the attempt worktree and the attempt id (`execution_id`) as `commandId`: launching again
   with the same `commandId` returns the same thread (`resumed: true`), so no `reuseExistingThread` is sent (at 0.1.13 that flag
   means "reuse the thread named by `threadId`" and fails without one). No environment selection is ever sent, so the thread is never launched with the Auto
   environment. The returned `thread.runtimeMode` must be `approval-required` and the instance must match, or the attempt
   is aborted before any prompt is sent (`t3_runtime_mode_mismatch`, `t3_instance_mismatch`). The thread's reported
   `worktreePath` must be the attempt worktree and its `projectId` the configured T3 project, so a thread resolved by
   `commandId` from another checkout or project never gets this attempt's prompt and its report is never accepted
   (`t3_worktree_mismatch`, `t3_project_mismatch`).
3. `message.dispatch` (`start_immediately`, `createdBy: "user"`, `creationSource: "mcp"`, both required) with the prompt and `outputSchema` = Orchid's `worker_output/v1` schema. At 0.1.13
   `launchThread`'s `initialMessage` has no `outputSchema`, so the engine launches empty and dispatches the message.
4. `orchestration.subscribeThread` **without** `afterSequence`: every subscription (the first, each reconnect, a restart,
   a stop confirmation) starts from a full snapshot of the thread, never from a replay of what was missed, which is only
   part of the thread. The attempt record (`<state_dir>/<execution_id>.json`) is written after each processed item. A
   restart does not relaunch (same `commandId`), does not re-send the prompt, and keeps per-turn usage. A dropped
   subscription is followed again the same way within the attempt (up to five reconnects, before its deadline). The state file is bound to its attempt (execution id, worktree path, T3 project,
   instance, model, role): a state file of the same execution id with any other binding, or with none, is never resumed
   and its final report is never reused (`t3_attempt_binding_mismatch`, no T3 call, nothing written to the checkout).
5. Each pending runtime request (`runtime-request.updated`, `status: pending`; it carries only its `kind`) goes through the project's standing policy (`policy.gate.authorize`, never a per-call grant):
   - What the request asks about is on turn items, not on the request: `command_execution.input` / `file_change.fileName` of the
     tool item with the request's `nativeRequestRef.nativeId` (just before the request) or the `approval_request` item's `prompt`
     (just after, so the engine waits up to 3 s for it). The response `commandId` is a digest of the request id (ids are ~300
     characters with `%` and `:`).
   - `command`: accepted only if the plain argv is covered by `allowed_commands` / `test_commands`; shell syntax
     (`; & | \` $ < >` or newlines) never matches. Options and paths after the matched prefix are checked against this
     attempt's worktree (`command_option_not_allowed`, `command_path_outside_worktree`; see
     [POLICY.md](POLICY.md#argument-checks)).
   - `file-read` / `file-change`: accepted only for a known path inside the worktree, outside `.git`/`.orchid` and the
     ticket's `prohibited_files`, with the engine and provider allowed by the policy.
   - anything else, no policy, an unreadable request, an authorizer error, or no answer within
     `approval_timeout_seconds`: **decline**. Every decision is appended to `<execution_id>.approvals.jsonl` without
     command text.
   - A decline carries `feedback` ("Declined by Orchid policy: <reason>.") only when the request takes it: 0.1.15
     `dispatchRuntimeRequestRespond` refuses the whole answer when feedback comes with anything but a decline of a request
     whose `responseCapability` is `live` with `supportsFeedback: true` and whose kind is not `user_input`. Claude approvals
     (other than questions and MCP elicitations) advertise it; Codex, ACP and Cursor requests do not, and get a plain decline.
     The recorded decision holds exactly what is sent; a decision recorded with feedback by an earlier Orchid for a request
     that cannot take it is sent without it under a new `commandId` (see below).
   - Each approval is decided **once**: the decision is persisted in the state file before it is sent and audited once.
     A lost acknowledgement, a reconnect or a restart replays exactly that decision with the same `commandId`; the policy
     is never asked again for an approval that already has a decision. A send on a closed connection takes the reconnect
     path, so a healthy run is resumed, not interrupted.
   - T3 keeps a `rejected` receipt for a command it refused while dispatching it, and refuses every later dispatch with
     that `commandId` (`OrchestratorCommandPreviouslyRejectedError`) before reading its payload. So the `commandId` is kept
     only while the outcome of a send is unknown (a lost reply, a timeout, a crash: T3 may have applied it). An answer T3
     refused outright, or whose payload changed, goes out again with the same decision under the next commandId
     (`…-resp-<digest>-r<n>`, persisted before the send, only while the request is still pending: an accepted answer
     resolves it in the same commit); the policy is not asked again and nothing is audited again. The prompt
     (`message.dispatch`) moves to its next id (`…-message-r<n>`) only on `OrchestratorCommandPreviouslyRejectedError`,
     which proves no prompt was accepted under the old id, and only to a thread just seen with no run. Stops
     (`run.interrupt`, `queued-run.cancel`, `thread.stop`) use a fresh `commandId` per send. Every derived id stays within
     128 characters (a long execution id is cut and tagged with its digest).
6. The terminal run's `output.value` is validated with `validate_worker_output` and written to the request's output path for
   the gateway. A missing or invalid report is `INVALID_OUTPUT`.
7. A failure is an `error` turn item with `failure {class, message, code, retryable, resetAt?}` (a run has no failure field at
   0.1.13); `failure.class == "usage_limit"` becomes a `LimitSignal` (`usage_window`, `retry_at = resetAt` when it is in the
   future and within 14 days), is recorded in the tracker under **`t3/<instance>/<model>`**, and the attempt returns
   `RATE_LIMITED`, which parks the task in `PROVIDER_WAIT` through the existing supervisor path (or, with ranked
   implementers that may switch, reroutes: "Implementer routing"). A failure whose code or message says the account is out
   of credit is `CAPACITY_EXHAUSTED` (`t3_credits_exhausted`) instead: "Credit exhaustion".
8. Per-turn token usage (preferring `turnTokenUsage`) is summed into `ProviderUsage` (`input_tokens` includes cached input,
   `output_tokens`, `cost_usd` when every turn reports one). `ProviderUsage` has no cache fields, so cache read and creation
   tokens per turn are kept in `<execution_id>.usage.json`.

**Timeouts, cancellation and lost connections.** Launch, the prompt and every approval answer are sent only after
checking, immediately before the call, that the attempt is neither cancelled nor past its deadline; after that only an
interrupt may be sent, so a slow server or a slow policy decision never starts work or answers an approval late. Whenever an
attempt ends without a final run while its thread exists (timeout, cancellation, a connection that could not be resumed,
any error), the engine interrupts the thread on a fresh connection and waits up to 10 s for its latest run to become
terminal. If that is not confirmed the attempt is `UNCERTAIN` (`t3_thread_may_be_running`), never a clean failure, and
the supervisor blocks the task for a human instead of starting a second worker beside a thread that may still run. The
gateway applies the same rule when its own timeout fires first: it waits for the engine's stop and reports `UNCERTAIN`
(`remote_stop_unconfirmed`) unless the run was confirmed stopped.

**Restart and retry.** A T3 worker has no local process journal and keeps running when Orchid stops, so the engine
records each thread on the task **before `launchThread`** (`remote_run` artifact: the attempt's binding and its
deterministic launch `commandId`) and records when it is finished or confirmed stopped (`remote_run_stopped`). If that
record cannot be written, nothing is launched and the attempt fails closed (`t3_remote_run_unrecorded`, the task is
blocked for a human). A record whose thread id never reached local state (a crash around `launchThread`) is resolved by
the same idempotent launch on T3 (same `commandId`: the existing thread, or at worst a new idle thread with no prompt),
then interrupted and confirmed like any other. Then:

- Restart recovery (`serve --loop` start-up, `orchidctl recover`) asks the engine about every unresolved remote run of a
  `RUNNING` task: interrupt, then confirm the run is terminal. Only then is the attempt treated like any other dead
  attempt (`RETRYABLE`, checkout cleaned up). If it cannot be confirmed, or no T3 engine is configured (plain
  `orchidctl recover`, `--loop-plan`), the task becomes `BLOCKED` (`recovery:remote_run_unconfirmed`) and its checkout is
  kept.
- An owner `retry` is applied only after every remote run of the task is confirmed stopped; otherwise it is refused
  (`retry_refused`, with the reason) and the task stays `BLOCKED`. Under `--loop-plan` there is no engine to confirm, so
  such a retry is always refused: stop the thread in T3, then retry under `--t3-config`.
- Recovery also checks tasks in `REVIEW` (and `SELF_TEST`/`INTEGRATION`): an unresolved remote run (a T3 reviewer) is
  confirmed stopped before the state resumes, or the task becomes `BLOCKED`. The supervisor's own restart path (an
  invocation with no result) does the same instead of counting a failed attempt.
- **Checkouts:** recovery never retires a worktree, in any task state (`CANCELLED`, `RETRYABLE`, `DONE` ...), while a
  remote run of that execution is not confirmed stopped; it is kept (`retained`) instead. Cancelling a task also tries to
  interrupt and confirm its remote runs.
- A `revise` of a `DONE`/`BLOCKED`/`ESCALATED` task stays pending (its feedback is not consumed) until every remote run of
  the task is confirmed stopped.
- As a backstop, no new provider invocation of the task starts while another of its remote runs is unresolved and
  cannot be confirmed stopped (the attempt needs a human, `remote_run_unconfirmed`).

The token lives in a `Secret` (never printed), goes only in the `Authorization` header of the WebSocket upgrade, is never in
the URL, a frame, state, an error code or a log line, and the `websockets` library's own DEBUG logging (which prints
handshake headers) is routed to a logger that emits nothing. The connection never uses an ambient proxy
(`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` are ignored), so the upgrade and its `Authorization` header go only to the
configured T3 URL. Provider families are compared trimmed and case-folded (`Anthropic` = `anthropic`) everywhere
independence is decided.

## Security cautions

- **Default runtime mode in T3 is `full-access`.** The CLI cannot restrict it and `t3.json` cannot set it. The engine always
  sends `approval-required` over the WebSocket and verifies it after launch. Use the engine, not `t3 thread start`, for
  workers.
- **Approvals are the harness's native prompt, not Orchid's PreToolUse gate.** Auto/Supervised support differs by provider
  (no Auto on OpenCode; Antigravity may still prompt in Full access). Only instances declaring `approval-required` are
  eligible. T3 has no built-in deny-after-timeout; the engine implements it.
- **Host isolation is weaker than Orchid's own sandbox.** A worker runs with T3's permissions on the host, not inside
  Orchid's per-run Bubblewrap/AppArmor/systemd scope. This is acceptable for single-user, low-risk work on the owner's
  own repositories; for shared or credentialed work use the native adapters.
- **Pull-request mode:** `GH_TOKEN` (or whatever credential `orchidctl` uses to publish pull requests) belongs only in
  the `orchidctl` service environment. Never export it into the T3 server's environment: every T3 worker would inherit it.
- **`~/.t3/userdata` holds credentials** (`secrets/`, `apiKey` in `settings.json`): mode 700, never mounted into a sandbox,
  never in a backup that leaves the host.
- **Auto-routing, auto-resume and auto-continuation stay off** (`loadBalancingEnabled`, `snoozeLimitedThreads`,
  `autoResumeLimitedThreads`, `continueThreadsAfterServerUpdate`, the last on by default in 0.1.15);
  routing and the independence rule belong to Orchid. The engine refuses to run otherwise when the flags are visible.
- **Unversioned API.** Pin the version, avoid auto-update on the host, and move the pin only together with a new recorded
  fixture and a re-run of the live checklist.
- **Limits are already near today:** treat a window at 100% as unavailable until its reset; several personal accounts used
  to stretch one plan's limits can breach provider terms.
- Logs and traces under `~/.t3/userdata` will contain worker prompts and outputs.

## Upgrading the T3 pin

**Owner approval of a newer T3 build (no code change).** T3 Code Nightly updates itself, so the server can report a version
the engine was not recorded against. List each version you have checked in `[t3] accepted_server_versions`, exact strings
(a leading `v` is ignored; no wildcards or ranges, an empty list is refused). Leaving the setting out accepts only the built-in
pin. Before adding a version, check that the RPC methods and payloads in `providers/t3_protocol.py` are unchanged in it.

`0.1.15-nightly.20261205.5786` was checked on 2026-12-06 by reading the app bundle's server code, without a live run:
the four methods, `orchestrationProtocol=2`, the launch, `message.dispatch` and `runtime-request.respond` inputs, the
`subscribeThread` stream items (snapshot / event / synchronized), the run, request and turn-item fields the engine reads,
`environment.serverVersion` and the two guarded settings are as at 0.1.13. One difference: `run.interrupt` requires `runId`
there, so the engine now always names the run it interrupts (and sends no interrupt for a thread with no run).

**Judging a thread: one strict reading.** Whether a run finished (following an attempt) and whether a thread stopped (after
an interrupt, at recovery, before an owner retry) are both judged by `t3_protocol.ThreadStreamReader`, from a subscription
opened without `afterSequence`: nothing is answered or concluded before its full snapshot, and from then on the view is
that snapshot plus every later event in order, so it holds every run of the thread. The reader refuses (the thread is then
"may still be running", a human decides) anything that could hide or misstate a run: an item before the snapshot, another
thread's data, a run without an id, two entries for one run, a status outside the pinned set (`preparing`, `queued`,
`starting`, `running`, `waiting` and the five terminal ones) or none, an event out of sequence, output for a run never
seen, an unknown item kind, run ordinals that do not order the runs. An attempt is final only when every run is terminal
(its result is the latest run); a stop is confirmed only when every run is terminal after each live one was interrupted by
its `runId`. A thread with no run counts as idle only when the attempt's own record shows the prompt was never sent: once
`message.dispatch` has gone out (even if its acknowledgement was lost), or when that record is missing or unreadable, a run
may still appear, so an empty thread is "may still be running". A final record carries the basis it was taken from; one
written by an earlier Orchid (judged from partial replays) is never trusted as proof of a stop: the thread is read again,
and if T3 cannot be reached or fails its version check the run stays unconfirmed.

**Judging a thread: settled, read twice.** What 0.1.15 guarantees (`ws.orchestrationV2.subscribeThread`, bundled server):
without `afterSequence` it reads the thread's projection and `snapshotSequence` (the thread's highest event sequence) in one
SQL transaction, sends that snapshot, then the optional `synchronized` marker (`requestCompletionMarker`), then every event
after the snapshot sequence. The marker comes *before* those events, so it does not mean "caught up", and a snapshot may be
followed at once by events the client already holds but has not read (another run created right after it, for instance).
So nothing is concluded from a snapshot alone. The engine (1) never answers an approval or judges the thread while items
already received wait unread; (2) takes a thread as finished or stopped only when it is *quiescent*: every run terminal and
nothing T3 itself waits on that would start a new run once it ends (a background command, dynamic tool or subagent turn
item still pending/running/waiting, an active subagent, a provider thread's `pendingBackgroundTasks`, a delegated
completion awaiting delivery: `ProviderContinuationService`, which no setting turns off); (3) waits `SETTLE_SECONDS` with
no new event; (4) opens a second subscription, after every command it sent was acknowledged, and requires its snapshot to be
at exactly the same sequence, quiescent, with the same runs and statuses. At that later moment the thread had no event Orchid
had not applied. A newer snapshot means events are still coming (the engine keeps reading); anything else is unconfirmed.
What remains outside this guarantee is a run T3 starts later by itself; the settings above that do so are refused, and the
background work that does so is never taken as settled.

**Background work left after the runs settle.** Any active background work counts as pending (it can end in a wake run:
Codex, Cursor and Claude offer one when a background command finishes, awaited or not), but the engine mirrors 0.1.15
`backgroundWorkHoldsCompletion` to decide what to do with it. Work that holds completion (a task `awaited: true`, a
`subagent` or `background_task` task, an unknown kind, an active subagent, a delegated completion awaiting delivery) is
waited for: T3 itself will wake the worker. Work that does not (a plain `command` or `monitor` task or item, a pull request
watch without pending checks), once the latest run completed **with its report submitted**, is stopped with `thread.stop`
(0.1.15 `dispatchThreadStop` interrupts the background work of the settled latest run, whose status stays `completed`, and
stops app-owned delegated tasks), and the thread is then judged as above. A run without a report never triggers that stop:
the worker may be waiting for the work to wake it. A stop (timeout, cancellation, failure, recovery, retry) that finds every
run terminal but pending work left sends `thread.stop` (a run interrupt has no run to name), again after 1 s if refused or
3 s if accepted but the work is still seen, and still concludes only from the settled double read. `provider-thread.updated`
replaces the record (T3 `upsertById`), so an emptied `pendingBackgroundTasks` does not linger; `thread.pullRequests` watches
are read from snapshots and `thread.pull-request-link-updated`. Final records carry the basis
`strict_snapshot_settled_all_runs_terminal/2`; earlier ones are read again. A queued run is cancelled (`queued-run.cancel`;
0.1.15 refuses `run.interrupt` for it), and a refused interrupt (the run settled meanwhile) is not a failure: the thread's
own later state decides.

**Stop records.** A `remote_run_stopped` record carries `basis` (`engine_strict_settled_stop/2`) under its own artifact id
(`remote-run-stopped-v2-<execution_id>`); a T3 stop record without it, written by an earlier Orchid, does not resolve the run:
recovery and retries confirm it again. `confirm_stopped` uses the attempt record only when its binding matches the remote-run
record (execution id, worktree, project, instance, model, role); a record with no binding or another one is treated as
absent. The attempt record (binding, prompt `unsent`) is written before the launch intent, so a launch lost in transit leaves
evidence that no prompt was sent; a recovery lookup answered `resumed: false` created the thread itself, so that thread
never had a prompt and is idle.

**0.1.15 compatibility notes** (read from the bundled server of `0.1.15-nightly.20261205.5786`):

- `runtime-request.respond`: `feedback` only with `decline` on a `live` request with `supportsFeedback: true`, not
  `user_input` (otherwise the whole answer fails).
- Command receipts (`dispatchCommandWithReceipt`): a command refused inside `dispatchOnce` gets a durable `rejected`
  receipt; any later dispatch with its `commandId` fails with `OrchestratorCommandPreviouslyRejectedError` whatever its
  payload. An accepted receipt replays the accepted result.
- `run.interrupt` needs `runId` and refuses a `queued` run ("not interruptible"): `queued-run.cancel` for those.
  `thread.stop` (`commandId`, `threadId`) interrupts the running run, or the background work of the settled latest run, and
  stops app-owned delegated tasks; it never fails for "nothing to stop".
- `continueThreadsAfterServerUpdate` (default **true**, per-project override) dispatches a restart continuation run by
  itself: refused unless off.
- Idle compaction `beforeCacheExpires` (`IdleCompactionService`) dispatches `/compact` by itself: refused unless off.
- Other server-side run starters and why they cannot reach an Orchid thread: `UsageLimitRecoveryWorker` (only with
  `autoResumeLimitedThreads`, refused); `RestartContinuation` (only with `continueThreadsAfterServerUpdate`, refused);
  `ProviderContinuationService` wakes and delegated-completion deliveries (only after background work or delegated tasks:
  pending work above, stopped or waited for); `DelegatedTaskQuestionReactor` (a delegated child's question, needs an
  app-owned subagent: pending work); the pull request watch wake (needs a watched PR on the thread: pending work);
  `requeueUnreadSteers` / steer follow-ups (only for steers, which Orchid never sends); queued-run start (only for messages
  queued behind a run, which Orchid never queues); `linkRequestRecord` wakes (only after a link request the worker made);
  async `runtime-request.respond` answers for `responseCapability: message` (Orchid's own answer); thread import
  continuation (imported threads only). Scheduled tasks bound to a thread (`schedule_task`) are not visible in the thread
  projection: a worker that schedules one could start a later run Orchid cannot see; the prompt does not offer it, but T3's
  MCP tools remain available to the worker.

**Moving the built-in pin.** `tests/fixtures/t3/protocol-0.1.13.json` and `providers.t3_protocol.T3_PINNED_VERSION` move together, and
`tests/providers/test_t3_contract.py` fails if they do not or if a request builder or reader changes shape. To upgrade:
record the messages from the new version against a throwaway project, replace the fixture, change the pin and this page,
run the suite, then run the live checklist.

## Live-verification checklist

Done on 2026-12-04 against the owner's T3 Code 0.1.13 with a scoped session, a scratch project and a scratch worktree, on `claudeAgent`
(`claude-haiku-5-5`). The recorded, redacted frames are `tests/fixtures/t3/protocol-0.1.13.json`.

- [x] Auth: the WebSocket upgrade accepts `Authorization: Bearer <scoped token>`; no `wsTicket` is needed. The upgrade also needs
      `?orchestrationProtocol=2`.
- [x] Framing: Effect RPC JSON (`Request` / `Chunk` / `Exit` / `Ack`; `Interrupt` ends a stream) matches `t3_client.py`; the
      server also sends `Pong` frames. A failed call is `Failure` with a list of `Fail{error}` / `Die{defect}`. Real fixture recorded.
- [x] `launchThread` accepts the payload and returns `thread.runtimeMode == "approval-required"` although the server default is
      `full-access`. **Fixed:** `reuseExistingThread` without `threadId` fails; the same `commandId` is idempotent (`resumed: true`).
- [x] `message.dispatch` with `outputSchema` and `start_immediately` starts a run and produces `run.output-submitted` (then
      `run.updated` with `output`). **Fixed:** `createdBy` and `creationSource` are required.
- [x] Approvals: `runtime-request.updated` with `status: pending`; accept and decline (+ feedback, on a `claudeAgent` request
      with `supportsFeedback: true`; see step 5 for 0.1.15's rule) take effect (the file was created /
      not created). **Fixed:** the command and path are on turn items (see step 5 above), not on the request. `ls` raised no request.
- [x] Events: `subscribeThread` with `afterSequence` replays that thread's later events; a cursor beyond the head returns a snapshot.
      Restart-in-the-middle is covered by the fake-server tests; the live replay was checked by reconnecting with an older cursor.
- [ ] A deliberately exhausted instance yields `usage_limit` with `resetAt`: **not verified** (no account was exhausted). The reader now
      follows the schema (`error` turn item, `failure`), not the guessed `providerFailure` on a run.
- [x] `server.getConfig` exposes `snoozeLimitedThreads` and `autoResumeLimitedThreads` and `environment.serverVersion`, but **not**
      `loadBalancingEnabled` (client-side). On the owner's machine the first two are on, so the engine correctly refuses
      (`t3_auto_routing_enabled`); the live end-to-end run bypassed the guard in its harness only, no setting was changed.
- [x] `turnTokenUsage` / `tokenUsage` arrive on `provider-turn.updated` with cache fields (`cachedInputTokens` is part of
      `inputTokens`; `cacheCreationTokens` separate).
- [x] The scoped session (`orchestration:read` + `orchestration:operate`) was enough for everything the engine does; no extra scope
      was needed. `server.getUsageSummary` and `server.getProviderRuntimeModeLimits` pass the scope check too (payload needed).
- [ ] Reboot and T3 restart behaviour with a task in `PROVIDER_WAIT`: not tested.
- [ ] Linux headless (`t3 serve` / systemd user service) and the wrapper launch (`binaryPath`): not tested (macOS only).
- [ ] `orchidctl serve --loop --t3-config` against a real server (and Orchid in a Colima VM reaching the host): covered by
      fake-server tests only (`tests/orchidctl/test_t3_engine.py`), not run live yet.

End to end (supervisor path, demo ticket `Punctuate greeting`, real `claudeAgent` worker, mock reviewer): `DONE` in ~17 s; the
worker's file edits and the test run were accepted by the standing policy, a `cd && git ...` commit was declined as
`command_unreadable`, and the next prompt wording (plain argv, `--trailer`, no `cd`, no attribution trailers) made the worker comply.
T3 writes its own checkpoint commits under `refs/t3/orchestration-v2/checkpoints/` into the repository.

### Metered workers

For an API-billed implementation or review instance, explicitly set all three fields on that instance.
The amount below is illustrative. Choose an estimate per attempt for the models allowed on that route.

```toml
billing_mode = "api"
allow_estimated_spend = true
estimated_usd = 0.50
```

The project policy must allow T3 and the exact provider and omit `paid_api_spend` from `human_grant_required`. Preserve the remaining grant requirements.
For explicitly approved T3 workers, zero or omitted project caps mean unlimited. Use positive
`budget.max_usd_per_task` and `budget.max_usd_per_day` independently to limit admission.
An explicit zero on a submission still prevents paid work. A plan child needs a shared plan budget. Planning itself remains unmetered only.

**Actual spending can exceed the estimate and the budget.** Admission reserves the estimate before
each attempt, including retries and fallback. A reported cost replaces the reservation even if higher.
In `budget_status.metered_attempts`, a null `reported_usd` means the cost remains unknown and the
reservation stays held across restarts and day changes. See [budget accounting](BUDGET.md).

### Worker settings

With the T3 loop enabled, authenticated GET /v1/worker-settings returns the current settings, host
defaults and ready T3 models. Only models both reported by server.getConfig and listed on an enabled
instance in the host configuration appear. To make another model selectable, include its exact slug in
that instance's models array. Alternatively, set `discover_models = true` on an instance to accept
all its advertised models. The host still needs a default model. The `unavailable` list explains
missing configuration, disabled instances and readiness. Each choice exposes supported boolean
and select controls. Role settings may include an `options` object keyed by control ID. Fixed host
options take precedence and cannot be edited. Orchid checks selections at save and launch. Keep provider families and billing modes accurate. A mixed-provider
gateway should only list models belonging to the family declared for that instance.

POST the previous settings as `previous` and the entire proposed selection as `settings` to the same
endpoint. The service rechecks availability, preflight, independent review families and stale edits.
It atomically stores the result in worker-settings.json under the state root for future dispatches.
A running supervisor keeps its original gateway. Ranked implementation policies remain host-managed.
If a host configuration change removes a selected model, restore defaults before changing the host.

The boolean `review_enabled` is true by default, including for settings saved before the field existed.
Set it to false to stop new automatic reviews across this server. The reviewer order and independence
rules are retained. Ranked hosts accept this switch while keeping model routing under host control.
An in-flight review can finish. A newly verified candidate waits unpublished in `REVIEW` with reason
`automatic_review_disabled`. It has no reviewer vote and uses no worker slot. Cancellation still works.
Saving true wakes the loop and resumes eligible candidates at the verified commit. Task wall-clock
budgets continue to apply while paused.

The timeout is in seconds (60–7200). Automatic settlement defaults to on. After the second terminal
snapshot, Orchid sends thread.settle with expectedLatestRunId. A later run invalidates the request.
Settlement preserves history and has no effect on the verdict or the retry budget.
