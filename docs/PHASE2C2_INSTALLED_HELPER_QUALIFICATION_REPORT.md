# Installed helper qualification — blocked by native descriptor compatibility

**Containment qualification and the regression baseline are not restored.** The
reviewed selection connection is implemented and the installed helper starts
successfully, but pinned Codex 0.153.4 supplies the same descriptor to multiple
Bubblewrap file masks. Bubblewrap 0.12.0 consumes/closes that descriptor, and the
next mask fails with `Bad file descriptor`. No successful qualification, qualified
offline selection, dependent proof or full-suite success is claimed.

Starting branch `integration/mvp-foundation`, HEAD
`e0f76d21cb75533c4fab26c2c1ac030b1475af67`, clean tree. Branch, HEAD, status, six-entry
log, diff check, UID/GID and kernel were verified before editing. Controllers ran
as UID/GID **1000/1000**, kernel **7.0.0-30-generic**. The required installation,
build, deployment and supervisor-candidate reports were read. No installer rerun,
sudo, privileged workload, policy reload, package or global configuration change
occurred during this qualification operation.

## Installation and current observations

The earlier installation was **explicitly delegated by the owner to the coding
agent** with “execute it.” The agent executed the reviewed hash-verifying command
using non-interactive administrator access. The owner did not type that command
manually. Its retained successful output observed both dedicated profiles in
enforce mode and recorded the installed identities.

Current no-follow, bounded regular-file checks verified root/root ownership,
protected non-symlink parents, no setid bits/capabilities and:

| Input | Identity |
| --- | --- |
| `/opt/orchid/bubblewrap/0.12.0/bin/bwrap` | 97,568 bytes, 0755; SHA-256 `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0` |
| `/etc/apparmor.d/orchid-bwrap-012` | 3,223 bytes, 0644; SHA-256 `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4` |

The installer-defined receipt is
`/opt/orchid/bubblewrap/0.12.0/installation-receipt.json`. Current metadata confirms
root/root 0600; reading it as UID 1000 returns permission denied. Reading the
securityfs loaded-profile list also returns permission denied. The retained
administrator output links the exact hashes above and both enforce-mode names;
it is not represented as a fresh receipt read or global loaded-state observation.
A current complete loaded-state list/receipt read would require a separately
provided administrator observation. That limitation is distinct from the concrete
native compatibility blocker below.

A current owned child independently reported:

```text
orchid_bwrap_012//&orchid_unpriv_bwrap_012 (enforce)
CapEff=0, CapPrm=0, NoNewPrivs=1, Seccomp=2
PATH=/usr/bin:/bin
uid_map: 1000 0 1
gid_map: 1000 0 1
```

These maps describe the child namespace relative to its parent namespace, not
host-root controller execution. The host controller recorded UID 1000 and the
initial mapping `0 0 4294967295`. Owned-process exec tracing observed successful
execution at the exact private helper path. This proves current attachment of
both dedicated definitions to that child, not the complete behavioral matrix.

A narrow 2026-09-22 check of the [upstream advisory list](https://github.com/containers/bubblewrap/security/advisories),
[setup-resolution advisory](https://github.com/containers/bubblewrap/security/advisories/GHSA-pxhw-h44j-8pfx)
and [Ubuntu record](https://ubuntu.com/security/CVE-2026-87766) found no new listed
issue affecting the reviewed release. The setup issue remains fixed in 0.12.0.
The build/source provenance investigation was not reopened and no version changed.

## Repository connection

`providers.codex_launch` now defines one closed typed
`ReviewedQualificationCandidate.BUBBLEWRAP_012`; arbitrary path/hash/configuration
arguments cannot create another candidate. Its actual observer enforces UID/GID
1000, exact executable and policy bytes/modes, protected search directories,
capability absence and no fallback. Observation is not readiness permission.

Trusted native parent PATH is
`/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin`. Native probe builders, account
runtime launch validation and proposal intents use this shared policy. Account
receipt validation compares a historical launch with its own recorded PATH;
current validation additionally requires current observations. Historical indexes,
receipt hashes and expiry were not rewritten.

The pinned CLI's `sandbox` command builds its helper environment from the rendered
shell policy, rather than preserving the outer parent's PATH. The shared sandbox
builder now supplies the exact native dependency PATH for setup, then invokes
`/usr/bin/env PATH=/usr/bin:/bin` inside containment before the fixed command.
The actual child observation confirms the restricted command PATH. The permission
renderer adds read/execute access only for the exact approved helper file, not
`/opt`, the account home or another directory tree. Native startup uses creation
mask 0077; strict runtime inventory remains enforced.

New launch bindings include the policy path/hash, launch-policy digest and an
implementation digest covering the observer, environment/permission builders,
qualification machinery, startup diagnostic, contained runner and process runner.
Managed proof bindings also include the launch/qualification code. The new probe
suite is `phase2c2-reviewed-helper-v4`; previous evidence retains its original
probe interpretation but cannot authorize the current route.

The fixed maintenance qualifier accepts the reviewed enum before normal readiness.
It stops on failed positive startup, retains the actual diagnostic, and does not
proceed to denial tests or emit a successful record. It also requires an exact
child AppArmor stack, capability/no-new-privileges observations and private helper
execution evidence. Successful future records have `offline_contained_checks`
scope; model dispatch rejects that scope. The contained runner explicitly requests
it. Installation, a matching observed hash, or the maintenance enum cannot grant
model permission. Environment construction drops inherited Codex/sandbox override
variables; no child bypass flag was added. Existing generation/production routing
remains disabled.

Current offline callers reference the separate prospective
`docs/phase2c2_installed_helper_qualification.json`. **That file was not issued:**
qualification failed. Its absence fails closed. The reviewed candidate is configured
for maintenance but has not been selected for qualified offline use.

## Actual attempts and blocker

Evidence root: `/home/<USER>/.orchid-hq-20260922`.
The [checkpoint evidence index](phase2c2_installed_helper_qualification_evidence.json)
binds retained records and final implementation bytes. It is not a qualification.

- `startup-1` initially passed a simple command, but `read-2` child attachment
  exposed execution under the **old system profile**. Parent PATH alone had not
  changed the sandbox helper's command environment. These attempts are excluded
  from replacement proof; they were not intentional comparison workloads.
- `read-1` stopped before probes with `/tmp` **EDQUOT** while creating a generated
  sentinel. `/tmp` is tmpfs with user quotas; global free space was insufficient
  evidence of writable quota. The read fixture now uses an empty regular file
  whose host readability is checked. A child must still fail opening it; EDQUOT
  is not an accepted denial errno. No old data was deleted to clear quota.
- `read-2` also retained runtime mode/inventory failures. Private creation masks
  were corrected, without relaxing the inventory validator.
- An attempted `sandbox linux --help` was not a supported subcommand: it attempted
  to execute missing command `linux` under the CLI's default context and panicked.
  This ambient-context invocation is excluded from evidence. Accepted probes use
  generated HOME/CODEX_HOME and no generation turn. No credential values were
  inspected; this mistake is not claimed as an isolated qualification probe.
- After the selection correction, `read-3` recorded **28 false results out of 30**;
  startup failures were not counted as denials. Native initialization also failed
  while loading generated instruction-path masks. Runtime inventory passed with
  private creation. This failed record remains outside the current evidence path.
- `attachment-positive` used a fresh generated tree and reached the exact helper
  and child stack above. Its successful exec trace includes the private executable.
- `startup-3` traced `read(3, ...) = -1 EBADF`. `fd-compatibility` reused the retained
  upstream test helper: one file mask passed; two masks sharing descriptor 3 failed;
  two masks with distinct descriptors 3/4 passed. All targets were generated or
  namespace-local. The rejected system helper was not used for these controls.
- `native-argv-blocker` traced the **actual pinned CLI** supplying `[3,3,3]` to three
  `--ro-bind-data` operations at the private helper. Exit 1 reports:
  `Can't write data to file .../worktree/.codex/control.txt: Bad file descriptor`.
  No system-helper execution occurred in this trace. This matches the shared
  descriptor construction in the [pinned CLI source](https://github.com/openai/codex/blob/rust-v0.153.4/codex-rs/linux-sandbox/src/bwrap.rs).
- `read-4` validates the final fail-closed implementation: the first positive
  startup fails with that same diagnostic, the matrix stops, and no qualification
  record is created. Its failure record binds the final implementation identity.

The observations identify descriptor compatibility, not an AppArmor relaxation
requirement. No denial masks were removed, no descriptors were silently rewritten
by a new helper, and neither approved binary was patched or upgraded.

Three existing upstream setup tests passed with the approved helper and fresh
fixtures: proc-fd symlink escape rejection, file-as-parent rejection, and source
symlink-chain success. An additional generated `/oldroot` parent-symlink control
failed at the intended setup path while its positive directory-creation control
passed; the generated outside target remained unchanged. These limited setup
regressions do not qualify Orchid's native execution matrix.

## Validation and unrun gates

Controllers/test runners used Python **3.14.4**, reported executable
`/home/<USER>/hack/tools/python/bin/python3`, UID/GID 1000/1000. Native
commands used the explicit parent environment and generated homes, without outer
session bypass settings.

- Initial focused development run on `/var/tmp` (root ext4): **253 passed / 12
  failed in 496.64s**. Failures were in simulated candidate-proposal tests, with
  gateway timeout/missing proposal results before the expected admission/capture
  assertions, not the old Bubblewrap hash error. Fixtures use a three-second
  gateway timeout. Filesystem/timing sensitivity is a plausible explanation,
  not a demonstrated resolution. No timeout or assertion was weakened.
- After code stabilization, the expanded focused run explicitly used a fresh
  `/dev/shm` TMPDIR: **279 passed / 2 failed in 25.03s**. The two startup pipe-test
  fixtures omitted the now-required parent PATH. They were updated to the trusted
  constant; the entire startup diagnostic module then passed **14/14 in 0.16s**.
  Thus all 281 cases in that focused selection have passing final coverage across
  these runs. The earlier failed runs and filesystem distinction are retained.
- Original truth slice: **one run, 11 passed in 6.05s**, private `/dev/shm` TMPDIR
  from the outset; no retry. This is mock lifecycle evidence, not native containment.
- Python syntax and `git diff --check` passed. New tests cover closed candidate
  typing, ordinary-user requirements, exact files/policy, unsafe search paths,
  missing-helper refusal before fallback, wrong identity bindings, unchanged
  command PATH, bypass-environment exclusion, offline-only permission, historical
  interpretation and positive-startup failure stopping the matrix.

Managed native shell, filesystem-helper matrices, retirement/v2, scaffold/v1,
lifecycle/cancellation/recovery proofs and integrated contained postflight were
**not refreshed** after the early native prerequisite failed. No fresh good,
weakened or C1 candidate baseline is claimed. Historical C4 DRAFT and C1 RUNNING
fixtures were not advanced or rewritten. No C2 review/integration/DONE work ran.

The full suite was **not run**: fresh qualification and dependent proofs did not
pass. The historical complete result remains **930 passed / 157 failed / 51 setup
errors**. No skipped/xfail/deselected containment tests are presented as recovery.

## Remaining prerequisite and stop

A separately reviewed, identity-bound compatibility correction is required for
pinned native CLI descriptor handling (or another explicitly reviewed compatible
artifact). This operation did not authorize an automatic CLI upgrade or changing
the installed approved executable. Preserve all masks and positive controls;
then rerun fresh qualification, dependent managed/retirement/scaffold proofs,
good/weakened/C1 offline proofs and the full suite before selecting qualified use.
Only after that baseline is restored can the still-pending C2 integration resume.

No model/API generation, provider activation, grant/retry replenishment, host
security change, installer rerun or push occurred. Installation remains intact;
Orchid remains blocked.
