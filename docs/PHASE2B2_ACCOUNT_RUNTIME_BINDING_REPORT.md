# Phase 2B2 — B4.2 account-local runtime binding

## Outcome and starting state

An explicitly selected account-aware runtime is now connected to the existing
managed candidate proposal path. Generated-account native operations, an
existing-account native operation, and the complete offline proposal path have
accepted runtime receipts. The proposal proof uses a simulated generator/session/
usage stream, native sandbox edits, and real capture, admission, finalization and
contained checks. No model generation occurred.

The starting branch was `integration/mvp-foundation`, HEAD
`70e58b445dc1669b5e2a383c0e2766148443f2cb`, with a clean tree. The requested branch,
HEAD, status, recent log, CLI version, kernel, baseline suite and diff checks were
verified. The baseline was **839 passing tests**. CLI remained **0.153.4**, kernel
**7.0.0-30-generic**. The current committed B4.1 prerequisite report was read:
permission correction and the bounded local-status observation were already
complete. The historical B4 blocked mapping report and earlier inventory and
managed-proposal reports were retained unchanged.

## APIs and explicit runtime selection

`prepare_candidate_proposal(..., managed=True)` keeps its fresh-private-runtime
behavior by default. The new selection is:

```python
prepare_candidate_proposal(
    ...,
    managed=True,
    runtime_mode="persistent_account_v1",
    account_status_authority=bounded_status_authority,
)
```

`runtime_mode="fresh_private_v1"` preserves `prepare_codex_runtime` and its strict
private-root inventory. An unknown mode, or account mode without managed
transport, is rejected. The persistent account root is never passed to
`prepare_codex_runtime`; it need not be empty and is not an artifact tree.

The narrow implementation is `providers.codex_account_runtime`:

- `prepare_account_runtime` and `validate_live` bind/recheck metadata and status.
- `AccountRuntimeObserver` receives the existing managed poll observation.
- `inventory_helper` inventories only an attributed helper through a no-follow
  directory descriptor.
- `AccountRuntimeObserver.finalize` publishes the terminal runtime receipt or an
  explicit unavailable disposition.
- `verify_historical` verifies durable source, runtime and managed evidence without
  opening account-local temporary objects.

`ManagedProcessRunner` adds an optional `on_observation(job, observed, populated)`
callback. There is no second process monitor, runner, lifetime service, credential
broker, database table, or frozen-contract change. The strict alias rule was
factored from the existing runtime inventory into
`approved_codex_runtime_reference`, shared by both runtime modes. The authority
scanner and finalizer remain the existing implementations.

## What is bound before launch

The account binding contains the explicitly selected HOME/CODEX_HOME, stable
metadata for HOME, CODEX_HOME, `tmp`, and `tmp/arg0`, bootstrap-file disposition,
normalized status evidence, pinned executable path/hash, approved Bubblewrap
observation, reference policy, UMask, operation/snapshot/source identities and
source/scratch/authority topology. Proposal intent separately binds the complete
command and rendered candidate permission/tool configuration. Managed intent
binds the actual launch environment and policy before release.

Directory equality uses path, device, inode, owner, group and mode. Shared-parent
entry counts and mtime/ctime are not identity checks. Root replacement, unsafe
permissions, incorrect selected paths, and any new `.env` object block live
preflight. Account `.env` is never opened or removed. Account configuration is
observed only for presence; authentication/configuration contents are not hashed
as runtime evidence. Native account maintenance can legitimately change persistent
file contents without rewriting an immutable configuration snapshot.

The saved-account observation has an explicit **24-hour** freshness limit; future
observations are also rejected. Its closed normalized record, fixed status policy,
wrapper identity, native identity, selected roots, protected request/stdin binding,
empty stderr and successful managed receipt are checked together. The real B4.1
observation at **2026-09-09T07:37:22.735988+00:00** was still valid and was reused.
There was no real-account status refresh or renewed status investigation.

The real selection remains:

| Root | Device / inode | UID / GID | Mode |
| --- | --- | --- | --- |
| `/home/<USER>` | 2050 / 3407874 | 1000 / 1000 | 0750 |
| `/home/<USER>/.codex` | 2050 / 3421629 | 1000 / 1000 | 0755 |
| `/home/<USER>/.codex/tmp` | 2050 / 4066426 | 1000 / 1000 | 0755 |
| `/home/<USER>/.codex/tmp/arg0` | 2050 / 4101601 | 1000 / 1000 | 0700 |

No additional real-account permission correction was performed. Fresh generated
fixture/evidence directories receive private modes as ordinary fixture creation;
this is not permission repair of the existing account.

## Post-bootstrap attribution and scoped inventory

The observer starts from the managed transport's verified target identity. It
checks the target's start ticks, then considers that process and its direct
children, with bounds of **16 processes**, **64 descriptors per native process**,
and **4 distinct attributed helpers**. The direct-child allowance supports the
fixed probe wrapper and the explicitly identified simulated generator; their
executable identities are never represented as the native Codex executable.

For a native process, it requires the exact pinned executable path, current UID,
start identity and expected managed cgroup. It reads only relevant descriptor
link metadata. A `.lock` descriptor must identify an exact child of the approved
`tmp/arg0`, with a valid `codex-arg0...` name. Its bounded `fdinfo` must contain an
exclusive advisory FLOCK owned by that PID with matching lock device/inode. The
process identity and descriptor/path linkage are checked around the observation.
The persisted observation includes the managed intent/identity digests and this
invocation's account-binding digest.

There is no account helper discovery scan, newest-directory heuristic, directory
difference heuristic, model-reported path, environment dump, command-line dump,
or credential read. The descriptor metadata is not descriptor-file content.

The exact helper inventory requires a 0700 owner directory, one empty 0600
single-link regular `.lock`, and precisely the four supported aliases:
`apply_patch`, `applypatch`, `codex-execve-wrapper`, `codex-linux-sandbox`.
Aliases must be owner links with exact target text equal to the trusted pinned
native path. The trusted executable hash is checked through that path. Names,
metadata and link targets are read through the held no-follow directory
descriptor; aliases are not followed recursively. Stable shared-parent identities
are rechecked around the bounded inventory. Unexpected/missing objects, unsafe
modes, wrong targets and substitutions fail.

Persistent account state, shared-parent identities, owned helper objects, worker
scratch and Orchid authority remain separate categories. The existing authority
scanner retains its symlink, sensitive-content and size
checks. Authoritative file reads retain no-follow, single-link regular-file and
race checks; account mode does not turn account contents into scan inputs.

## Completion, cleanup and publication ordering

The accepting order is:

```text
immutable authority + exclusive spawn claim
→ managed creation and release
→ native-held-lock observation + initial scoped inventory
→ verified target and whole-job completion
→ exact final helper inventory + durable runtime receipt
→ authority postflight and accepted proposal
→ capture, admission, finalization and contained checks
```

For this implementation, every attributed helper must still be present and match
its initial inventory after successful whole-job completion. Missing or changed
objects are `runtime_inventory_unavailable`, never an empty clean inventory. The
receipt is persisted with the existing canonical manifest/fsync and immutable
artifact mechanisms before proposal publication. There is no pre-created
successful completion or runtime receipt.

Known cancellation, timeout and uncertain completion retain their transport
outcomes and record an unavailable runtime disposition; none publishes a
successful account runtime receipt. Missing attribution, including a target that
finishes too quickly, also cannot accept. Recovery requires the recorded evidence
and does not inspect shared account state to adopt a replacement helper.

No lock coordination mechanism was needed. Orchid does not acquire native helper
locks, rename/recreate native helpers, or hold a global account lock. The explicit
cleanup-before-evidence negative test deletes only its own generated, already
attributed helper after verified completion. The concurrent sibling lock belongs
to the generated fixture and is never adopted by an invocation.

After a valid final receipt is durable, capture/admission/finalization check its
integrity, exact invocation links, original observations, recorded final
inventories, and managed completion. They do not demand the helper remain on disk.
Later native cleanup is therefore compatible with historical verification. Live
preflight remains strict for every new invocation.

The proposal/capture gates reject missing or altered runtime records, removed
managed markers, attempts to switch account bindings to fresh-runtime semantics,
local-runner fallback, borrowed receipts and missing completion. A fixture-only
qualification does not waive the per-invocation receipt. Existing exclusive claims,
no redispatch, source modes, native-review revision checks and late-response
rejection remain in place.

## Generated and real non-generation proofs

Retained evidence root:
`/home/<USER>/.orchid-b42-20260909`.

The final generated sequence is `generated-verified/result.json`. Both operations
reuse a nonempty generated account root containing harmless auth-shaped data and
configuration entries for notification, provider credential command, MCP, hooks
and a plugin. The configured command marker remained absent. No fake credential
was submitted to inference.

| Generated check | Result |
| --- | --- |
| Sequential helpers | `codex-arg0pZhv4e`, then `codex-arg0lw2c6j`; distinct owned identities |
| Source read/edit and original modes | Passed |
| Scratch write | Passed |
| Generated account/auth, sibling helper and authority reads | Denied; six protected-read checks per operation |
| Manager Unix-socket connect | Denied |
| Concurrent locked sibling | Preserved; neither adopted nor modified |
| Runtime inventories and managed completion | Clean and verified for both successful operations |
| Native cleanup after durable first receipt | First helper removed; historical verification passed |
| Cleanup before required final evidence | Unavailable disposition; no accepting receipt |

Final real-account proof: `existing-account-verified/result.json` and its
`real-native/authority` records. It used HOME/CODEX_HOME above, PATH `/usr/bin:/bin`,
LC_ALL `C.UTF-8`, verified UMask 0077 and the pinned native executable:

```text
/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex
SHA-256 56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da
```

| Real-account result | Value |
| --- | --- |
| Exact native helper | `/home/<USER>/.codex/tmp/arg0/codex-arg0Kuy5SB` |
| Runtime receipt SHA-256 | `40ffd746ef16b3b64a8cedcbc219269472a5c4437fe8d7925b205aee60e39cd5` |
| Managed completion SHA-256 | `d26cbd179be9a753e4a5aeb5f7abb3407fada93bf715d7a02bef159a8d546096` |
| Native owner | PID 2279795; start ticks 77123417; verified invocation cgroup |
| Helper / lock identity | Device 2050; inodes 4720479 / 4720667 |
| Retained probe streams | 23-byte fixed stdout label; zero-byte stderr |
| Scoped inventory | Complete; zero findings |
| Authority scan | 23 files / 281,976 bytes; zero findings |
| Real credential denial reads | None |
| Generation/API model calls | Zero |

Two bounded real-account sandbox operations were executed during implementation:
the initial connection proof under `existing-account`, and the final proof after
the descriptor-based inventory and terminal-disposition refinements. Both used the
same valid B4.1 status evidence, discarded native stdout/stderr at spawn, and
retained only a fixed safe completion label. No raw account-status/configuration
diagnostics were persisted and later redacted. The wrapper sets an invocation-local
zero core-size limit; no global crash setting changes.

The fixed native command was reviewed against the matching-version CLI sandbox
source. Explicit permission-profile sandbox invocations default to excluding
cloud-managed configuration bootstrap. Configuration is loaded as data, then the
fixed sandbox child is spawned; no model session or tool-discovery operation is
started. Generated command markers corroborate that narrow behavior. This does
not grant a general account configuration exception to generation/app-server.

Native bootstrap may create or clean its supported account-local temporary objects.
Unrelated sessions were not stopped or inventoried. The report does not claim the
entire persistent account tree stayed unchanged or that network traffic was
measured.

## Complete offline proposal and combined eligibility

The checkpoint proof is
`checkpoint-proposal-good/run/authority/account-proposal-proof.json`. The native
sandbox child edited `greeting.py` and `test_greeting.py`; the fake executable
only simulated generation, JSONL session/usage and the final schema response.
There was no native executable identity spoofing and no candidate Python execution
in host pytest.

Admission accepted exactly those two paths with original modes. The existing
trusted finalizer created and verified candidate
`5944137644feb06889b506c7b1c29d5c63beb51e` in the disposable fixture repository.
Both editable-unit and independently authored acceptance checks passed through the
existing qualified contained runner. Generator/session/usage remain explicitly
simulated; the candidate and its checks are real.

The five transport qualification cases were re-executed under
`transport-checkpoint` and bind the final implementation hashes: transport success,
native helper success, successful whole-job child draining, cancellation and
timeout. Older development probe bindings were not rewritten to match new code.

The checkpoint proposal negatives exercise missing native attribution, cleanup
before final evidence, removal of the runtime receipt after proposal publication,
and cancellation after a terminal response while the managed target is still
alive. Their separate retained records are under the corresponding
`checkpoint-proposal-*` directories. None produces a candidate. The late-cancellation case reports **cancelled** and
has no successful account runtime receipt. After those later native bootstraps
removed the good proposal's helper, its proposal link, admission and trusted
finalizer verification still passed; see
`checkpoint-proposal-good/run/authority/historical-after-native-cleanup.json`.
All 15 exact recorded checkpoint units were terminal/non-running at postflight;
that observation supplements their completion receipts and does not replace them.

The default production profiles are unchanged. The normal proposal evaluator stays
closed to native generation and reports
`codex_candidate_restricted_trial_authorization_required` for the account-aware
native request. The separate `evaluate_account_trial_prerequisites` makes an
offline decision using the same request/host/transport qualification plus two
generated invocation receipts and one receipt matching the selected account's
stable root identities. It verifies each through the historical runtime gate.
Missing or borrowed evidence refuses eligibility. Remote generation success is not
a prerequisite for evaluating the first restricted trial.

The retained decision is
`checkpoint-eligibility/run/authority/account-eligibility.json`:
**`eligible_for_separately_authorized_restricted_trial`**. Both missing-proof and
borrowed-proof variants are **ineligible**. The evaluator started no proposal
invocation. `dispatch_authorized`, `remote_credentials_verified` and
`schema_model_behavior_verified` all remain **false**.

The categories remain separate: current structural prerequisites, normalized
saved-account label, managed lifetime/transport, native runtime attribution and
inventory, exact request topology, and untested remote credentials/schema/model
behavior. The status label remains local saved-account detection only.

## Tests, limitations and next decision

Required final gates all passed:

| Command | Result |
| --- | --- |
| `PYTHONPATH=src python -m pytest -q` | **879 passed**, 116.12 s |
| `PYTHONPATH=src python -m pytest -q tests/providers` | **469 passed**, 52.47 s |
| `PYTHONPATH=src python -m pytest -q tests/execution` | **157 passed**, 33.21 s |
| `PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py` | **11 passed**, 6.29 s |
| `git diff --check` | Passed |

The 40 new account-runtime cases passed. Existing fresh-runtime, read-only,
mock, native-review, candidate admission/finalization and lifetime tests remain
passing. These test runs had no failures or retries.

Focused tests exercise root/shared-parent replacement, permission drift, `.env`,
status freshness and wrong roots, executable/start/cgroup/lock-owner linkage,
multiple owned helpers and a non-adopted sibling, incomplete/unknown/wrong-target
inventories, cleanup on either side of the final receipt, altered/missing records,
controller loss, known cancellation/timeout/uncertain outcomes, explicit mode
selection, no local fallback, and integrated account qualification/publication
checks. The native offline tools additionally exercise real managed proposal
acceptance and rejection, actual native attribution and contained candidate checks.

Attribution is deliberately bounded to the verified target and direct native
children; it is not arbitrary process-tree tracing. A fast or unsupported launch
that cannot establish the required evidence refuses acceptance. There is no
cross-session lock preventing a native janitor from winning the final-inventory
race; that race produces unavailable evidence. Historical managed receipts retain
the existing host/boot validation limits. The local-status evidence expires after
24 hours, and future trials must recheck current metadata and applicable host/code
qualification.

The next decision is separate explicit authorization and a narrow activation for a
restricted real writer trial. That trial must establish remote credential/session
usability, selected model availability/allowance, native proposal-schema behavior
and model-authored edits accepted under the preserved mode/admission rules. These
remain unproven; no saved-account label or simulated usage substitutes for them.

No Checkpoint C, model generation, login/logout, account migration, credential
copying, keyring query, software upgrade, additional real-account permission repair,
global configuration change, default-profile activation, model/billing switch,
frozen-contract/database migration, ContextOS expansion, assigned worker branch,
completed WorkerOutput, review, integration or DONE occurred. The candidate ref is
only in the disposable offline fixture repository. No push, reset, rebase or merge
into main.

The initial generated setup attempt correctly failed before native launch because
a newly created evidence ancestor had inherited a writable fixture mode. Only that
new evidence directory's creation mode was corrected; the real account was not
changed. Earlier successful development proofs remain retained. Transport proofs
were refreshed after implementation changes so the final qualification binds the
actual checkpoint code, rather than relabeling older probe records.

The evidence index `docs/phase2b2_account_runtime_binding_evidence.json` binds the
**471 retained files / 4,619,376 bytes** of safe proof/test/source evidence.
Account homes are excluded before traversal;
no real account file is indexed.

Matching-version primary source references:

- [Sandbox dispatch](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/cli/src/main.rs)
- [Fixed native sandbox execution](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/cli/src/debug_sandbox.rs)
- [Conditional cloud-config bootstrap](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/cli/src/debug_sandbox/cloud_config.rs)

Commit subject: `feat(codex): bind account-local runtime to managed invocations`.
Commit hash is returned after commit. Finish clean on
`integration/mvp-foundation`; no push.
