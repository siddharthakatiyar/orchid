# Reviewed workspace lock reconciliation and staged CLI build

**The workspace correction, seven Rust tests, standalone helper and complete CLI
build passed. Actual shell and filesystem-helper execution demonstrates the
descriptor ownership correction. Shell compatibility remains partial because
configured TMPDIR writes receive `EACCES` under the unchanged permission policy.**

This is a local patched GNU build, not a reproduction of the installed official
musl executable or a full Orchid containment qualification. No qualification was issued.

## Starting state and preserved inputs

Started clean on `integration/mvp-foundation` at
`e21cde5d5251250a7e0a17467c97f673568ca062`; `e21cde5^{commit}` resolved to the
same commit. Branch, HEAD, status, recent log, diff check and ordinary UID 1000
were verified. The previous [blocked report](PHASE2C2_CODEX_DESCRIPTOR_COMPATIBILITY_REPORT.md)
retains its original outcome.

The operation reused `/home/<USER>/.orchid-codex-descriptor-20260922`.
The fresh official checkout is `build-source-locked/`; new evidence lives in
`lock-reconciliation/`. All 28 records indexed by the previous checkpoint were
rehash-verified unchanged, including the original archive, manifest, failed
fetch logs and original-source/control evidence. No previous source tree or
failed result was repurposed as a successful result.
The untouched control tree's 6,944 regular files also match the original archive,
with no extra paths. The original patched checkout retains its original lock and
exact two descriptor-patch postimages, with no other source changes.

| Input | Identity |
| --- | --- |
| Official source commit | `3d2ee51ca2d5db578f328aa75e20aa22c0197c9a` |
| Original Cargo.lock SHA-256 | `3494b8a78d0f643556a83a9cc184e912bcab9f4c5640288952f4223452ba5dc8` |
| Unchanged descriptor/test patch SHA-256 | `3cf353d076b5a8e55f44128947e4ec2b635dbc37404b2add57dc6c28859b3e35` |
| Corrected local Cargo.lock SHA-256 | `a2cb91dfb2e8112bc81d05158fa00b9698e2df8cc1ae0547b5dc5606a44904d3` |
| Workspace metadata patch SHA-256 | `edda8584dd922a3a9b6ac307f9a9b766dd457525f98fe7692738552fcb35b6e8` |
| Semantic comparison record SHA-256 | `391eebdb2c531de38126c05b79fde3d00900444b394e658a3e6c1a7dcf040ffb` |

## Exact Cargo correction and comparison

In the fresh `codex-rs` checkout, the private Cargo ran:

```text
cargo update --workspace --offline
```

It exited **0**. Online reconciliation was unnecessary. Every Cargo.toml stayed
unchanged, including workspace version `0.153.4`.

Actual Cargo metadata identifies **149** affected local packages. The previous
143 count covered explicit workspace entries and missed six implicit members:
`codex-windows-sandbox`, `core_test_support`, `codex-chatgpt`, `app_test_support`,
`codex-message-history`, and `mcp_test_support`. Each approved identity is linked
to its local manifest path, manifest hash, inherited version and local dependency
closure; neither package-name prefixes nor absence of a source field authorize
a change.

Cargo changed exactly 149 local version lines from `0.0.0` to the existing
manifest version `0.153.4`. This particular lock needed no textual dependency
reference changes. The [reviewable metadata patch](../tools/patches/codex-0.153.4-workspace-lock.patch)
is separate from the runtime descriptor patch. The original-context raw diff and
complete corrected Cargo.lock are also retained outside Git.

The [semantic comparison](../tools/patches/codex-0.153.4-workspace-lock-comparison.json)
accepted all 1,381 package records after applying only the explicit local identity
mapping. All **1,232 external packages**—1,218 registry and 14 Git records—have
identical identities, versions, sources, checksums and pinned Git revisions.
No external packages were added or removed. All **6,626 dependency edges** agree
after mapping, as does unrelated lock metadata. Both normalized graph hashes are
`25eb6ecc30d50c91bd7b09070f7ac1bdaf3f1614f9c26130588ba244b6faffed`.

The comparison resolves qualified and unqualified lock references against the
existing lock package table; it is not a Rust dependency resolver. Applying the
unchanged descriptor patch afterward preserved the corrected lock and every
manifest byte.

## Preparation gate and Python checks

The [preparation utility](../tools/prepare_codex_descriptor_candidate.py) now
accepts the explicit progression from original official input through reviewed
workspace correction to descriptor-patched build input. It verifies the official
commit and original Git lock blob, exact current lock hash, retained comparison
hash, actual local manifests and semantic comparison, and exact permitted source
postimages. Arbitrary lock edits, manifest/build configuration changes and
unrelated source changes fail before fetch or compilation. Reconciliation and
patch application are deterministic when repeated.

Focused preparation tests: **21 passed in 0.84s**. Coverage includes external
version/checksum/Git drift, external additions/removals, graph changes, matching
external names, unrelated source-less packages, independently versioned and
renamed local dependencies, wrong source/original lock, missing comparison,
idempotence and later lock mutation.

The original truth slice ran **once: 11 passed in 6.00s**, with its declared
private `/dev/shm` temporary root and Python 3.14.4. This is generated lifecycle
fixture coverage, not native containment evidence. The full containment-dependent
Orchid suite was not run.

Four added maintenance-probe unit checks passed in 0.12s: distinct/reused
descriptor trace parsing, rejection of the system-helper fallback, and preservation
of baseline permissions when adding the four probe restrictions. Their first run
exposed a missing generated runtime-path file in the test fixture (three passed,
one failed); creating that fixture fixed it. Both logs are retained. These tests
do not substitute for actual native execution.

## Locked retrieval and frozen Rust compilation

The private Rust 1.95.0 toolchain, Cargo home, disk-backed target directory and
TMPDIR were reused. Every invocation had an explicit environment without account,
provider or cloud credentials. Compilation used at most two jobs, package defaults,
the GNU target and the unchanged upstream release configuration (thin LTO and
four codegen units). No feature or security setting was disabled.

```text
cargo fetch --locked --target x86_64-unknown-linux-gnu
cargo build --frozen --release --target x86_64-unknown-linux-gnu \
  -p codex-linux-sandbox --bin codex-linux-sandbox -j2
just test --frozen --release --target x86_64-unknown-linux-gnu \
  -p codex-linux-sandbox --lib --test-threads 2 --retries 0 \
  -E 'test(bwrap::descriptor_tests::)'
cargo build --frozen --release --target x86_64-unknown-linux-gnu \
  -p codex-cli --bin codex -j2
```

Locked fetch exited **0**, preserving corrected lock bytes. The standalone helper
release build exited **0** in 7m52s. The repository's `just test` recipe ran
`cargo nextest` with frozen release inputs: **all seven descriptor tests passed**
in 0.087s after 17m33s compilation. The filter selected the exact added descriptor
module; 110 existing unrelated cases were outside that filter. No retry occurred.

The tests retain zero/one/two/three/64-file cases, mixed denied and synthetic masks
with an existing retained file, and disposable-process drop/allocation-failure
checks. No test patch revision or source workaround was needed. The original
descriptor patch remains byte-identical.

The actual complete CLI release build also exited **0**, in **48m10s**. The only
reported compiler warnings were an unused `mut` in upstream app-server code and
two unused imports in upstream cloud-tasks code; no unrelated fixes were applied.
The source gate passed again after compilation, and the corrected lock remained
byte-identical after fetch, tests and both builds.

Private `just` 1.51.0 (the source CI version) and `cargo-nextest` 0.9.146 were
retrieved from their exact official release assets and checksum-verified. Their
versions, release metadata and archive digests are retained. No global tools or
second Rust toolchain were installed.

The pinned `v8` 150.4.0 build script can fetch independently of Cargo. Its source
and Codex's pinned asset setup were inspected before allowing that input. The
exact official Codex `rusty-v8-v150.4.0` GNU pointer-compression/sandbox release
archive and binding were downloaded and verified against the published checksum
manifest. Explicit `RUSTY_V8_ARCHIVE` and `RUSTY_V8_SRC_BINDING_PATH` select those
local files during compilation; no uncontrolled downloader fallback was enabled.

| V8 build asset | SHA-256 |
| --- | --- |
| GNU archive | `a35c75d1f26e6a983885a45b33490a4ebe54f05050568b32b89cfb421b30b583` |
| Matching Rust binding | `7727826ae479bdb645e807239fb12d1f8e2e23de7a6cf16f5ee592690d1d8506` |

## Complete CLI and native compatibility

The completed CLI was copied byte-for-byte to:

```text
/home/<USER>/.orchid-codex-descriptor-20260922/staged/bin/codex
```

It is a private mode-0700 regular file, **1,254,630,232 bytes**, SHA-256
`b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1`.
The build manifest at `lock-reconciliation/staged-build-manifest.json` has SHA-256
`ce5f5e2189bb75d3cf7bca92d75893e326a85c397f6605c9c907fbfe1559818f` and binds
the source, both locks, metadata comparison/patch, unchanged descriptor/test patch,
private compiler, target, default features, V8 assets and exact build invocation.

Static `readelf -h -l -d` reports an x86-64 ELF64 position-independent executable
with interpreter `/lib64/ld-linux-x86-64.so.2`. Its NEEDED entries are
`liblzma.so.5`, `libssl.so.3`, `libcrypto.so.3`, `libgcc_s.so.1`, `libm.so.6`,
`libc.so.6`, and `ld-linux-x86-64.so.2`; no RPATH/RUNPATH was reported.
No `ldd` was used. The unmodified release profile retains line-table debug
information and `strip = false`, explaining the substantial local artifact size.
This GNU/dynamic build materially differs from the active official musl release.

An explicit generated-home `--version` invocation exited 0 with
`codex-cli 0.153.4`. Its private runtime inventory passed. That printed base
version does not identify this artifact as an untouched official release.

### Maintenance-only execution boundary

The [descriptor probe](../tools/probe_codex_descriptor_candidate.py) accepts only
the fixed staged path, executable hash and build-manifest hash. It checks ordinary
UID/GID, ownership, link count, mode and path safety. The existing
[scaffold](../tools/probe_candidate_scaffolds.py) and
[filesystem-helper](../tools/probe_native_filesystem.py) tools received an optional
fixed-candidate input; normal executable pins and production readiness gates were
not changed. Only the exact staged executable received an additional read grant.

All native workloads used the existing managed lifetime boundary and generated
private HOME/CODEX_HOME directories. The managed runner retained its required
outer PATH `/usr/bin:/bin`; an explicit `/usr/bin/env PATH=...` inside the recorded
owned command selected the reviewed native setup PATH
`/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin`. The shared sandbox builder restored
contained-command PATH `/usr/bin:/bin`. Private parent temporary directories were
outside invocation scratch. No build-directory grant, mask removal, policy
relaxation or direct construction of corrected Bubblewrap arguments occurred.

Owned `strace` exec records capture the staged CLI's actual private Bubblewrap
boundary. No system-helper fallback was accepted. These are observations of the
native builder, not synthetic argv presented as execution evidence.

### Shell descriptor results and retained failure

Each case reached the final contained command, read the generated source, wrote
and read a file at the explicitly permitted **scratch root**, and observed actual
protected-file denial. The retained shape includes `.env`, `.codex/control.txt`,
and `.env` under 63 nested directories.

| Case | Actual consuming descriptors | Protected regular-file reads |
| --- | --- | --- |
| Zero masks | None | Positive source/scratch-root controls passed |
| Two masks | `[3,4]` | Both denied with errno 13 (`EACCES`) |
| Three masks | `[3,4,5]` | All three denied with `EACCES` |
| Retained three-mask shape | `[3,4,5]` | All three denied with `EACCES` |

All four cases observed attachment
`orchid_bwrap_012//&orchid_unpriv_bwrap_012 (enforce)`, zero effective/permitted
capabilities, `NoNewPrivs=1`, `Seccomp=2`, restricted command PATH and **no open
descriptors above standard input/output/error**. Actual namespace UID/GID maps
are retained without treating inner namespace IDs as host privilege.

However, the additional configured-TMPDIR write check failed with `EACCES` in
every case. The child deliberately exited **1** after recording all results;
these jobs are recorded as failed, not converted into successful shell probes.
`native-shell/coverage-analysis.json` separates the verified descriptor checks
from the failed overall shell result and binds the original captures and managed
receipts.

Preparation diagnostics are also retained. One attempt was rejected before launch
because the probe supplied the native setup PATH as the manager's outer PATH;
the tool wrapper was corrected without changing the manager. Two initial native
zero-mask attempts stopped at the TMPDIR failure, including one with a separate
parent TMPDIR. Coverage then retained that failing check while also exercising the
existing scratch-root positive and every requested mask case.

The controller initially attempted to publish a second result at an existing
evidence path. Exclusive publication correctly rejected it. Original captures
were preserved, and their analysis was written separately. The tool now publishes
checks separately; one additional retained-shape run verified that correction
and again recorded successful descriptor checks plus the same TMPDIR failure.
No failed observation was overwritten or omitted.

### Synthetic masks, scaffolds and filesystem helper

Both existing scaffold-command runs passed. Each used the unchanged scaffold
policy plus two explicit denied regular files and two missing read-only file
targets. The native boundary used **`[3,4,5,6]`**. Both regular reads returned
`EACCES`; both synthetic files were readable and empty, and writes returned
`EROFS`. No setup descriptor reached either final command. Each run retained
24 scaffold denial checks and a successful native apply-patch control.
Source inventory passed after synthetic-target cleanup.

The fixed local exec-server initialized, processed **17 filesystem operations**,
and exited **0** after stdin EOF:

- Three positive operations passed: source-file write, scratch-directory creation
  and removal.
- Twelve existing `.git`/`.agents`/`.codex` scaffold operations were denied with
  their recorded filesystem errors.
- Two protected regular-file reads were denied with `Permission denied`.

The trace contains 17 filesystem-helper Bubblewrap executions, each with distinct
mask descriptors `[3,4,5,6]`. Existing directory/type errors are reported as
scaffold semantics; regular-file denial is independently established by `EACCES`
and the two read responses. The runtime inventory and bounded authority artifact
scan reported no findings. There was no generation prompt, `turn/start`, resume,
real-account smoke, model call or provider dispatch.

All **10 started owned jobs** have verified managed terminal/teardown receipts:
three successful scaffold/filesystem jobs and seven failed shell diagnostic/check
jobs. The pre-launch PATH rejection created no native workload. No full Orchid
containment qualification or restored full-suite baseline is claimed.

## Remaining concrete blocker

The existing profile denies the special path `:tmpdir` while setting the contained
shell's `TMPDIR` to `scratch/.../tmp`. The pinned native implementation resolves
that special path from the current `TMPDIR` environment. Actual exec traces show
`--perms 000 --tmpfs <scratch/.../tmp>` and a read-only remount at that exact path.
Writing at the scratch root works; writing in configured TMPDIR returns errno 13.
Separating the parent temporary directory did not remove the conflict.

This is a remaining permission/environment mapping issue, distinct from the
corrected descriptor ownership and the passing filesystem-helper probes. The
TMPDIR check remains failing. Resolving it requires a separately reviewed policy
mapping change; no denial was removed or narrowed here to obtain a pass. Full
qualification and any active selection remain later gates.

## Boundaries

The postflight observer verified the unchanged installed Bubblewrap hash
`4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0`,
AppArmor policy hash
`c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4`,
and active Codex hash
`56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`.
The current qualification target remains absent, as it was at the starting
commit; historical qualification/evidence files are byte-identical. Allowance
operations, provider dispatches and model calls are all zero.

No external dependency upgrade, manifest version change, broad lock regeneration,
system package operation, global toolchain change, active CLI replacement,
Bubblewrap/AppArmor change, qualification promotion, allowance operation or model
call occurred. Upstream trees, build caches and binaries remain
outside Orchid's Git tree. No push is authorized or performed.

The [evidence index](phase2c2_codex_lock_reconciliation_build_evidence.json) binds
build inputs, logs, artifacts, actual native results, failures and postflight
observations. It is a maintenance record, not a qualification or activation grant.
