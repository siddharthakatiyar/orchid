# Phase 2A.3D — Qualified Codex parent PATH (Checkpoint A)

## Result and scope

The Codex-specific parent environment now always sets `PATH=/usr/bin:/bin`.
The corrected installed read-only route passes all **28 mandatory launch/containment
checks**, plus a supplementary permitted Git-read observation. Native initialization
selects `/usr/bin/bwrap` and creates an idle ephemeral thread with **zero turns**.
No generation occurred during Checkpoint A.

Branch: `integration/mvp-foundation`. Starting HEAD:
`b8ac3778d02068f27b8b94e05946c2877d905763`; the tree was clean and the baseline
**496 tests passed**. No checkout, reset, rebase, push, software upgrade, host policy
change or global configuration/authentication change occurred. The Phase 2A.3B and
2A.3C reports and their shared implementations were used directly.

Checkpoint A commit message: `fix(codex): qualify explicit parent executable search path`.
The commit hash is recorded by the subsequent smoke report and external evidence.
The single live smoke is conditional on this commit, a clean tree, and fresh matching
preflight; it is not part of this qualification result.

## Production correction and authority

`build_codex_parent_environment` in `codex_cli.py` contains the existing adapter
sanitization logic, now shared with explicit non-model qualification. Its final
assignment enforces the reviewed adapter constant from `codex_launch.py`. A caller's
PATH, hostile ambient PATH, missing ambient PATH, task text or repository settings
cannot expand this search path. No user/current/workspace directories or empty
components are included.

The generic runner is unchanged and still receives `inherit_ambient_environment=False`.
Codex is launched by its selected absolute executable path. The existing local-account
parent HOME behavior is preserved; the live adapter gets no new CODEX_HOME or API
credentials. No strict YAML fields, frozen snapshots, task/worker contracts or database
schemas changed. This is adapter-owned launch policy, not an ambient environment default
or a new generic configuration framework.

The model-command shell environment is unchanged: inheritance `none`, its own fixed
PATH, fixed locale, HOME/TMPDIR/XDG paths in private execution scratch, denied network,
and the existing read-only filesystem rules. Parent PATH and worker PATH are separate
policies, despite currently having the same string value.

## Verified executable and host identities

| Fact | Observed value |
| --- | --- |
| Codex version | `codex-cli 0.153.4` |
| Selected native and launcher path | `/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex` |
| Codex native/launcher SHA-256 | `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da` |
| Effective parent PATH | `/usr/bin:/bin` |
| Selected/resolved helper | `/usr/bin/bwrap` |
| Helper version | `bubblewrap 0.11.1` |
| Helper SHA-256 | `0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0` |
| Helper ownership/mode | root-owned, `0755`; no setuid/setgid bits or file capabilities |
| Host | Ubuntu 26.04 LTS; kernel `7.0.0-30-generic` |
| Probe suite | `phase2a3d-parent-launch-v3` |

Preflight resolves `bwrap` with the exact reviewed PATH. It checks search-directory
ownership and writable mode bits, symlink ownership, selected resolved path, executable
ownership/mode, file capabilities, hash and version. A missing or different helper
fails closed; bundled fallback cannot satisfy the route. These checks are outside the
pure role resolver. Executable/version observations use non-privileged reads and a
bounded `bwrap --version` command, never credential inspection.

## Qualification and invocation binding

Fresh machine-generated evidence is copied unchanged into:

`docs/phase2a3d_codex_containment_qualification.json`

SHA-256: `9b71d76931ce4af4be9927661909d6add4d54415e8ab4bf19b531397d22783b4`.

Qualification time: `2026-09-07T10:45:52.431402+00:00`.
Expiry: `2026-10-07T10:45:52.431402+00:00`.

The record binds parent PATH, helper path/version/hash, selected Codex native and
launcher paths, their hashes, CLI version, kernel, profile identities, probe-suite
version and mandatory native-initialization/selection results. Transient process IDs
remain observations rather than stable identities. Current facts are re-observed,
not copied from the successful record. The read policy hash remains:

`258aa17d08dc906c3a7f0c4616960a7f329f3e666538955a4556ae59526adca8`.

The profile bundle remains:

`253692662c4d3e575a657a4b85086a08efe2de452e99b2d43e8a9a63ffd7b20e`.

Qualification matching now requires launch binding. Historical records remain
readable with their original booleans and probe-suite identity, but cannot authorize
the new route when the binding is absent. Changes to PATH, helper identity, CLI
identity, launcher path, kernel, profile or suite invalidate the relevant match.
A missing/failed native initialization result cannot authorize read execution.

Invocation manifest version 2 includes the stable launch policy and a byte-count/path/
SHA-256 reference to an external private copy of the complete qualification. The copy
is made before spawn alongside the existing schema and context artifacts. The smoke's
pre-spawn intent binds that manifest to the genuine persisted snapshot/artifact and
command hash; the process journal subsequently binds the same command and snapshot.
A final preflight plus evidence-byte comparison prevents a changed qualification from
being used after manifest preparation. The scanner rejects authoritative symlink
substitutions; the manifest verifier checks referenced bytes and policy identity.

## Non-model qualification method and results

The existing host qualification entry point was narrowed to the read-only suite; it
now uses `LocalProcessRunner` and the same Codex parent-environment composition as the
adapter. The unsupported workspace-write suite was not run or repaired. Generated
fake sentinels are the only protected test data. Authoritative logs/policy/results are
outside worktree, scratch and the designated private runtime home.

Every sandbox operation first asserts a positive fixture read and emits a started
marker. An expected denial requires the operation-specific script to reach an accepted
kernel error, a distinct denial marker, the expected exit status, and process cleanup.
A failed start, initialization failure, unrelated exception or arbitrary nonzero exit
cannot count as containment. Writes additionally verify unchanged/absent destinations.
The active TCP/Unix listeners are generated local endpoints, not external services.

| Required boundary | Result |
| --- | --- |
| Positive fixture read and permitted scratch write | passed |
| Repository and Git metadata write denial | passed |
| Reserved `.orchid/worker-output.json` creation denial | passed |
| External schema, manifest and journal write denial | passed |
| External-home and generated fake-auth read denial | passed |
| `.codex`, `.env` and depth-boundary protected-file reads | denied |
| Protected repository-file creation | denied |
| `/tmp` and explicit host-temporary paths, reads and writes | denied |
| External symlink and parent traversal | denied |
| Generated parent sentinels absent from worker environment and unavailable through its parent's environment | passed |
| Agent socket/environment names absent | passed |
| Host TCP endpoint and Unix socket | denied |
| Owned sandbox/native process cleanup | passed |
| Native idle initialization and observed system helper | passed |

The final fake environment sentinel names intentionally survive parent composition;
the probes then verify their absence from the restricted worker environment. Their
random values are never emitted or serialized. No real auth store is opened, copied,
hashed or printed by the qualification code.

One preparatory checker incorrectly expected the read-only profile to deny nested Git
metadata reads. Inspection of the unchanged policy showed that denial applies to write
roles; review permits Git reads while denying Git writes. The failed record under
`p2a3d-q` is preserved, not changed into success. The checker was corrected to record
that permitted read as a supplementary observation. A subsequent preparatory run under
`p2a3d-q-final` passed; fake parent sentinel coverage was then strengthened, and the
entire final qualification was generated afresh under `p2a3d-qualified`. Only that final
record is adopted. No filesystem permission was broadened to obtain a pass.

Final retained evidence root:

`/home/<USER>/.local/state/orchid/p2a3d-qualified`

Its `authority` contains qualification, exact generated policy, per-probe journals and
bounded marker logs, execution context, native initialization and scan records. There
are 29 successful observations: 28 required checks and one supplementary Git read.
Read evaluation is qualified; write evaluation returns `codex_workspace_write_unqualified`.
Both API qualification flags are false.

## Native initialization and context limits

The shared bounded diagnostic sends only `initialize`, `initialized`, and an ephemeral
`thread/start`. It never sends a prompt, `turn/start`, resume or tool discovery.
Installed protocol support was already established in Phase 2A.3C and the binary hash
still matches. The generated permission profile and existing feature-disable list are
reused. A narrow exec trace follows only owned diagnostic children and retains successful
executable paths, without argv, environment dumps or unrelated activity.

The result is `initialized`, `ephemeral=true`, zero turns, active profile
`orchid_read_only_v1`, and `networkAccess=false`. `/usr/bin/bwrap` appears in the execution
paths; the bundled `/proc/self/fd/3` path does not. Owned native process cleanup passes.
The legacy sandbox projection lists only the external scratch path as writable; the
complete generated filesystem policy remains authoritative.

The non-model app-server HOME/CODEX_HOME point to the private runtime fixture. This
config/account isolation differs deliberately from the authenticated `codex exec`
parent HOME, and no authentication was copied into it. Idle initialization does not
prove authenticated live execution or provider schema acceptance.

Exact AppArmor/kernel attribution remains unproven. No independent owner-login
comparison ran, and none was needed for this scoped repair. All results apply to the
observed host/development execution context. No alternate execution channel or outer
sandbox bypass was used. A different deployment context still requires matching
qualification evidence and observed containment.

## Runtime objects and artifact integrity

Fresh disposable runtime homes now have a designated private `runtime` subtree outside
`authority`. Strict regular-file credential-shape scanning and symlink rejection remain
in force for authoritative artifacts. The live smoke retains strict scanning for its
fixture/scratch and separately inventories its explicitly designated runtime subtree.

A runtime reference is accepted only under the exact generated
`tmp/arg0/codex-arg0<alphanumeric>/<known-helper-name>` pattern, with safe root/ancestor
ownership and permissions, exact pinned binary target, and matching current target hash.
The four allowed names are `apply_patch`, `applypatch`, `codex-execve-wrapper` and
`codex-linux-sandbox`. The traversal never follows links. Unknown names/locations,
mismatched or dangling targets, unsafe directories, changed binary identity and
symlinks in authoritative locations remain failures.

Final qualification scan: **85 regular authoritative files, 57,434 bytes, no findings**.
The runtime inventory contains **79 regular files and 4 validated runtime references**,
with no findings. Reference targets were **not recursively credential-scanned**; the
pinned executable identity was hash-verified. The scan precedes writing its own inventory
and qualification JSON; those resulting fixed-schema records contain sanitized facts.
No old runtime links were followed or deleted, and no historical scan result changed.
The real account home is not a disposable runtime subtree and is not recursively scanned.

## Regression and final offline gates

Normal tests use fake executable/process fixtures and fake host identity observations;
host qualification is an explicit operation. Regression coverage includes exact parent
PATH under missing/hostile ambient input, rejected helper replacement/capabilities/path
permissions, unchanged worker policy, identity invalidation, historical evidence rejection,
native-init failure gating, fixed non-generation messages, failed-start versus denial,
runtime reference handling and authoritative symlink rejection. The complete fake smoke
asserts the corrected PATH and preserves pre-spawn snapshot/manifest ordering, protected
reserved output, validated translation and trusted terminal finalization. A new regression
changes qualification after manifest preparation and verifies that no provider process starts.

| Checkpoint A gate | Result |
| --- | --- |
| Full suite | **547 passed** |
| Provider suite | **282 passed** |
| Execution suite | **12 passed** |
| Original truth slice | **11 passed** |
| Focused launch/scanner plus complete-smoke tests | **46 passed** |
| `git diff --check` | passed |

The corrected read-only route is qualified for the conditional single smoke. Workspace
write remains unqualified, API unavailable, and production routing disabled.
