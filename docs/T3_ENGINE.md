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
3. Create a **scoped session** for Orchid (next section). Put its bearer token in the environment, not in a file:
   `export ORCHID_T3_TOKEN=...` in the service environment that starts Orchid.
4. Declare the instances Orchid may use (TOML shown; JSON works too):

   ```toml
   [t3]
   url = "ws://127.0.0.1:3773/ws"     # the orchestrationProtocol=2 query parameter is added for you
   token_env = "ORCHID_T3_TOKEN"      # the token is never read from, or accepted in, this file
   project_id = "<T3 project id>"
   state_dir = "~/.orchid/t3"         # durable replay cursors, audit and usage ledgers (mode 0700)
   approval_timeout_seconds = 120

   [[t3.instances]]
   instance_id = "claudeAgent"        # the T3 provider instance id
   provider_family = "anthropic"      # Orchid independence group: reviewer must differ
   models = ["claude-sonnet-5-5"]
   approval_support = ["approval-required"]

   [[t3.instances]]
   instance_id = "codex"
   provider_family = "openai"
   models = ["gpt-5-codex"]
   ```

   An instance without `approval-required` in `approval_support` is never eligible. Routing reads these descriptors:
   `providers.t3_config.eligible_instances` filters (enabled, restricted mode, model), and `reviewer_candidates` /
   `check_independence` keep the implementer and the reviewer on different provider families (two instances of the same
   family do not count as independent).
5. Build the adapter with `T3ThreadAdapter(selected_target=..., config=load_t3_config(path), instance_id=..., authorizer=
   policy_authorizer_factory(store, project_id, engine_alias=..., provider_alias=...), availability=tracker)` and register it
   in the provider registry like any other adapter. Routing and the engine catalog use the adapter alias `t3_thread_v1`.

## Scoped session (required)

Never give Orchid the owner's T3 session. The owner issues a dedicated credential with `t3 auth pairing create` (pairing
link) or `t3 auth session issue`, limited to `--scope orchestration:operate --scope orchestration:read`, which was enough for `server.getConfig`, launch, subscribe,
dispatch, approvals and interrupt (verified). Check the scope names with `t3 auth session issue --help`. Revoke it from T3 when you stop
using the engine. A leaked scoped token can launch threads and answer approvals; a leaked owner session can do everything
the owner can.

## What one attempt does

1. `server.getConfig`: refuse (`MISCONFIGURED`, `t3_auto_routing_enabled`) if `loadBalancingEnabled`,
   `snoozeLimitedThreads` or `autoResumeLimitedThreads` is on anywhere in the visible config. **Live:** `settings` shows
   `snoozeLimitedThreads` and `autoResumeLimitedThreads` (and `serverVersion` under `environment`), so those two are guarded; but
   `loadBalancingEnabled` is a *client* setting and is absent from the server config, so the guard cannot see it and the owner
   must keep it off. If the config cannot be
   read the attempt is refused unless `require_server_config = false`. A reported `serverVersion` other than the pin is
   refused (`t3_version_not_pinned`).
2. `orchestration.launchThread` with an explicit `instanceId` and model, `runtimeMode: "approval-required"`,
   `workspaceStrategy: existing_worktree` on the attempt worktree and the attempt id (`execution_id`) as `commandId`: launching again
   with the same `commandId` returns the same thread (`resumed: true`), so no `reuseExistingThread` is sent (at 0.1.13 that flag
   means "reuse the thread named by `threadId`" and fails without one). No environment selection is ever sent, so the thread is never launched with the Auto
   environment. The returned `thread.runtimeMode` must be `approval-required` and the instance must match, or the attempt
   is aborted before any prompt is sent (`t3_runtime_mode_mismatch`, `t3_instance_mismatch`).
3. `message.dispatch` (`start_immediately`, `createdBy: "user"`, `creationSource: "mcp"`, both required) with the prompt and `outputSchema` = Orchid's `worker_output/v1` schema. At 0.1.13
   `launchThread`'s `initialMessage` has no `outputSchema`, so the engine launches empty and dispatches the message.
4. `orchestration.subscribeThread` with `afterSequence` from the persisted cursor (`<state_dir>/<execution_id>.json`),
   written after each processed event. A restart resumes from the cursor, does not relaunch (same `commandId`), does not
   re-send the prompt, and keeps per-turn usage.
5. Each pending runtime request (`runtime-request.updated`, `status: pending`; it carries only its `kind`) goes through the project's standing policy (`policy.gate.authorize`, never a per-call grant):
   - What the request asks about is on turn items, not on the request: `command_execution.input` / `file_change.fileName` of the
     tool item with the request's `nativeRequestRef.nativeId` (just before the request) or the `approval_request` item's `prompt`
     (just after, so the engine waits up to 3 s for it). The response `commandId` is a digest of the request id (ids are ~300
     characters with `%` and `:`).
   - `command`: accepted only if the plain argv is covered by `allowed_commands` / `test_commands`; shell syntax
     (`; & | \` $ < >` or newlines) never matches.
   - `file-read` / `file-change`: accepted only for a known path inside the worktree, outside `.git`/`.orchid` and the
     ticket's `prohibited_files`, with the engine and provider allowed by the policy.
   - anything else, no policy, an unreadable request, an authorizer error, or no answer within
     `approval_timeout_seconds`: **decline**. Every decision is appended to `<execution_id>.approvals.jsonl` without
     command text.
6. The terminal run's `output.value` is validated with `validate_worker_output` and written to the request's output path for
   the gateway. A missing or invalid report is `INVALID_OUTPUT`.
7. A failure is an `error` turn item with `failure {class, message, code, retryable, resetAt?}` (a run has no failure field at
   0.1.13); `failure.class == "usage_limit"` becomes a `LimitSignal` (`usage_window`, `retry_at = resetAt` when it is in the
   future and within 14 days), is recorded in the tracker under **`t3/<instance>/<model>`**, and the attempt returns
   `RATE_LIMITED`, which parks the task in `PROVIDER_WAIT` through the existing supervisor path.
8. Per-turn token usage (preferring `turnTokenUsage`) is summed into `ProviderUsage` (`input_tokens` includes cached input,
   `output_tokens`, `cost_usd` when every turn reports one). `ProviderUsage` has no cache fields, so cache read and creation
   tokens per turn are kept in `<execution_id>.usage.json`.

The token lives in a `Secret` (never printed), goes only in the `Authorization` header of the WebSocket upgrade, is never in
the URL, a frame, state, an error code or a log line, and the `websockets` library's own DEBUG logging (which prints
handshake headers) is routed to a logger that emits nothing.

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
- **`~/.t3/userdata` holds credentials** (`secrets/`, `apiKey` in `settings.json`): mode 700, never mounted into a sandbox,
  never in a backup that leaves the host.
- **Auto-routing and auto-resume stay off** (`loadBalancingEnabled`, `snoozeLimitedThreads`, `autoResumeLimitedThreads`);
  routing and the independence rule belong to Orchid. The engine refuses to run otherwise when the flags are visible.
- **Unversioned API.** Pin the version, avoid auto-update on the host, and move the pin only together with a new recorded
  fixture and a re-run of the live checklist.
- **Limits are already near today:** treat a window at 100% as unavailable until its reset; several personal accounts used
  to stretch one plan's limits can breach provider terms.
- Logs and traces under `~/.t3/userdata` will contain worker prompts and outputs.

## Upgrading the T3 pin

`tests/fixtures/t3/protocol-0.1.13.json` and `providers.t3_protocol.T3_PINNED_VERSION` move together, and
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
- [x] Approvals: `runtime-request.updated` with `status: pending`; accept and decline (+ feedback) take effect (the file was created /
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

End to end (supervisor path, demo ticket `Punctuate greeting`, real `claudeAgent` worker, mock reviewer): `DONE` in ~17 s; the
worker's file edits and the test run were accepted by the standing policy, a `cd && git ...` commit was declined as
`command_unreadable`, and the next prompt wording (plain argv, `--trailer`, no `cd`, no attribution trailers) made the worker comply.
T3 writes its own checkpoint commits under `refs/t3/orchestration-v2/checkpoints/` into the repository.
