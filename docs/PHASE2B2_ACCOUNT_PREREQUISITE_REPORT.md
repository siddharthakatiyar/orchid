# Phase 2B2 — B4.1 account prerequisites and safe local status

## Outcome and starting point

The two authorized directory corrections completed, structural/bootstrap metadata
passed, and **one** existing-account managed status operation returned
`local_account_label_observed`, native exit 0, with verified managed completion.
No raw native account output was persisted by the wrapper or Orchid. This is a
local administrative label observation, **not credential validation, remote-session
validation, generation qualification or a candidate-writer pass**.

Starting branch: `integration/mvp-foundation`. Starting HEAD:
`6eb19a2d5f71a714132b3e9479dc9d14d0025aca`. The tree was clean, the five-entry log
matched, installed CLI remained **0.153.4**, and kernel remained
**7.0.0-30-generic**. The historical B4 report was read and remains unchanged.
No full account-layout, sandbox, proposal or managed-lifetime audit was repeated.

## Exact owner-authorized deployment correction

The user explicitly authorized removing only group/other-write bits from the two
existing directories below. This was an explicit one-time deployment operation;
production metadata preflight does not call it or repair permissions.

`tools/harden_codex_account_directories.py` permits only these two literal paths.
It used the existing component-by-component no-follow directory descriptor helper,
required the current non-root owner, checked both targets against the hash-verified
historical metadata before changing either, and retained original metadata.
`fchmod` operated on the verified held descriptors with
`new_mode = old_mode & ~0o022`. It rechecked path/descriptor identity before each
change, verified each resulting mode and rechecked both named paths afterward.

| Authorized directory | Device / inode | UID / GID | Before | After | Action |
| --- | --- | --- | --- | --- | --- |
| /home/<USER>/.codex | 2050 / 3421629 | 1000 / 1000 | 0775 | 0755 | Removed group-write bit |
| /home/<USER>/.codex/tmp | 2050 / 4066426 | 1000 / 1000 | 0775 | 0755 | Removed group-write bit |

Both completed; neither was a no-op. No ownership, ACL, recursive or global umask
operation was issued. The helper never lists account contents. It records partial
outcomes without restoring a less restrictive mode if an operation fails.
No mode change was issued for HOME, tmp/arg0, auth.json, config.toml, another
session's helper or any other real account path. The mode changes are deployment
state, not repository files. No account file was added to Git.

Retained correction records are under
`/home/<USER>/.local/state/orchid/p2b2-b41-20260909/directory-correction`.
Historical B4 unsafe observations were neither rewritten nor promoted.

## Current structural/bootstrap result

The existing metadata diagnostic now binds all four required directories:

| Selected path | Device / inode | Mode |
| --- | --- | --- |
| HOME=/home/<USER> | 2050 / 3407874 | 0750 |
| CODEX_HOME=/home/<USER>/.codex | 2050 / 3421629 | 0755 |
| CODEX_HOME/tmp | 2050 / 4066426 | 0755 |
| CODEX_HOME/tmp/arg0 | 2050 / 4101601 | 0700 |

All have UID/GID 1000/1000. `.env` was absent on current metadata checks, including
before launch and postflight. `config.toml` was present; Orchid did not open its
contents. Persistent account state was not copied, hashed, recursively inventoried
or treated as an empty invocation root.

The B4 diagnostic remains conservative: by itself it still reports that status
configuration isolation, runtime attribution and normalized status evidence are
unproven. The new fixed administrative status caller makes a narrowly scoped
exception for loading owner configuration **as data**, under the reviewed status
policy. It does not remove those guards from model execution or general readiness.
Any `.env` object, including a dangling link, remains a prelaunch blocker.

One metadata regression was fixed: the root-owned sticky-ancestor exception now
uses a path component's position rather than comparing its name with the leaf.
A generated path ending in `tmp` below `/tmp` had incorrectly rejected the earlier
`/tmp` ancestor. This does not relax ownership, symlink or writable-leaf checks;
production preflight remains observational.

## Installed status-isolation decision

Decision: the installed fixed `login status` administrative dispatch may load the
owner's configuration as data and consult the CLI's saved-account mechanism.
It does not need exec's unsupported-for-status `--ignore-user-config` switch.
No unsupported flag, forced login-method override, credential backend override,
login/logout command, app-server initialization or alternative status command was
attempted against the real account.

The retained matching-version CLI source dispatches `LoginSubcommand::Status`
directly to `run_login_status`. That function loads and validates configuration,
loads selected auth with API-environment enablement false, prints a status label
and exits. The direct login actions and their file logger are separate paths.
The status path does not call the login-restriction enforcement routine that can
log a user out. The auth configuration validation used here is not that mutating
enforcement routine. The saved ChatGPT load constructs auth state; this status
branch does not request a token refresh or start a model session.

The fixed environment has no API/access-token/workload-identity selectors, agent
sockets or unrelated inherited variables. Existing configuration-backed model
provider token commands are distinct from saved CLI account loading. Native
configuration errors can contain sensitive data; their contents are discarded by
the wrapper. Exotic saved-account mechanisms and service contact are not inferred
from the label. Network traffic was not measured, so zero generation is not a
claim of zero network traffic.

Generated non-secret native checks corroborated the relevant dispatch behavior:

| Generated fixture | Managed normalized result / observation |
| --- | --- |
| Nonempty account with auth-shaped file lacking usable credentials; configured notify, hooks, MCP, provider credential command and plugin entry | `local_account_label_observed`; configured command marker absent |
| Same configuration, generated auth file absent | `not_logged_in`; command marker absent |
| Generated API-key value containing an email-shaped sentinel | `api_mode_observed`; sentinel absent from authority artifacts |
| Generated invalid configuration containing that sentinel | `configuration_error`; sentinel absent from authority artifacts |
| Generated `.env` added afterward | Rejected before launch |

Each executed generated case had verified managed completion, zero authority scan
findings and unchanged generated auth bytes/existence. No configured command
marker appeared. Hook and plugin entries were configuration data here; this is not
a claim that their session-time execution was exercised or qualified. No generated
credential was used for generation. These are generated fixtures, not observations
of the owner's credential contents.

Generated native proof:
`/home/<USER>/.orchid-b41-generated-status-20260909/result.json`.
This fresh private fixture was placed directly under the safe owner HOME because
the normal evidence tree has pre-existing group-writable `.local`/`state` ancestors.
Those unrelated existing directories were not chmodded. Two earlier setup attempts
are retained under the B4.1 evidence root: one fixture serializer rejected an array;
the next correctly failed the structural check beneath those writable ancestors.
Neither attempt launched native status. The serializer was corrected only in the
explicit generated probe tool.

## Bounded wrapper and no-raw-output evidence

`src/providers/codex_status_wrapper.py` is a small fixed-command child, run by the
existing managed launcher with `/usr/bin/python3 -I -S`. It exposes no CLI command,
prompt, credential or general argv input. Its only native command is the pinned
absolute executable followed by `login status`. It checks the pinned native hash,
exact environment, bound root identities and `.env` absence before native launch.

The wrapper uses separate native stdout/stderr pipes, reads at most **4,096 total
bytes** into memory, and imposes a **10-second** native deadline. Native stdin is
`/dev/null`; `close_fds=True` and explicit pipe redirection prevent inheritance of
managed log descriptors. Unknown, failed, oversized and timed-out output become
stable unavailable results; native output and exception text are never echoed.
The wrapper has an invocation-local zero core-size limit. It changes no global
crash or host policy.

Only a closed JSON record containing status/reason enums, numeric exit information,
observation time and two false qualification fields reaches managed stdout.
Managed stderr stays empty. A known API status prefix can be recognized while
its entire underlying value is discarded. Configuration error details are also
discarded. No raw output is written and later redacted; no native-output hash,
email, account identifier or token fragment is retained.

`src/providers/codex_account_status.py` reuses ManagedJob, the existing parent
environment builder, protected finite stdin, evidence publication and completion
validator. It creates a new neutral working directory and binds the structural
request, wrapper identity and fixed status policy before launch. Native status is
a child inside the same managed cgroup; no external lifetime mechanism is added.
The managed service requests and verifies **UMask=0077**, with a **20-second**
whole-job budget and existing bounded stop behavior. A local process result alone
cannot substitute for verified managed completion.

Cancellation, deadline, failed/unknown teardown, structural drift or malformed
normalized records cannot produce a successful account observation. Root/bootstrap
facts are rechecked before release and after completion. Exclusive authority and
managed operation reservation prevent replay into the same operation; there is
no retry or alternate-command loop. This helper is not connected to production
provider qualification or dispatch.

Offline tests use generated secret/email values on both streams, large output,
failed exits and native timeout. A separate standalone-wrapper subprocess test
verifies only normalized output crosses its stdout boundary. Fake manager tests
exercise exact environment/argv/UMask, cancellation, timeout, failed native exit
and unknown teardown. They do not claim real manager evidence; the explicit
native generated probes and real observation provide that separately.

## One real observation and cleanup

Exactly one real status invocation ran after both directory corrections,
current metadata checks, source review and the focused normalization tests passed.
Its complete target environment was:

```text
HOME=/home/<USER>
CODEX_HOME=/home/<USER>/.codex
PATH=/usr/bin:/bin
LC_ALL=C.UTF-8
```

LC_ALL is fixed so Python/native locale bootstrap does not add an uncontrolled
locale variable. No API credential or unrelated ambient environment was included.
The native binary remained
`/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex`,
SHA-256 `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`.

| Observation | Value |
| --- | --- |
| Normalized status | `local_account_label_observed` |
| Reason | `native_label_only` |
| Native exit | 0 |
| Observation time | 2026-09-09T07:37:22.735988+00:00 |
| Managed completion verified | true |
| Remote credentials verified | false |
| Generation qualified | false |
| Managed receipt SHA-256 | `33aa859a4aec40f8329428131a49369563275f674b91ec1f8c0a3740f46e9b81` |

Authority and managed receipt:
`/home/<USER>/.local/state/orchid/p2b2-b41-20260909/existing-account-status`.
Independent postflight validated the exact receipt, closed stdout schema, empty
stderr, unchanged selected structural bindings and a clean authority scan.
Managed stdout contained **231 bytes** of normalized JSON; stderr contained
**zero bytes**. The authority scan covered **18 files / 10,481 bytes**, zero findings.
All **five exact recorded units** (four generated, one real) were non-running at
postflight. Unit absence is not substituted for the managed receipt.

No raw account output was persisted by the wrapper or Orchid, including the
wrapper-controlled journal channels. Native bootstrap may create or clean native
runtime objects under its documented account-local layout. The account filesystem
was not recursively scanned, declared wholly unchanged, or adopted as a qualified
candidate-runtime inventory. Orchid did not inspect credentials or touch another
session's helper. Normal CLI bootstrap effects are distinct from the two explicit
owner-authorized mode changes.

## Remaining work and scope

The permission and bounded local-status prerequisites are resolved for this
observation. Remaining prerequisite: implement and test invocation-specific
account-local runtime attribution, binding, lifecycle/inventory evidence and its
integration with the existing managed candidate path. Production qualification
stays closed. This status observation cannot replace that work.

The B4 auth-shaped fixture already demonstrated why a native local-account label
is not proof of usable credentials. Remote session validity, model availability,
allowance, proposal-schema acceptance and model-authored candidate acceptance
remain untested. Any later generation requires separate explicit authorization.
No Checkpoint C, generation, API execution, account/runtime migration, credential
copying, token inspection, direct keyring query, login/logout, app-server experiment,
software upgrade, global policy, model/billing change, runner/scanner/finalizer
redesign, contract/database migration, ContextOS expansion or production promotion
occurred. No push or merge into main.

## Source and verification references

The B4 source observations were reused. The narrowly needed auth/config callees
were additionally retained from the same official version tag under
`/home/<USER>/.local/state/orchid/p2b2-b41-20260909/inspection`.
Version-tagged source corroborates the installed probes; it is not a claim of
reproducible binary provenance.

- [Fixed status dispatch](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/cli/src/main.rs)
- [Status versus direct login actions and logging](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/cli/src/login.rs)
- [Auth loading and separate mutating enforcement](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/login/src/auth/manager.rs)
- [Selected storage load behavior](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/login/src/auth/storage.rs)
- [Configuration-to-auth mapping](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/core/src/config/auth_keyring.rs)

Final gates: **839 full-suite, 429 provider, 157 execution and 11 truth-slice
tests passed**. `git diff --check` passed. The initial parallel provider run had
428 passes and one failure in an existing 50 ms cancellation test, which cancelled
before its expected partial native-session event. That test passed in isolation;
the full provider suite then passed without concurrent test load. No unrelated
cancellation implementation or test expectation was changed. The real account
status was not retried.

The evidence index `docs/phase2b2_account_prerequisite_evidence.json` binds
**114 retained files / 205,571 bytes**: diagnostic sources, correction records, generated proofs, actual managed
status/cleanup and final test/code observations by exact size and SHA-256. Generated
account homes are excluded before traversal. No real account file or native raw
account output is indexed. The historical B4 report is byte-for-byte unchanged.

Commit subject: `feat(codex): add safe managed account status observation`.
The commit hash is returned after commit. Finish clean on
`integration/mvp-foundation`; no push.
