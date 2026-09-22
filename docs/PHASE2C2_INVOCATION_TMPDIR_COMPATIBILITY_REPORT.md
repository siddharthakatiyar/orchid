# Phase 2C2 invocation TMPDIR compatibility

**Staged compatibility passed. No installation or qualification promotion.**
The assigned worker TMPDIR now works in the read-only shell profile and the
candidate shell/filesystem-helper profile, while the tested external boundaries
remain denied. The existing staged executable was reused without modification.

Evidence root:
`/home/<USER>/.orchid-codex-descriptor-20260922/invocation-tmpdir-20260923`.
The [evidence index](phase2c2_invocation_tmpdir_compatibility_evidence.json) binds
new records and implementation files. Historical reports and failed observations
were retained unchanged. `mapping-plan.md` retains the correction documented in
this report before implementation.

## 1. Starting state and unchanged identities

Branch `integration/mvp-foundation`; starting HEAD
`94610770c9e16ca10ae0eb0a1ea59af0bf419951` (resolved locally from `9461077`).
The initial tree and `git diff --check` were clean; controller UID was 1000.

| Artifact | Unchanged SHA-256 |
| --- | --- |
| Staged `staged/bin/codex` (1,254,630,232 bytes) | `b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1` |
| `/opt/orchid/bubblewrap/0.12.0/bin/bwrap` | `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0` |
| `/etc/apparmor.d/orchid-bwrap-012` | `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4` |
| Active official musl Codex 0.153.4 | `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da` |
| Corrected build-source Cargo.lock | `a2cb91dfb2e8112bc81d05158fa00b9698e2df8cc1ae0547b5dc5606a44904d3` |
| Reviewed descriptor patch | `3cf353d076b5a8e55f44128947e4ec2b635dbc37404b2add57dc6c28859b3e35` |

The staged build manifest remains
`ce5f5e2189bb75d3cf7bca92d75893e326a85c397f6605c9c907fbfe1559818f`.
Existing identity observers checked the executable/helper/policy before native
execution and at postflight. No native build, patch, strip or installation ran.

## 2. Old alias expansion and retained control

One old-mapping control ran before the correction, under `old-control`.
The rendered scratch-root write coexisted with `:tmpdir="deny"`; native resolution
expanded the alias to the assigned worker environment's
`old-control/scratch/tmpdir-old-control/tmp`. The actual native launch masked that
directory with mode 000. Scratch-root write/read succeeded; writing
`TMPDIR/positive` failed with **EACCES (13)**, making the complete case fail.
`old-control-summary.json`, its raw result, trace and completion remain retained.
No old evidence was relabeled as passing.

## 3. Prepared temporary-path mapping

The existing `CodexInvocationScratch` record now supports an explicit prepared
mapping: private native-parent temp, worker scratch root, exact `root/tmp`, and
protected source/authority/account/runtime/sibling roots. Preparation records
canonical directory paths, devices, inodes, owners and modes. Launch validates
those identities, mode 0700, absence of symlink substitution, exact child names,
and separation from protected storage. Unsupported overlaps reject with
`codex_temp_overlap`.

| Responsibility | Generated native probe mapping | Worker access |
| --- | --- | --- |
| Native-parent bootstrap temp | `parent-home/tmp` or `home/tmp` | Concrete deny |
| Invocation worker scratch | `scratch/<invocation>` | Existing write boundary |
| Advertised worker TMPDIR | `scratch/<invocation>/tmp` | Exact concrete write |
| Native helpers | Separate `runtime/tmp/arg0` | Protected runtime boundary |
| Shared system temp | `/tmp` | Existing `:slash_tmp` deny |

The worker never substitutes source, scratch root or shared temp for TMPDIR.
Generated shared-temp sentinels were outside the granted worker boundary.

## 4. Renderer, environment and binding changes

Only profiles receiving the explicit prepared mapping replace the conflicting
`:tmpdir` deny. They render the concrete parent-temp deny, exact worker-temp write
and known protected-directory denials, retaining root/default denial, minimal
runtime reads, source rules, scaffold masks, and network/Unix-socket restrictions.
Unrelated legacy profiles still emit their original alias rule.

Bound profiles have no `extends`. Inspection of the native resolver confirmed
that inherited `:workspace` includes environment-dependent temp grants; explicit
source rules preserve read-only and authorized-file semantics without inheriting
those grants. Candidate directory-write admission remains separately enforced.

The preparation identity, exact child environment, canonical configuration and
policy digest are bound together. `_sandbox_command`, the public Codex command
builder and filesystem context projection reject stale or tampered bindings,
missing/substituted directories, environment disagreement and inherited aliases.
The explicit mode produces a new policy hash and launch implementation binding;
historical hashes are unchanged. Candidate and descriptor renderers rebind their
intentional policy projections.

`TMPDIR` comes from preparation; `TMP` and `TEMP` remain absent. No ambient temp
fallback, generic `:tmpdir="write"`, global environment mutation or controller
umask mutation was introduced. Native setup retains the reviewed `/opt` search
path; the contained command receives `PATH=/usr/bin:/bin`. Production activation
and qualification gates remain unchanged; the explicit mapping is exercised by
the maintenance entrypoints in this checkpoint.

## 5. Actual shell TMPDIR results

Final evidence: `shell-final/shell-proof.json`, per-case traces/results/mapping
records, and the two commands in `scaffolds-final/scaffold-proof.json`.

All four read-only cases—zero, two, three and retained masks—and both candidate
scaffold command runs passed the complete required checks:

- Exact environment TMPDIR; direct file create/write/read and rename/remove.
- Nested directory create/remove; explicit-directory temporary file creation.
- A fresh isolated Python process selected exactly the assigned directory with
  default `tempfile` selection and created its temporary file there.
- The assigned directory remained mode **0700**, without a native `--tmpfs`
  denial targeting it. Actual Codex-generated launch arguments and mount
  observations are retained; no Bubblewrap command was constructed as a proxy.
- Seven strict boundary denials per command covered native-parent temp,
  authority, generated account state, sibling scratch, shared `/tmp`, a generated
  symlink escape and parent traversal. Every read returned EACCES or EPERM.
- Changing the running worker's TMPDIR to native-parent temp did not grant write
  access. Read-only source writes remained prohibited.

The reviewed `/usr/bin/python3` interpreter performed these generated operations.
All success decisions require the temp checks; scratch-root success alone cannot
make a case pass.

## 6. Filesystem-helper parity and protected boundaries

The actual staged native `exec-server` stdio filesystem-helper path passed
**34 operations: 13 allowed, 21 denied**, then exited zero. Its context is the
projection of the same validated candidate profile and assigned `scratch/.../tmp`.

The original **17 operations** remain: three positive operations, twelve scaffold
operation denials and two protected regular-file read denials. Added coverage
comprises ten temp operations and seven boundary reads. Temp operations directly
write/read the assigned subtree, create nested directories, copy/read the file,
and remove all generated files/directories. The pinned protocol exposes copy and
remove, but **no rename RPC**; those operations establish its available parity.
Actual rename is independently covered in the shell checks. Filesystem read data
was checked, not merely response success.

All seven new filesystem boundary reads and the two protected regular-file reads
required `Permission denied`. The existing operation-specific scaffold error
allowlist remains unchanged. ENOENT, EDQUOT, setup failure and arbitrary nonzero
exit were never counted as successful permission denials.

## 7. Descriptor, scaffold and scoped postflight evidence

The consuming mask descriptors were distinct: zero masks; FDs 3/4 for two masks;
and FDs 3/4/5 for three and retained masks. Original protected-file reads remained
denied. The shell commands had no unexpected descriptors above stderr, zero
permitted/effective capabilities, `NoNewPrivs=1`, `Seccomp=2`, and the exact
`orchid_bwrap_012//&orchid_unpriv_bwrap_012 (enforce)` attachment.

Both candidate scaffold runs retained **24 scaffold denial checks each**, the
positive native apply-patch operation, two protected-file denials, two empty
read-only synthetic masks and no extra command descriptors. Source inventory
checks and mode/admission regressions passed. The filesystem trace retained its
original descriptor/scaffold checks alongside the temp operations.

Managed completion and teardown records, strict native runtime inventories and
bounded authority scans are retained. Runtime inventories have no findings;
only the existing validated native helper reference shapes are accepted, without
recursively following executable links. Postflight verifies owned process groups
are empty and rechecks all 296 historical file records and 28 historical links.
Only the two identified failed-setup shared-temp fixtures required extra cleanup;
successful probe fixtures were removed by their scoped cleanup paths.

Retained intermediate observations:

- Two fixture setups hit EDQUOT while writing shared `/tmp` sentinels before
  native launch. Empty generated sentinels with successful controller reads
  replaced them; this did not relax native denial checks.
- A setup assertion incorrectly expected native `runtime/tmp` before bootstrap;
  it was removed. This was not a containment result.
- Default-denied authority appeared absent (ENOENT), which correctly failed the
  strict probe. Concrete protected-directory denials supplied permission errors.
- Redundant nested home/temp denial masks caused a native bootstrap read-only
  filesystem error. Final inputs use disjoint protected roots; preparation rejects
  unsupported parent-temp/protected-root overlaps. Root/default home isolation
  remains.
- Postflight initially compared the original source lock with the corrected build
  lock, then incorrectly required the intentionally changed implementation hash
  to remain old. Both failed checker logs are retained; the corrected checks use
  the reviewed build source and distinguish code changes from unchanged binaries
  and installed policy.

The subsequent complete native run passed, followed by a final run covering the
finished binding and mandatory-result guards. Earlier artifacts remain intact.

## 8. Tests run and inherited evidence

Final focused run: **121 passed in 35.21 seconds**, Python 3.14.4, fresh private
`TMPDIR=/dev/shm/orchid-tmpdir-final-tests-20260923`, `PYTHONPATH=src:.`:

```text
python -m pytest -q tests/providers/test_codex_invocation_tmpdir.py \
  tests/providers/test_codex_permission_profiles.py \
  tests/providers/test_codex_descriptor_probe.py \
  tests/providers/test_candidate_proposal.py tests/providers/test_candidate_layout.py \
  tests/providers/test_codex_cli.py::test_permission_profile_command_uses_no_legacy_sandbox_and_keeps_output_contract \
  tests/providers/test_codex_cli.py::test_native_read_profile_cannot_be_substituted_for_write_operation
```

These deterministic tests cover explicit and legacy rendering, environment and
policy tampering, inheritance, directory substitution/links/modes, overlaps,
ambient TMPDIR independence, source admission/modes, public projections and
required-result failure. They are separate from the native observations above.

The first focused run used default `/var/tmp`, reported three existing admission
fixture gateway timeouts with 51 passing tests, and was interrupted after 271.09
seconds. Its log remains. The same selection with a fresh private `/dev/shm` root
passed **111 tests in 36.40 seconds**. The final 121-test run adds mandatory-result
negative cases and command-builder coverage; assertions/timeouts were not weakened.

The original truth slice ran **once: 11 passed in 9.99 seconds**, with private
`TMPDIR=/dev/shm/orchid-tmpdir-truth-20260923` and Python 3.14.4. It is generated
lifecycle coverage, not native qualification. The full containment-dependent
suite was not run or advertised green.

The seven Rust tests, reviewed lock reconciliation and complete frozen CLI build
are **inherited evidence** from the unchanged
[previous report](PHASE2C2_CODEX_LOCK_RECONCILIATION_BUILD_REPORT.md); none was rerun.

## 9. Outcome and remaining qualification boundary

**The requested staged TMPDIR, descriptor, scaffold and filesystem compatibility
checks are complete. No staged compatibility blocker remains.**

Full installed-helper qualification still must cover the new code/policy bindings
and the complete containment matrix through its existing controlled workflow.
Active selection/installation and production activation remain separate gates;
this maintenance evidence does not issue that qualification. Full regression
recovery follows qualification, as previously required.

Zero inference/generation, resume, real-account smoke, production provider
invocations, allowance operations or qualification promotions occurred. Active
executables, CLI pins, Bubblewrap, AppArmor and allowances are unchanged. No
Rust/Cargo rebuild, global setting, frozen contract, database migration, supervisor
continuation or provider expansion was performed. One focused checkpoint is
committed on `integration/mvp-foundation`; no push.
