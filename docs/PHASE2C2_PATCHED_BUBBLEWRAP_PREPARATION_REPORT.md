# Phase 2C2 — verified patched source; executable build blocked

**Official Bubblewrap v0.12.0 source is acquired, signature-verified and inspected.
No replacement executable was built or activated.** Four required build packages
are absent: `meson`, `ninja-build`, `libcap-dev`, `libselinux1-dev`. The preparation
utility fails before invoking Meson and records `artifact: null`. This is a new
build prerequisite, not another investigation of the rejected Ubuntu helper.

Starting branch `integration/mvp-foundation`, HEAD
`92d57f8897e67dd0ad165129f936116daa79fd7f`, clean tree, six-entry log and diff check
verified. STOP_ALL, selected-operation preparation, all active runtime policy and
qualification files remain unchanged. No full-suite rerun or historical fixture
inventory was performed. Only the relevant retained Ubuntu provenance/changelog
records were reopened.

## Selected source and provenance

Fresh signed InRelease and main/universe amd64 package indexes were retrieved for
the existing Ubuntu Resolute, updates, security and backports suites. Each
InRelease verified against the existing Ubuntu archive keyring; each compressed
index matched its signed SHA-256 and size. Base offers `0.11.1-1`, updates/security
still offer `0.11.1-1ubuntu0.3`, and backports has no Bubblewrap entry. No corrected
package was found. Nothing was written to apt's lists or package database.

The requested upstream fallback is therefore selected, with no floating release:

| Identity | Exact value |
| --- | --- |
| Upstream release | `v0.12.0` |
| Release publication | 2026-08-26 10:11:18 UTC |
| Annotated tag object | `014a04330642e5c870418beb621532cb896e0002` |
| Commit | `2a76602a8c71f36c1527cf9fc3417d9149822e0c` |
| Source artifact | `bubblewrap-0.12.0.tar.xz`, 126,452 bytes |
| Source SHA-256 | `9760d007363e3abba7c747489910f9f82d9fca53ba3bd3282e396fa3c97a3314` |
| Signer | Alexander Larsson, `alexl@redhat.com` |
| OpenPGP fingerprint | `252C6FEA78A69D3BC0AD458A616C5BDC0C29AB04` |

The release asset was retrieved from the official GitHub release through its
asset API. Its SHA-256 matches the release API digest. That checksum alone is not
the authenticity claim: the annotated tag signature was verified locally with
GPG in a private isolated keyring, then **all 56 archive file/link members** were
matched to the signed commit's Git objects. License symlinks were compared by
link target, not by dereferencing them. The reviewed complete member map has its
own pinned SHA-256 in the utility.

The upstream release page identifies this as a verified tag by `alexlarsson`;
the key was obtained from that maintainer's GitHub public-key endpoint, which
associates it with the verified `alexl@redhat.com` email. Trust in that identity
binding rests on the official project's GitHub HTTPS release/account information.
GPG reports a valid signature but undefined Web-of-Trust owner trust; no independent
organizational key certification is claimed. The release exposes a tarball and
checksum, not a detached tarball signature or an advertised attestation asset.
The signed-tree comparison is the additional provenance mechanism actually used.
No global keyring or package trust configuration was modified.

Primary sources were retrieved on **2026-09-21 UTC**, separately from their
publication dates. Per-file retrieval times and page snapshots are retained:

- [Ubuntu regression notice](https://ubuntu.com/security/notices/USN-8779-2),
  published September 17: the distribution fix was reverted.
- [Ubuntu CVE record](https://ubuntu.com/security/CVE-2026-87766), published
  September 9, page update September 16: Resolute still listed vulnerable.
- [Upstream advisory](https://github.com/containers/bubblewrap/security/advisories/GHSA-pxhw-h44j-8pfx),
  published August 26: affected versions below 0.12.0, fixed in 0.12.0.
- [Official releases](https://github.com/containers/bubblewrap/releases) and the
  exact [v0.12.0 release](https://github.com/containers/bubblewrap/releases/tag/v0.12.0).

The current upstream advisory list contains no newer warning affecting this
selection. The older ptrace advisory concerns setuid builds, which this release
removes. This is a dated source review, not a guarantee against future advisories.

## Fix and reproducible build preparation

In the exact signed source, `bubblewrap.c:openat_in_root` calls `safe_openat`.
`ensure_newroot_parents_at` resolves each parent within `/newroot`;
`ensure_node_at` uses descriptor-relative creation with `O_NOFOLLOW`.
`safe_openat.c` uses `openat2` with `RESOLVE_IN_ROOT | RESOLVE_NO_MAGICLINKS`.
The actual Meson executable target includes `safe_openat.c`.

The selected configuration is release/native x86-64, SELinux support enabled,
`assume_kernel=5.6.0`, empty build/install rpaths, tests/man/completions disabled,
`--wrap-mode=nodownload`, and Ninja `-j2 bwrap`. Assuming Linux 5.6 or later
compiles out the old-kernel resolver fallback; that fallback returns `ENOSYS` if
reached. The host reports Linux `7.0.0-30-generic`; actual `openat2` availability
under the intended policies remains a later qualification check. Setup failures
remain fatal. `--not-a-security-boundary` is never used, and the source default
is false. No upstream source was patched or setuid support restored.

Installed tools observed: GCC 15.2.0 (Ubuntu 15.2.0-16ubuntu1), GNU ld/readelf
2.46, pkg-config 2.5.1, Python 3.14.4, libc6-dev 2.43-2ubuntu2.4 and Linux headers
7.0.0-31.31. Meson must satisfy the source's >=0.49.0 requirement. Mandatory libcap
headers/pkg-config metadata are missing; libselinux >=2.1.9 development metadata
is also missing for the explicitly enabled SELinux configuration. Keeping that
support avoids silently dropping a feature of the distribution build.

The [preparation utility](../tools/prepare_bubblewrap.py) takes only local retained
inputs and a fresh output directory. It pins the archive, tag, signer key and
member-map bytes, requires the maintainer signature, checks every source member,
rejects unsafe/reused/substituted directories, and records all commands. Child
processes receive a fixed environment with private HOME/TMPDIR/GNUPGHOME,
`PATH=/usr/bin:/bin`, no inherited provider/cloud/SSH/loader/compiler variables,
and subprocess umask 0077. It offers no install, download, test or arbitrary
command option. Environment filtering is **not** an OS isolation boundary; this
is the authorized preparation of the specifically reviewed source.

Actual invocation, retained outside Orchid and all worker source roots:

```text
python tools/prepare_bubblewrap.py \
  /home/<USER>/.orchid-bwrap-preparation-20260921 \
  /home/<USER>/.orchid-bwrap-preparation-20260921/prepared-final
```

Result: source/signature verification succeeded; build blocked on the four
packages above. `prepared-final/manifest.json` records four commands: key import,
tag verification, and two dependency queries. No Meson/Ninja invocation occurred.
The final utility was replayed in this fresh output after its CLI tests passed;
the earlier blocked preparation output is also retained.
A future retry must use a **new** output directory, after explicit owner-managed
provisioning of the missing prerequisites. The utility never installs them.

Private evidence root (0700):
`/home/<USER>/.orchid-bwrap-preparation-20260921`.
Source archive and extracted reviewed source are retained there. The
[evidence manifest](phase2c2_patched_bubblewrap_preparation_evidence.json) references
inputs, signed archive checks, source review, host facts, the blocked build and
actual tests. No binary/archive/build tree is committed to Git.

**Executable path/hash, ELF interpreter and dynamic dependencies: not available,
because no executable was built.** Expected output after a successful future run
is `<fresh-output>/stage/bwrap`. The utility statically checks ELF64 x86-64,
`/lib64/ld-linux-x86-64.so.2`, declared `libcap.so.2`, `libselinux.so.1`, `libc.so.6`,
absence of rpath/file capabilities/setuid, and staged-byte consistency. It records
size, ownership, permissions and SHA-256 before marking an artifact prepared.
These are planned acceptance checks, not observations of a nonexistent binary.
No `ldd`, replacement `--version`/`--help`, sandbox test or workload was run.

## One recommended deployment route — separate future approval

Use an **Orchid-scoped, root-owned installation** at:

```text
/opt/orchid/bubblewrap/0.12.0/bin/bwrap
```

No compatible corrected Ubuntu package is currently available. This route avoids
replacing a package-owned executable or changing ordinary applications' helper.
The existing `/opt` is root:root 0755; `/opt/orchid` is absent. Every newly created
parent and the executable must be root:root, not group/other writable; final
parents and binary 0755, no symlinks, setuid or file capabilities. Worker/controller
UID 1000 cannot modify this installation. The current user-owned preparation tree
is not an approved runtime installation location.

The future exact parent PATH would be
`/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin`, set only by trusted Orchid
composition. **It is not selected now.** Orchid's observer currently accepts only
`/usr/bin:/bin` and `/usr/bin/bwrap` with the historical hash. It must later be
changed narrowly to the exact approved new location/hash and fresh evidence;
missing or substituted private helper must fail closed before Codex can fall back.
No generic PATH override or accept-current-hash option is proposed.

The inspected official Codex 0.153.4 source is tag
`rust-v0.153.4`, commit `3d2ee51ca2d5db578f328aa75e20aa22c0197c9a`:
`codex-rs/sandboxing/src/bwrap.rs` selects the first canonical PATH helper outside
the worktree; `linux-sandbox/src/launcher.rs` probes `--help` for `--as-pid-1` and
`--perms`, then executes that system helper. If unsuitable/missing, Codex can fall
back to its bundle, so Orchid's guard and actual execution observations are
essential. `exec-server/src/fs_sandbox.rs` preserves parent PATH in its filesystem
helper allowlist and uses the native Linux sandbox route. Thus shell and filesystem
helpers are expected to select the private path with the reviewed parent PATH,
but both require later native confirmation. Source inspection is not a new
binary/source reproducible-build attestation. The installed native Codex digest
still matches the existing pin
`56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`.

AppArmor is enabled; both `apparmor_restrict_unprivileged_userns` and
`apparmor_restrict_unprivileged_unconfined` are 1. Unprivileged user namespaces
are enabled, with a nonzero namespace limit. The disk profile
`/etc/apparmor.d/bwrap-userns-restrict` attaches specifically to `/usr/bin/bwrap`.
It permits setup and stacks a child profile that denies capabilities. Moving a
binary to `/opt` does not inherit that attachment. Reading loaded profiles was
denied: **loaded state is unknown**, not inferred from the disk file.

The [proposed profile](phase2c2_orchid_bwrap_012.apparmor) preserves the existing
rule bodies and child capability denial, with a fixed private attachment and
separate `orchid_bwrap_012` / `orchid_unpriv_bwrap_012` names and local includes.
It is not installed or loaded. It was compiled statically with the installed
parser using `--skip-kernel-load --skip-cache --config-file /dev/null`; output went
only to the private evidence root. Syntax acceptance is not LSM compatibility
qualification. No global restriction or existing system profile is weakened.

The immediate owner action is to provision **only the four missing build
packages through the existing trusted Ubuntu sources**, or provide them through
the owner's normal managed build environment. No such installation is authorized
or performed by this checkpoint. After a successful fresh build, its exact binary
hash must be reviewed before approving installation at the path above and the
profile change. A deployment approval cannot name a final executable hash yet.
The [deployment instructions](PHASE2C2_PATCHED_BUBBLEWRAP_DEPLOYMENT_PLAN.md) make
that prerequisite explicit and contain the bounded future installation steps.

## Maintenance, rollback and later qualification

The private upstream binary needs an explicit maintainer: review upstream
advisories/fixed releases and Ubuntu's actual patch status before each update;
repeat signature/source review, build, exact-byte selection and qualification.
The private PATH entry would shadow future system fixes for Orchid only. No dpkg
version competes with Ubuntu, no package hold is needed, and unattended security
updates stay enabled. Once Ubuntu supplies a reviewed compatible fix, deliberately
return Orchid's reviewed path/PATH to the package-managed helper only after its
new provenance and qualification pass; then retire the private binary/profile.

Rollback of activation means disabling the contained route and withdrawing the
new identity/qualification. It must leave Orchid blocked, never authorize the
known-vulnerable system helper through fallback or historical receipts.

Pending after separately approved deployment: actual helper selection through
ordinary and managed native shell/filesystem paths; setup path-resolution security
regressions; source/scratch positives and protected/fake-auth/authority/sibling,
network/socket/environment denials; native inventory/retirement v2 and scaffold
v1; managed completion/cancellation/timeout, lifetime and UMask 0077; contained
required checks, good/weakened independent acceptance and postflight; refreshed
C1 and all affected code-bound proofs; affected runtime regressions and the full
suite. Existing matrices and normal expiry apply. Old receipts keep their original
identities and cannot be repointed to new bytes. No supervisor-to-DONE work is
included in this operation.

## Actual checks and unchanged state

Preparation unit tests use generated files and fake tool runners. They exercise
hash/signature/provenance rejection, host/artifact architecture and dependency
checks, root reuse/substitution, build failure, staged-byte replacement, command
and environment constraints, and rejection of network/install/workload CLI
options. They do not establish native containment.

Preparation tests: **28 passed in 0.26 seconds**. The first independent original
truth-slice attempt was interrupted after **4 passed / 1 failed in 447.09 seconds**.
The PAUSE/RESUME test exceeded its 10-second thread-join deadline; the process was
observed in filesystem journal waits. Its still-running thread subsequently
reported a missing database during teardown. This is not a Bubblewrap launch
failure. An earlier Git verification also hit a default `/tmp` quota error.
The unchanged truth module was retried with a private generated-data TMPDIR under
`/dev/shm`; both logs and the retry result are retained. No test logic or timeout
was changed. The final independent retry passed **11 tests in 6.07 seconds**. Its temporary
fixtures were removed after the run; logs and context remain retained.

The full suite was not run: the latest complete gate remains **930 passed / 157 failed /
51 setup errors**. No existing host-dependent tests were skipped, xfailed, changed
or relabeled as passed. Static AppArmor compilation passed without kernel loading.
`git diff --check` passed.

The system executable still hashes to
`523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6`.
Orchid's selected hash remains
`0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0`;
its PATH and active qualification are unchanged. No rejected or replacement helper
was executed. No package, host-policy, authentication or historical-fixture change,
model/API generation, new grant or allowance reset occurred. Containment remains
unavailable; the prepared source and concrete plan do not constitute deployment.
