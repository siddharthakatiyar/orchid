# Phase 2B2 — B2 private native runtime and exact reference inventory

## Outcome and starting state

Fresh managed native runtime creation and inventory **passed** with explicit
service-local `UMask=0077`. Four fresh corrected native cases each produced
**zero runtime findings, one regular runtime file and four validated helper
references**. The original seven findings were reproduced in a separate fresh
control using the inherited `0002` mask. No historical artifact was repaired.

Branch: `integration/mvp-foundation`. Starting HEAD:
`a253a891ec943e24c428d2a710eada99d5cfc815`, clean as requested.
Baseline full suite: **737 passed**. Installed Codex CLI: **0.153.4**;
kernel: **7.0.0-30-generic**. Existing systemd 259 supports service-local UMask;
its installed `systemd.exec(5)` documentation was inspected and the actual
effective property was verified. The approved parent PATH remains
`/usr/bin:/bin`, with `/usr/bin/bwrap` unchanged.

**Zero real model/API calls. No Checkpoint C, live smoke, full proposal-adapter
integration or qualification promotion.** `qualify_proposal` remains closed.
No lifetime redesign, detach-suite repeat, scanner replacement, new runner,
contract/database change, software installation, global configuration or host
security/authentication change occurred.

## Each original finding and its cause

Original root (read without modification):
`/home/<USER>/.local/state/orchid/p2b2-b1-20260908/native-additional-gated/runtime`.
All seven objects belong to UID/GID **1000/1000**. Thus these were not wrong-owner
findings. Inspections used `lstat` and `readlink`; symlink permission bits were
not interpreted as ordinary-file modes.

| Runtime-relative path | Type / actual mode | Exact validator finding | Established cause / expected rule |
| --- | --- | --- | --- |
| `tmp` | directory, 0775 | runtime_ownership_or_mode | Group-write bit violates existing 0022 forbidden-bit check. |
| `tmp/arg0/codex-arg00dF7TT` | directory, 0775 | runtime_ownership_or_mode | Same unsafe group-write creation result. |
| `tmp/arg0/codex-arg00dF7TT/.lock` | regular file, 0664 | runtime_ownership_or_mode | Same unsafe group-write creation result. |
| `tmp/arg0/codex-arg00dF7TT/apply_patch` | symlink, 0777 | unexpected_runtime_link | Supported name/layout/target, but unsafe parents. |
| `tmp/arg0/codex-arg00dF7TT/applypatch` | symlink, 0777 | unexpected_runtime_link | Supported name/layout/target, but unsafe parents. |
| `tmp/arg0/codex-arg00dF7TT/codex-execve-wrapper` | symlink, 0777 | unexpected_runtime_link | Supported name/layout/target, but unsafe parents. |
| `tmp/arg0/codex-arg00dF7TT/codex-linux-sandbox` | symlink, 0777 | unexpected_runtime_link | Supported name/layout/target, but unsafe parents. |

Each link's exact target text was the currently pinned approved executable:
`/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex`,
SHA-256 `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`.
The generated suffix above is retained evidence only, never production logic.

The earlier successful read-only inventory used the same designated `runtime`
home, pinned executable, helper path grammar, aliases and strict validator. Its
root, `tmp`, `tmp/arg0`, and generated helper directory were 0700. B1 supplied
the correct root and expected executable and already called the existing
reference-aware validator. There was **no missing reference-policy opt-in,
incorrect root, or unexpected executable target** to fix. The reference failures
were consequences of the unsafe parent modes; no alias allowlist expansion was
needed.

The historical B1 receipt did not record an effective UMask, so the controller's
0002 observation alone was not used as proof of that service's mask. This B2
control directly recorded service **0002**, launcher **0002**, pinned native
Codex processes **0002**, and command **0002**, reproducing the three unsafe modes
and all four reference rejections on an exclusively created runtime root. The
only executed program creating the native `tmp/arg0` layout was the actual pinned
native sandbox path; the generated command edited source, not runtime. This
establishes native bootstrap creation as the component and the inherited creation
policy as the demonstrated cause. Exact native syscall flags were not inferred
from final stat alone.

## Small implementation and policy changes

`ManagedJob.start(..., creation_mask="0077")` adds an opt-in creation policy.
The mask is in the hashed launch specification before service creation.
`UserManager.create` passes the real `UMask=0077` service property; observed UMask
is retained with initial/terminal properties and verified by existing completion
validation. The trusted launcher reports its own mask from `/proc/self/status`;
Orchid rejects mismatch before releasing the target. Unsupported masks are
rejected. Omitting the option preserves the existing path and old receipt rules.
No process-wide controller `umask()` call or environment variable masquerading
as a mask was added.

`prepare_codex_runtime` in the existing `codex_smoke` module exclusively creates
one 0700 runtime home through a checked non-symlink parent directory descriptor,
requires the declared empty initial inventory, and returns a binding of root
path/device/inode/UID/GID/mode, pinned executable path/hash and policy hash.
Pre-existing directories, files and links are rejected, not adopted or cleaned.
The explicit proof caller places runtime, fake HOME, authority, source and scratch
in distinct sibling subtrees and persists its runtime binding before launch.
No real account store is used.

`inventory_codex_runtime(..., runtime_binding=...)` reuses the same strict
inventory, adding exact root/context binding verification. Parent checks now use
non-following metadata and require actual directories. Existing general
artifact scanning and old caller behavior remain intact. The new private-runtime
policy binding is `codex-private-runtime-v1`, SHA-256:

`f72b4c098732799e4174dba4d265c50710c89161d786f4378bd0c421f6a84e8c`.

Accepted references still require all of:

- Location under the exact designated private runtime root, following existing
  `tmp/arg0/codex-arg0[A-Za-z0-9]+/<supported-alias>` grammar.
- One of the same four explicit aliases, expected owner and safe directory parents.
- Exact link target text equal to the trusted pinned regular executable path.
- Matching executable SHA-256, checked by opening that trusted path, never by
  following the runtime link or recursively scanning its target.
- For new bound callers, the original runtime root identity and current policy
  and executable identities.

Unknown, wrong-location, wrong-target, dangling and chained links remain failures.
A root from another invocation or a substituted root fails its binding. Authority
symlinks remain rejected by the separate artifact scanner. No link was copied
from an earlier run or chmodded to obtain acceptance.

Changing the creation mask invalidates its launch/receipt linkage; ineffective
service/launcher settings are rejected. Changing the runtime policy hash, root
identity or executable identity invalidates the new runtime binding/evidence.
Historical B/B1 failures and read-only observations are not rewritten as new
private-runtime successes.

## Creation policy and candidate modes are distinct

The controller's mask remained **0002 before and after every case**. The service,
trusted launcher, sampled Codex parents/native helpers, and final command showed
**0077** in the corrected cases. Some transient Bubblewrap setup processes were
observed with **0000** before the final command ran with 0077; the report does not
claim every helper has an invariant mask. No controller normalization touched
native output. The runtime creation result is supported by the verified service
policy, launcher/native observations, fresh control comparison, and actual native
objects after verified teardown.

With the corrected policy, actual native directories `tmp`, `tmp/arg0`, and the
fresh generated helper directory were **0700**; the actual native `.lock` was
**0600**. Symlinks reported conventional **0777** metadata, validated separately.
Their native generation and exact targets are recorded in non-following metadata.

The mask is inherited by command children and affects newly created source files.
Existing source admission rules were not changed:

| Real native editing case | Observed behavior | Existing capture/admission result |
| --- | --- | --- |
| In-place write to assigned 0644 file | Remained 0644 | Accepted |
| Atomic replacement explicitly preserving assigned mode | New temporary initially 0600; editor explicitly set original 0644 before replacement | Accepted |
| Ordinary atomic replacement without mode preservation | New temporary and replacement remained 0600 | Capture rejected: candidate_mode_unsupported |
| Deliberate 0644 → 0755 transition | Remained 0755; no repair | Admission rejected: mode_change_unsupported:greeting.py |

The explicit-preservation case is not presented as default editing behavior.
The default atomic case's rejection is an expected compatibility implication of
private creation. No post-edit normalization salvaged it. All failed candidate
observations remain retained.

## Fresh managed non-model proof and scans

Evidence root:
`/home/<USER>/.local/state/orchid/p2b2-b2-runtime-20260908`.
Reproducible explicit entry point: `tools/probe_private_runtime.py FRESH_ROOT`.
It reuses `ManagedJob`, the existing candidate fixture/capture/admission APIs,
parent environment builder, candidate profile, `_sandbox_command`, runtime
inventory and authority scanner. Metadata collection is evidence only, not a
second acceptance scanner.

Five fresh jobs ran: one inherited-mask control and four corrected source-mode
cases. Initial runtime inventories were empty and clean. Only `codex sandbox`
was invoked; no `codex exec`, generation protocol, turn/start, resume or real
account smoke was used. Bounded scratch gates allowed the actual pinned Codex,
approved `/usr/bin/bwrap` and command process identities/masks/cgroups to be
observed. Source-read positive controls ran; generated host-home and controller
file reads were denied in every case. Every job completed successfully at the
process/lifetime layer and its matching managed receipt validated before runtime
postflight inventory. Candidate acceptance remained a separate decision.

| Case | Runtime findings | Validated references | Authority files / bytes / findings |
| --- | --- | --- | --- |
| Inherited-mask control | 7 (3 mode + 4 reference) | 0 | 24 / 265,011 / 0 |
| In-place | 0 | 4 | 30 / 267,617 / 0 |
| Explicitly mode-preserving atomic replacement | 0 | 4 | 30 / 268,306 / 0 |
| Default atomic replacement | 0 | 4 | 26 / 266,686 / 0 |
| Unauthorized executable-bit change | 0 | 4 | 30 / 267,704 / 0 |

Each runtime inventory contained one regular runtime file. Authority scans were
performed in the authority subtree; runtime references were inventoried separately
and their executable contents were not recursively scanned. All five exact owned
units were non-running at postflight. The B1 lifetime mechanism was unchanged;
its full detach/counterexample suite was not repeated.

`docs/phase2b2_runtime_inventory_evidence.json` binds 139 retained files by SHA-256
and size, including intents, initial properties, launcher observations, target
masks, terminal receipts, root bindings, inventories, source decisions and scans.
All **367 files** in the original B1 index were independently hash/size verified
unchanged. The earlier **93-mode/four-reference** failure and B1's
**three-mode/four-reference** failure retain their original classifications.

## Tests, commit and remaining work

Focused regressions cover private preparation under permissive ambient creation,
unchanged controller mask/environment, actual service and launcher mask checks,
pre-existing/symlink/substituted/cross-invocation roots, unsafe new files/directories,
wrong ownership, exact reference acceptance, changed policy/binary identity,
wrong-target/dangling/chained/authority references and no arbitrary target reads.
Existing candidate-mode and mock/read-only regressions remain in force; actual
source-mode cases above used the native sandbox and existing capture/admission.
A missing `os` import in new test code was corrected before the final gates.

| Final gate | Result |
| --- | --- |
| Full suite | 753 passed |
| Providers | 358 passed |
| Execution | 142 passed |
| Truth slice | 11 passed |
| git diff --check | passed |

Commit subject:
`fix(codex): create private native runtime and validate helper references`.
The commit hash is reported after commit rather than embedded here.

The runtime creation/inventory blocker is resolved for this explicit, tested
policy. The next separate operation must connect the existing managed backend
to the full asynchronous proposal adapter, including stdin/JSONL/native-session
handling and combined qualification. None of that integration, authenticated
inference, full Checkpoint B qualification or live-writer permission is claimed.
Qualification and production routing remain closed. Zero real model/API calls.
No Checkpoint C. No push, history rewrite, global policy change or old-evidence
modification.
