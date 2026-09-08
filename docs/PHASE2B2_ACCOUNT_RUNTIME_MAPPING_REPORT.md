# Phase 2B2 — B4 account/runtime mapping: blocked deployment checkpoint

## Outcome and baseline

The existing account mapping is **not qualified**. No authenticated native status
or initialization operation was launched, and no generation was performed.
This is the authorized blocked diagnostic/tests/report disposition, not completion
of an account-aware proposal implementation. Historical B3 grants remain
fixture-only; no production profile or invocation entry point was enabled.

Starting branch `integration/mvp-foundation`, HEAD
`1c84d33780e2188b67e101cb121332b15a3c9b65`, clean tree and six-entry log matched the
request. Baseline full suite: **803 passed**. Installed CLI: **0.153.4**;
kernel: **7.0.0-30-generic**. The pinned executable remains
`/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex`,
SHA-256 `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`.
The B3 integration, B2 runtime inventory and A3E read-only reports were read.
Their code, qualification records and evidence were not changed or recast.

## Installed support and proposed layout

The intended persistent selection remains HOME=`/home/<USER>`,
CODEX_HOME=`/home/<USER>/.codex`. That state root is allowed to contain
account data. It must never be passed to the invocation artifact scanner or the
fresh-empty-home preparation function. Authentication would remain
`local_account`, billing `subscription`; no credential backend, login method,
API environment or model selection was changed.

Installed `exec --help` explicitly says `--ignore-user-config` skips the user
config while authentication still uses CODEX_HOME. The installed status and
app-server interfaces reject that option. The version-tagged official source
resolves explicit CODEX_HOME as an existing canonical directory, otherwise
HOME/.codex. File auth is selected beneath that root; direct keyring lookup
uses its canonical path in the namespace key. Relocating CODEX_HOME is therefore
not an independent helper-runtime relocation.

The bounded help/schema/source inspection found helper creation fixed beneath
CODEX_HOME/tmp/arg0. SQLite and log-directory settings exist but do not relocate
that arg0 bootstrap path. No independently supported helper-runtime location was
established. Proposed layout, if later qualified:

| Responsibility | Scope |
| --- | --- |
| Persistent account/configuration | Approved existing HOME/CODEX_HOME; native CLI may use its own authentication mechanism. No Orchid credential reads, copies or hashes. |
| Shared runtime parent | CODEX_HOME/tmp/arg0; parent topology is checked before launch, not adopted as invocation-owned output. |
| Invocation helper | Exact generated directory attributed to the managed native target's held lock descriptor, then exact object identities; random name learned after bootstrap. |
| Orchid authority | External snapshots, schema, journals and captures; unchanged strict artifact scanning. |
| Worker source and scratch | Separate disposable source and per-operation scratch with existing native permission rules. Account-wide read access is not granted. |

This proposed layout was exercised only with generated account state. It has not
been added as an accepted alternative to the B2 private-runtime binding.

## Concrete existing-account blocker

Narrow `lstat` observations, with no account directory listing or file-content
reads, found:

| Exact path | Observation |
| --- | --- |
| /home/<USER> | Directory, UID/GID 1000/1000, 0750 |
| /home/<USER>/.codex | Directory, UID/GID 1000/1000, **0775** |
| /home/<USER>/.codex/tmp | Directory, UID/GID 1000/1000, **0775** |
| /home/<USER>/.codex/tmp/arg0 | Directory, UID/GID 1000/1000, 0700 |
| /home/<USER>/.codex/.env | Absent at observation time |

The two group-writable parents violate the existing runtime parent rule forbidding
0022 bits. A private arg0 leaf does not protect against substitution through a
writable ancestor. Managed UMask=0077 affects new objects; it does not repair these
existing parents. No chmod, deletion, repair, security change, account migration
or recursive inspection was performed. The reusable metadata diagnostic stops
before descending into a structurally rejected account root.

Normalized existing-account result: **status_unavailable — not run because the
selected account root failed structural preflight**. This does not mean the user
is logged out. The interactive shell's login status was not substituted for the
intended managed environment. Real .env/config/auth contents and keyring secrets
were not opened, logged, copied or hashed.

## Bootstrap and configuration findings

The tagged arg0 source loads CODEX_HOME/.env before ordinary argument/config
processing, filters CODEX_-prefixed keys, and sets other environment keys. A
fresh generated fixture with .env setting TMPDIR produced the native temporary
helper-root refusal even for `exec --ignore-user-config --help`. This confirms
that the config switch does not suppress that bootstrap mechanism in this binary.
A future account .env presence must therefore block until an independently
supported suppression or reviewed deployment prerequisite exists; this operation
does not delete, read or rewrite a real .env.

Generated invalid config.toml made `login status` report configuration loading
failure. `login status --ignore-user-config` and
`app-server --ignore-user-config --help` both rejected the option. Status cannot
be assumed to share exec's user-config isolation. `--strict-config` is schema
validation, not suppression. No forced login-method setting was supplied.

The existing initialization diagnostic uses a fresh isolated home. It cannot
be relabelled account-aware. The installed app-server interface did not establish
the required user-config isolation, so no fixed initialize/ephemeral-thread
protocol was sent using the real account. No turn/start, resume, generic discovery,
model smoke or remote proposal-schema test occurred.

## Generated managed observations and attribution

The explicit tool `tools/probe_account_mapping.py` uses existing ManagedJob,
parent environment construction, native sandbox command/profile, candidate source
fixture and authority scanner. The tool accepts only a new diagnostic output root
and constructs its own account home. It has no real-account status entry point.
Approved parent PATH/Bubblewrap, pinned binary and service UMask=0077 were checked.
It does not modify the runner, managed lifetime mechanism, scanner, finalizer,
permission rendering, configuration snapshots or database schemas.

Final generated evidence is beneath:
`/home/<USER>/.local/state/orchid/p2b2-b4-20260909/generated-3`.
Two sequential managed native sandbox operations reused a nonempty generated
persistent home with auth-shaped and unrelated-state sentinels. Both passed:

- Source read and in-place edit with original mode preserved; writable scratch
  root positive control.
- Six protected read denials per operation: generated auth, unrelated account
  state, locked sibling helper, authority, sibling sentinel and user-manager bus.
  These are file-read denials, not a new socket-connect/network qualification.
- Exact target PID from managed identity; pinned native `/proc/PID/exe`; its open
  `.lock` descriptor and FLOCK owner PID; distinct generated helper paths and
  device/inode identities for each operation.
- Four existing alias names with exact pinned executable targets, helper 0700
  and lock 0600. These are diagnostic object observations, not a newly accepted
  account-runtime inventory receipt.
- Matching verified managed completion and separate strict authority scans with
  zero findings. The account tree was not scanned or copied into authority.
- A concurrently held generated sibling lock directory survived both operations;
  it was never adopted as owned-helper evidence.

The helper remained after each sandbox process completed. Before operation two
finished, operation one's unlocked helper had disappeared through native bootstrap
janitor behavior. The tagged source describes this cleanup and a tempdir guard,
while the exercised CLI exit paths leave helper directories behind until a later
bootstrap removes them. Absence was not counted as a clean inventory or teardown
proof. No deleted links were recreated. The controller did not clean another
operation's helper; no real account-native bootstrap was launched.

This demonstrates a useful attribution observation, not the required complete
production binding lifecycle. The diagnostic does not permit a borrowed helper,
root substitution or missing postflight object to authorize capture. Those paths
remain unavailable because no account-aware capture/qualification path exists.

The generated status observations were:

| Generated fixture / command | Installed observation |
| --- | --- |
| auth.json containing only a generated non-credential field | `Logged in using ChatGPT` |
| No auth.json in that generated account root | `Not logged in` |
| Explicit generated non-secret API-key sentinel | API mode reported; never used for generation or sent to a service by this tool |
| Invalid generated config.toml | Configuration loading failure |
| Status/app-server with ignore-user-config | Unsupported argument |
| Exec help with ignore-user-config plus generated bootstrap TMPDIR | Bootstrap helper-location refusal |

In particular, the native status label alone is not proof of usable credentials,
remote session validity or generation capability. No actual account identity or
email metadata was collected. Raw logs in these probes contain only generated
state; **this log-retaining path must not be used for real account status**. A
bounded normalization channel before persistence remains unimplemented here.
No API credential fallback or account-readiness inference was added to Orchid.

Preparatory failed/partial probes are retained separately. `generated-1` attempted
a scratch/tmp write that the existing native policy denied; the final positive
control uses the explicitly writable scratch root. No permission rule was widened,
and scratch/tmp write success is not claimed. Its error handler also attempted a
second terminal publication after an already-recorded failed completion; the
harness now avoids that. `generated-2` passed both sandbox operations but stopped
when the generated auth-shaped file unexpectedly yielded the ChatGPT status label.
The corrected final probe records that limitation rather than assuming credentials.
These attempts are not qualification evidence.

## Code, evidence and readiness

`src/providers/codex_account_preflight.py` is a small, explicit metadata-only
**diagnostic**, not a dispatch gate. It binds safe selected root identities, checks
only the named bootstrap paths without opening their contents, recognizes shared
parents separately and supports structural rechecks. A persistent root need not
be empty. Symlink roots, unsafe parents, changed roots and newly present bootstrap
paths invalidate observations. It never reports generation qualified, even for an
empty or structurally acceptable home.

Ordinary generated tests enforce no account read/list/recursive traversal,
nonempty-root handling, no readiness inherited from an empty home, bootstrap
presence, group-writable root/shared parent rejection, root substitution and link
rejection. Existing read-only/native-review identity and complete managed fake
proposal regressions run unchanged in the final suites.

The requested passing account-aware preparation, runtime inventory integration,
normalized managed account status and combined prerequisite evaluator are **not
implemented or claimed**. Implementing an accepting branch on this host would
skip the structural prerequisite. Historical fixture qualification still cannot
authorize the native executable. Evidence levels remain separate:

| Evidence level | Disposition |
| --- | --- |
| B3 deterministic managed proposal pipeline | Historical fixture-only pass; regression suite retained |
| Generated account-local native sandbox observations | Passed within the scope above |
| Existing-account detection | Unavailable; structural preflight blocked |
| Account-aware native initialization | Not run; required config isolation not established |
| Remote proposal-schema acceptance | Untested |
| Model-authored candidate acceptance | Untested |

Zero model generation. Network traffic was not measured: zero generation is not
a claim of zero network traffic. No software installation/upgrade, global policy,
authentication state, billing, model, worker assignment/review/DONE, main merge,
push, Checkpoint C or orchestration expansion occurred.

## Sources, retained evidence and next prerequisite

Installed help outputs and bounded official source/schema files are retained under
`/home/<USER>/.local/state/orchid/p2b2-b4-20260909/inspection`.
The public version tag is source corroboration, not a reproducible-build proof;
installed generated probes establish the exercised behavior. Current documentation
is supporting context, not evidence of installed version identity.

- [Official advanced configuration](https://learn.chatgpt.com/docs/config-file/config-advanced)
- [Version-tagged arg0/bootstrap source](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/arg0/src/lib.rs)
- [Version-tagged home resolution](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/utils/home-dir/src/lib.rs)
- [Version-tagged auth storage](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/login/src/auth/storage.rs)
- [Version-tagged status/config loading](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/cli/src/login.rs)
- [Version-tagged configuration schema](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/core/config.schema.json)

The exact next prerequisite is owner-established account/runtime parent ownership
and permissions compatible with the existing no-group/world-write policy, plus a
supported/reviewed bootstrap and status configuration isolation policy. Changing
those real directories was outside this operation's authorization and was not
performed. A separately owner-initialized persistent Orchid Codex home is a
possible deployment alternative, but requires explicit owner login there and
fresh qualification; no credential copying, migration or login was performed.

After that prerequisite, a separate checkpoint would still need accepted
per-invocation account-runtime binding/inventory, a safe normalized managed status
channel, and matching prerequisite evidence. Any eventual generation needs its
own explicit authorization. This checkpoint grants none.

Final gates: **813 full-suite, 403 provider, 157 execution and 11 truth-slice
tests passed**. `git diff --check` passed. Ten focused metadata regressions were
added; no tests call the real account or perform generation.

`docs/phase2b2_account_runtime_mapping_evidence.json` indexes **365 files,
2,283,172 bytes**, verified by exact size/SHA-256. Generated persistent account
homes and their shared runtime trees are explicitly excluded without traversal;
owned helper identities are retained in diagnostic authority records instead.
No real account file is indexed. The index includes installed-help and bounded
public-source observations, preliminary failures, final generated managed receipts,
metadata-only existing-account disposition and test/code bindings. Postflight
checked only the **13 unit names from this checkpoint's exact intents**: all were
non-running. That observation is not substituted for managed completion evidence.

Commit subject: `test(codex): record blocked account runtime mapping preflight`.
The commit hash is returned after commit. Finish on `integration/mvp-foundation`,
clean, with no push.
