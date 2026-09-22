# Codex descriptor correction — blocked at locked dependency retrieval

**The source correction is prepared, but no corrected executable was built and
native compatibility has not been demonstrated.** The exact official release
source has inconsistent local package versions: its workspace manifest declares
`0.153.4`, while its unchanged lockfile records `0.0.0`. Cargo refuses the required
locked fetch. The same failure occurs on an unmodified copy of the official tree.
Neither manifest nor lockfile was rewritten to bypass that prerequisite.

## Starting state and preservation

Started clean on `integration/mvp-foundation` at
`5509774f215b06fcfb6defe65723856aef375044`; `5509774^{commit}` resolved to that
same full commit. Branch, HEAD, status, six-entry log, diff check and UID were
checked. All preparation and test controllers ran as UID/GID 1000/1000.

The installed-helper report and evidence index were read. The retained
`fd-compatibility/results.json`, actual `native-argv-blocker/result.json` and its
owned exec trace were reopened without modification. They still establish the
original `[3,3,3]` failure, not success for this patch. All 26 records indexed by
the previous checkpoint were rehashed successfully after this operation.

The postflight observer verified the unchanged executable and policy:

| Input | SHA-256 |
| --- | --- |
| `/opt/orchid/bubblewrap/0.12.0/bin/bwrap` | `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0` |
| `/etc/apparmor.d/orchid-bwrap-012` | `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4` |
| Active installed Codex 0.153.4 | `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da` |

The observer also checked the installed ownership, modes, trusted directories,
capability absence and version under the existing policy. No namespace workload,
new loaded-policy observation or attachment observation was performed here.
The previous attachment evidence remains historical. No launcher, active pin,
installed helper, AppArmor definition, global PATH or global toolchain changed.
Existing qualification safeguards and the restricted command PATH are untouched.

## Exact source and patch

The fresh private operation root is
`/home/<USER>/.orchid-codex-descriptor-20260922`.
It holds `source/`, the untouched archive/control tree, patch replay tree,
private toolchain and Cargo directories, logs and build manifest. No upstream
source tree or binary is added to Orchid's tracked tree.

Official source: [openai/codex tag rust-v0.153.4](https://github.com/openai/codex/tree/rust-v0.153.4).
The relevant [upstream issue](https://github.com/openai/codex/issues/43929)
describes failure with multiple denied regular files; it was read as context,
not used as substitute execution evidence.

| Identity | Value |
| --- | --- |
| Annotated tag object | `042fb41b7c813ac7999105e886b2b7aa715b5081` |
| Source commit | `3d2ee51ca2d5db578f328aa75e20aa22c0197c9a` |
| Source tree | `c527c7a5f5f199231dc0d819264e9e2180eb126a` |
| Original source archive SHA-256 | `ecddb1380c470eb3268301817e4566e07c6035df7f4064f08a064fee2b96a953` |
| Unchanged Cargo.lock SHA-256 | `3494b8a78d0f643556a83a9cc184e912bcab9f4c5640288952f4223452ba5dc8` |
| Descriptor patch SHA-256 | `3cf353d076b5a8e55f44128947e4ec2b635dbc37404b2add57dc6c28859b3e35` |

The official HTTPS Git clone and GitHub ref/commit APIs agreed. `git fsck --full`
passed. The annotated tag has no signature, and GitHub reports the commit as
unsigned: this is transport/source-identity verification, not a signature or
release-binary reproducibility claim. The original `bwrap.rs` bytes exactly match
the source retained during the prior investigation.

The [retained patch](../tools/patches/codex-0.153.4-owned-mask-descriptors.patch)
changes only `linux-sandbox/src/bwrap.rs` and adds its sibling descriptor test
module. The production change replaces the shared `preserved_files[0]` lookup
with a new `File::open("/dev/null")?`, obtains its descriptor, and pushes that
File into `preserved_files` for each consuming operation. Mask arguments, order,
targets and permission-setting callers are unchanged. Existing single-mask
`preserved_files.len() == 1` assertions remain valid and were not changed.

The helper allocates before appending a consuming argument. Failure propagates
through the existing `Result` chain; the full builder does not return an executable
partial policy. Owned files use the existing RAII lifetime. The existing launcher
passes those files to `make_files_inheritable` at exec; the existing Bubblewrap
consumption and inner-command boundary remain unchanged. There is no descriptor
rewriting layer or mask removal. Native descriptor cleanup still needs execution
verification with a successfully built artifact.

Seven Rust test cases were added against the real builder/helpers: zero, one,
two, three and 64 denied-file masks; mixed denied, missing and existing synthetic
file masks with a preexisting retained File; and a disposable subprocess checking
drop/EBADF and allocation exhaustion. They check descriptor uniqueness, retained
ownership, open empty files, permissions and target order. Only the subprocess
lowers its descriptor limit. **These tests were not compiled or run.**

Rustfmt 1.95.0 parsed/formatted the two changed Rust files. It reported that the
repository's `imports_granularity` option requires nightly; no nightly toolchain
was substituted. Formatting was scoped to the patch rather than invoking the
upstream repository-wide formatter, which also formats unrelated languages and
requires additional tools. A second pristine local checkout accepted the retained
patch through `git apply --check` and `git apply`; both resulting file hashes
matched the first source copy exactly.

## Toolchain, storage and exact failed stage

The pinned `rust-toolchain.toml` specifies Rust 1.95.0. No existing Rust toolchain
was found. The official versioned distribution manifest and its SHA-256 file were
retained from `static.rust-lang.org`; the manifest hash matched. Official rustc,
Cargo, GNU standard-library and rustfmt component archives were downloaded and
verified against that manifest's component hashes before their packaged install
scripts ran with the private prefix and `--disable-ldconfig`.

The resulting compiler reports `rustc 1.95.0 (59807616e 2026-04-14)`, host
`x86_64-unknown-linux-gnu`, LLVM 22.1.2. No remote bootstrap text was executed.
Checksum verification used the official HTTPS distribution service; no separate
signature verification is claimed. Clippy and rust-src were not provisioned before
the dependency gate failed. Component URLs/hashes and installer logs are retained.

The private disk-backed location is on ext4 `/dev/sda2`, initially reporting
364 GiB available. Creating and populating the private source, archives and
toolchain demonstrated write availability there. Build `TMPDIR` is the private
disk-backed `tmp/`, not the known quota-constrained `/tmp`. No historical files
or unrelated caches were deleted. Cargo parallelism is fixed at two, with private
HOME, CARGO_HOME and CARGO_TARGET_DIR. Its explicit environment contains no
provider/cloud credentials, inherited agent sockets, Rust overrides or Codex
session settings. This filtering is not an OS sandbox guarantee.

The proposed target is `x86_64-unknown-linux-gnu`: no musl C compiler was found.
It would materially differ from the installed musl release. The inspected targets
are `codex-linux-sandbox` in package `codex-linux-sandbox`, and `codex` in package
`codex-cli`, with package defaults and no `--all-features`. Planned release builds
retain the upstream release profile, including thin LTO and four codegen units.

The actual dependency command, from `source/codex-rs`, was:

```text
cargo fetch --locked --target x86_64-unknown-linux-gnu
```

It retrieved registry metadata and pinned Git inputs, then exited **101**:

```text
error: cannot update the lock file .../codex-rs/Cargo.lock because --locked was passed to prevent this
```

Inspection identifies **143 local workspace packages** inheriting version
`0.153.4` while their lock entries say `0.0.0`, including codex-cli, codex-core,
codex-protocol and codex-linux-sandbox. The untouched official archive was then
tested with `cargo fetch --locked --offline --target x86_64-unknown-linux-gnu`;
it produced the same error and exit **101**. This independently excludes the
descriptor patch as the cause. It does not prove there are no additional resolver
or compile problems beyond this known inconsistency.

No `cargo update`, unlocked fetch, registry replacement, checksum bypass,
manifest version downgrade, lockfile normalization or package installation ran.
The original lockfile hash remains exact. Compilation did not start because the
required locked retrieval did not complete. Consequently there are **no staged
executable bytes/hash, ELF/interpreter/dependency observations, helper test
results or actual native compatibility results**. The build manifest records
those fields as unavailable rather than inventing an artifact identity.

## Reproduction utility and Orchid validation

[Preparation utility](../tools/prepare_codex_descriptor_candidate.py) verifies
the exact source commit, unchanged lockfile, patch hash and permitted changed-file
hashes. It can apply the patch to pristine source, inspect local package-version
mismatches, or perform a locked fetch only after a consistent-input check. It
requires ordinary UID/GID 1000 and constructs its own build environment. It never
installs or selects a CLI and provides no runtime readiness override.

For an already retrieved pristine official checkout and private operation root:

```text
python tools/prepare_codex_descriptor_candidate.py SOURCE BUILD_ROOT --action apply
python tools/prepare_codex_descriptor_candidate.py SOURCE BUILD_ROOT
```

`--action fetch` intentionally refuses this currently inconsistent release input.
Any later reviewed metadata correction must update the pinned preparation inputs
explicitly; this utility will not silently accept a changed lockfile.

Tests used Python 3.14.4 at
`/home/<USER>/hack/tools/python/bin/python3`, UID/GID 1000/1000.
Each suite used a declared fresh private `/dev/shm` tmpfs directory from the start;
neither suite was retried or moved after failure. Large build inputs remain on
disk. Exact invocation environments and logs are retained.

- `PYTHONPATH=src:. python -m pytest -q tests/providers/test_codex_descriptor_preparation.py`:
  **5 passed in 0.16s**.
- Original independent `tests/supervisor/test_truth_slice.py`: **one run,
  11 passed in 5.91s**. These are generated mock lifecycle fixtures, not native
  compatibility or containment evidence.
- Patch replay, historical-record hashes, installed identities, Python syntax and
  `git diff --check` passed.
- Rust tests, native shell/filesystem-helper probes and the full Orchid suite
  were not run after the dependency prerequisite failed. Prior multi-run focused
  coverage is not counted as a new single-run result.

The [evidence index](phase2c2_codex_descriptor_compatibility_evidence.json) binds
retained preparation, toolchain, source and failure records. It is not a
qualification record or permission to execute a staged candidate.

## Evidence levels and remaining prerequisite

| Stage | Result |
| --- | --- |
| Minimal source ownership correction | Implemented; exact patch replayed |
| Rust tests | Added, not compiled/run |
| Staged actual CLI executable | Not built; locked fetch blocked |
| Native shell compatibility | Not exercised |
| Native filesystem-helper compatibility | Not exercised |
| Full Orchid containment qualification | Not issued |
| Active runtime selection | Unchanged |
| Real inference / allowance changes | None |

The next prerequisite is an explicitly reviewed reconciliation of the official
release's manifest/lock metadata under the unchanged-input constraint. Silently
changing either the source version or lockfile is outside this checkpoint. Once
consistent inputs are authorized, complete locked retrieval, offline focused Rust
tests and release builds, then prove shell and filesystem-helper compatibility
using the resulting exact artifact and existing builders. Full requalification
and any runtime selection remain separate later gates.

The local patch creates a small maintenance obligation: retain its source/patch/
build identities and regression tests until a verified upstream release contains
the ownership fix. Such a release must replace this local patch through review,
fresh compatibility checks and full qualification; a matching printed version
alone is insufficient. No upstream issue/PR was submitted.

No sudo, host package/security change, model/API invocation, grant/retry/reset,
historical candidate repair, supervisor-to-DONE implementation or push occurred.
This checkpoint stops at the exact dependency failure.

Subsequent explicitly authorized work is recorded in the
[workspace lock reconciliation and staged CLI build report](PHASE2C2_CODEX_LOCK_RECONCILIATION_BUILD_REPORT.md).
That later operation does not change this checkpoint's original blocked outcome.
