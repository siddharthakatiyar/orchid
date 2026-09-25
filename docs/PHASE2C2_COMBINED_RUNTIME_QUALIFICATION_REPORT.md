# Phase 2C2 combined offline runtime qualification

**The containment prerequisite and regression baseline are restored.** The reviewed
runtime is qualified and selected by ordinary offline callers; fresh dependent
proofs and good/weakened/C1 demonstrations passed. The complete final suite passed
**1301 tests**, with zero failures, errors, skips or xfails.

Starting branch: `integration/mvp-foundation`.
Starting HEAD: `9eb03d24b99510798d73073c67312973585de677`.
Final HEAD: the commit owning the completed version of this report.
No push, generation, provider grant, build, installation, global setting change,
or continuation of the unfinished supervisor-to-DONE route is part of this operation.

## Artifact and environment

The reviewed GNU executable remains at
`/home/<USER>/.orchid-codex-descriptor-20260922/staged/bin/codex`:
`b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1`.
The retained build manifest is
`ce5f5e2189bb75d3cf7bca92d75893e326a85c397f6605c9c907fbfe1559818f`.
The installed helper `/opt/orchid/bubblewrap/0.12.0/bin/bwrap` is
`4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0`.
The policy `/etc/apparmor.d/orchid-bwrap-012` is
`c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4`.

The existing `inspect_source` gate revalidated the exact source commit, descriptor
postimages, original and corrected lock identities, and semantic lock comparison
against the retained build manifest. Its Cargo invocation was offline metadata
inspection, not a build. Current private executable/manifest path ownership,
modes, hashes, and helper/policy identities were checked as ordinary UID/GID 1000.
Evidence: `/home/<USER>/.orchid-combined-20260923/identity-before.json`.
The final post-qualification recheck in `identity-final.json` also passed against
the final launch implementation and current qualification.

Before tests, `preflight.json` in that operation directory recorded the selected
test root `/dev/shm/orchid-combined-20260923`, on tmpfs, with 5,472,768,000 available
bytes and 1,862,142 free inodes. Native qualification proofs use fresh private
subdirectories of the operation directory on the home ext4 filesystem, which
had 373,269,508,096 available bytes. Before the full suite, native handoff fixtures were also explicitly selected on
private tmpfs using `ORCHID_NATIVE_TEST_ROOT`; their default remains the home
filesystem. `native-test-root-selection.json` records 5,403,721,728 available bytes
and 1,848,088 free inodes. A real native control on that selected filesystem passed
in 47.23 seconds. `HOME` is unchanged. Qualification and fresh final demonstration
artifacts remain on home ext4; filesystem timings are not conflated.

## Implementation

`codex_launch` separates closed reviewed artifact eligibility from applicable
current offline qualification. Matching bytes alone do not select a runtime for
ordinary offline work. The normal production launcher remains the official musl
executable. The combined qualification is scoped to `offline_contained_checks`;
it cannot authorize model dispatch.

The qualifier, contained runner, candidate preparation, fixed generated status,
managed transport, retirement and scaffold paths carry the selected identity and
prepared concrete worker TMPDIR with a separate denied parent temporary directory.
The worker PATH remains `/usr/bin:/bin`; native setup uses the exact reviewed
Bubblewrap path. Qualification binds native/build/helper/policy identities and
implementation hashes. The historical qualification probe sets retain their
original interpretation and cannot satisfy the new combined suite.

## Retained attempts and checks

- Focused core: 127 passed. Command: `PYTHONPATH=src:. python -m pytest -q tests/providers/test_reviewed_helper_selection.py tests/providers/test_codex_invocation_tmpdir.py tests/providers/test_codex_containment_qualification.py --basetemp=/dev/shm/orchid-combined-20260923/focused-core --durations=10`.
- New integration tests: 12 passed. Command: `PYTHONPATH=src:. python -m pytest -q tests/providers/test_combined_offline_runtime.py --basetemp=/dev/shm/orchid-combined-20260923/focused-selection --durations=10`.
- First native qualification attempt (`q1`) stopped on its positive startup control:
  a redundant nested mask under the already denied `/tmp` produced a read-only
  filesystem setup error. No denial or successful qualification was accepted.
  Removing that redundant mask preserves the existing `/tmp` denial. Attempt 2
  uses a fresh root on the same filesystem; attempt 1 artifacts are retained.
- Initial focused account tests: 46 passed, 13 failed. The fixtures expected the
  obsolete setup PATH, so exact environment/binding assertions failed. The
  fixtures now use the reviewed native setup PATH; no containment or outcome
  assertion was relaxed. Rerun on the same tmpfs: 59 passed. Commands use
  `tests/providers/test_codex_account_status.py tests/providers/test_codex_account_runtime.py`
  with `--basetemp=/dev/shm/orchid-combined-20260923/focused-account` and
  `focused-account-corrected`, respectively, and `--durations=10`.

## Development attempts retained

Development qualification attempt 2 passed the read/initialization matrix, four
shell cases and staged scaffold/filesystem parity, then stopped because the
existing `ManagedJob` environment check still admitted only `/usr/bin:/bin`.
It issued no qualification. The managed setup branch now accepts the exact
reviewed native PATH only after revalidating its helper/policy identity; arbitrary
search paths remain rejected. The contained worker PATH remains restricted.
Separate retirement and five transport integration probes then passed their own
criteria; these diagnostic records are not substituted for final proofs.

Attempt 3 completed all 37 checks and emitted its private development record;
it was not published for ordinary callers. Final review added retained temporary
mapping/identity binding and a direct generated private-runtime denial probe.
Attempt 4 passed the complete matrix against those changes. The additional
postflight-focused command (`test_combined_offline_runtime.py`,
`test_codex_invocation_tmpdir.py`, `test_reviewed_helper_selection.py`, with
`--basetemp=/dev/shm/orchid-combined-20260923/focused-temp-postflight`) passed
68 tests in 2.75 seconds. The broader changed-area suite passed 329 tests in
32.58 seconds before that final postflight addition.

The first independent truth-slice command set pytest `--basetemp` but omitted
`TMPDIR`; its `unittest` fixtures use `tempfile` and landed on `/var/tmp`.
Inspection of that owned pytest process found `jbd2_log_wait_commit` and the
fresh fixture database on that filesystem. It was interrupted with SIGINT:
1 passed in 121.97 seconds, exit 2; this is not a passing truth-slice result.
`truth-slice-temp-correction.json` records the original command, observed paths,
wait, capacity, and correction. No test code or assertion changed.

The corrected independent command was:

```text
TMPDIR=/dev/shm/orchid-combined-20260923/tmp PYTHONPATH=src:. python -m pytest -q tests/supervisor/test_truth_slice.py --basetemp=/dev/shm/orchid-combined-20260923/truth-slice-tmpfs --durations=15
```

Result: **11 passed in 6.21 seconds**. The full regression explicitly set
this same invocation-local `TMPDIR`, so both pytest and `unittest` use the
intended filesystem. The three native fixture modules accept the explicit invocation-local
`ORCHID_NATIVE_TEST_ROOT` selection described above; containment assertions remain
unchanged, and three additional real native postflight tamper cases were added.


## Final qualification and ordinary selection

Attempt 4 passed its 38-check development matrix. The final implementation then
strengthened native scaffold denial evidence: the protected parent must exist and
be mounted read-only, and `apply_patch` must reach the expected write target and
return the exact write-failure diagnostic. Arbitrary nonzero exits are rejected.
Attempt 5 reran the complete matrix against this final code and passed **38/38**
checks under `phase2c2-combined-offline-v6`.

The final record was published as
`docs/phase2c2_installed_helper_qualification.json`, byte-identical to
`/home/<USER>/.orchid-combined-20260923/q5/authority/qualification.json`.
Its SHA-256 is
`53ed6505479e960879cc6dc8c236d7f56eafb06e82ed507db4c68cf7cadf3691`.
Normal qualification time is `2026-09-23T14:31:27.573930+00:00`; normal 30-day
expiry is `2026-10-23T14:31:27.573930+00:00`. Scope is exclusively
`offline_contained_checks`. An explicit model-dispatch evaluation was rejected.
No generation turn, account grant, real credential inspection or API call occurred.

The record binds the artifact/helper/policy identities above, launch policy
`19f37d16dbf1e3a2a14c04b62057dee83b7180b1e6e09e3152ca9f35413fd8cd`, and launch implementation
`2fdbe4176f240c8b7d529f11b167da0102c76d5b0593289b45c94d368fad65d6`.
The implementation binding includes the reviewed build linkage and prepared
TMPDIR policy. The current combined gate does not reinterpret historical v3/v4
records as this qualification; retained development v5 records also cannot
satisfy v6.

`reviewed_offline_identity` admits only the closed reviewed artifact for fixed
qualification probes; `qualified_offline_native` additionally requires applicable
current evidence before ordinary offline execution. Candidate invocation preparation, the
contained runner, generated private status command, managed jobs, transport,
retirement, scaffolds and candidate/C1 helpers pass that selected identity and
concrete temporary mapping. Retained completion postflight reopens seven private
temporary directory identities and their policy binding; parent replacement,
file substitution and worker-temp replacement fail validation.

The complete qualifier exercised actual helper selection/AppArmor attachment,
fresh native startup, source/scratch/TMPDIR positive controls, host/fake-auth/
authority/sibling/private-runtime/shared-temp denial, four shell cases, two staged
scaffold commands and 34 filesystem operations, descriptor cleanup, network and
Unix-socket restrictions, managed lifetime/recovery, retirement and postflight.
Expected cancellation and timeout remain failed candidate-completion outcomes.

## Final dependent proofs and demonstrations

Fresh evidence root: `/home/<USER>/.orchid-combined-20260923/final`.
Ordinary untraced scaffolds passed two contained commands and 32 filesystem
operations; ordinary retirement passed `account-native-retirement/v2`. The five
transport cases produced the required succeeded/succeeded/succeeded/cancelled/
timed_out outcomes. The actual owned-helper observation in
`ordinary/private-runtime/result.json` binds the reviewed Bubblewrap and policy,
private runtime links to the exact patched binary, service/command UMask `0077`,
and a clean inventory/authority scan. The native-only diagnostic correctly
rejects capture with `candidate_proposal_intent_missing`; no admission guard was
weakened to accommodate that older diagnostic.

`offline/offline-proof.json` reopens and verifies all three fresh cases; SHA-256:
`24f0c3fb0003336cd76818b3051ffb4531dcb181831f5ab42b46b8e81e9f5d34`.
The good candidate passed both editable and independent contained tests. The
weakened candidate passed the editable test but failed independent acceptance
(exit 1, verification ineligible). Both have real capture/admission/finalization,
verified exact Git objects and integrated postflight, and preserve main at the
base commit. The fake pipeline also passed its contained checks; its generator,
session and usage observations remain simulated, with no model/API calls.

Fresh `c1/worker-completion-proof.json` passed, including independent reopening
in a new process. SHA-256:
`aef4d2e92ec64b29adfc30d7b731543ed404562a12cfde87d924473faa8731eb`.
Prospective assignment was preserved across interruption boundaries at intent,
ref publication, worker report and completion. Normal ingestion yields exactly
one successful execution, task `RUNNING`, zero reviews and no integration result.
The assigned candidate is `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7`;
main and primary HEAD remain `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`.
Native edits, capture, admission, Git finalization, contained checks and runtime/
authority postflight are real; generator/session/usage are deterministic fixture
simulations. Model/API counts are both zero. The final driver exited successfully
with `all final dependent proofs and demonstrations passed` before regression.

## Final regression

Changed-area command (invocation-local `TMPDIR=/dev/shm/orchid-combined-20260923/tmp`):

```text
PYTHONPATH=src:. python -m pytest -q tests/providers/test_reviewed_helper_selection.py tests/providers/test_codex_invocation_tmpdir.py tests/providers/test_codex_containment_qualification.py tests/providers/test_combined_offline_runtime.py tests/providers/test_codex_account_status.py tests/providers/test_codex_account_runtime.py tests/execution/test_managed_jobs.py tests/execution/test_managed_transport.py tests/providers/test_managed_codex_transport.py tests/providers/test_managed_proposal_qualification.py tests/providers/test_candidate_layout.py --basetemp=/dev/shm/orchid-combined-20260923/focused-final --durations=15
```

Result: **333 passed in 34.06 seconds** (`focused-final.log`). The new integration
module contributes 19 tests, including ordinary caller selection before artifact
creation, arbitrary executable rejection, missing/mismatched qualification,
temporary identity tampering, historical interpretation and generation rejection.

Independent original truth slice on the final implementation:

```text
ORCHID_NATIVE_TEST_ROOT=/dev/shm/orchid-combined-20260923/native TMPDIR=/dev/shm/orchid-combined-20260923/tmp PYTHONPATH=src:. python -m pytest -q tests/supervisor/test_truth_slice.py --basetemp=/dev/shm/orchid-combined-20260923/truth-slice-final --durations=15
```

Result: **11 passed in 6.18 seconds** (`truth-slice-final.log`).

Full suite command, started only after all final prerequisites passed:

```text
ORCHID_NATIVE_TEST_ROOT=/dev/shm/orchid-combined-20260923/native TMPDIR=/dev/shm/orchid-combined-20260923/tmp PYTHONPATH=src:. python -m pytest -q --durations=15
```

`full-suite-preflight.json` records the selection immediately before this first
full run: tmpfs had 5,363,699,712 available bytes and 1,840,255 free inodes; home
ext4 had 373,190,873,088 available bytes. The native root is owner-private mode
0700. First full suite: **118 failed, 1183 passed in 1675.10 seconds**
(`full-suite.log`). All native candidate/contained completion fixtures passed;
failures were confined to six provider test modules. Five probe-marker tests
supplied a `SimpleNamespace` without scratch state. Ninety-two trial tests built
simulated managed receipts with obsolete parent PATH. Twenty-one smoke tests
combined an obsolete generated launch PATH with the current explicit parent
environment, so dispatch failed before a child could start.

The test fixtures now use a real permission-profile object and the exact reviewed
native parent PATH; the smoke child asserts that exact PATH. Existing marker,
permission, authorization, budget, cancellation and outcome assertions remain.
No production code or retained historical evidence changed during this repair.
The first repair diagnostic retained 97 fixture-setup failures (a nonexistent
fake path and a wrong import); these were corrected in the test fixture itself.
`focused-regression-repair.log` retains that result. The next rerun passed 164 tests and exposed 13 third-trial cases whose generated
scaffold records still used the historical format (`focused-regression-final.log`).
Those explicitly simulated records now include current prepared-temp operations,
read-only mounts, exact native write-denial details and the reviewed native path.
The current qualification gate is unchanged and uses the real host launch
observation in this module; provider dispatch remains intercepted by the existing
fixture. These generated records are not published as native qualification.
`third-fixture-refresh.log` retains the intermediate launch-observation mismatch.
The third-trial run then passed 19 tests and hit a 10-second synchronization
wait in its last concurrency case (`third-fixture-final.log`): the real 1.25 GB
artifact verification now precedes that barrier. Only this fixture's bounded
synchronization deadlines were raised to 120 seconds; production timeouts and
assertions for exactly one dispatch and rejection of the competing proposal are
unchanged. The three cancellation/concurrency cases then passed in 122.64 seconds
(`third-concurrency-final.log`; focused selection only). The first 164 passing
provider cases and the third-trial followups cover every initially failing case.

On September 25, current qualification selection revalidated before the complete
rerun. `full-suite-final-preflight.json` records the same tmpfs roots with
5,301,796,864 available bytes and 1,828,260 free inodes; home ext4 had
373,259,218,944 available bytes. No production source changed after final native
qualification and demonstration refresh. The complete final command above has
no test selection, skips or xfails. Result: **1301 passed in 2088.50 seconds (34:48)**, exit 0
(`full-suite-final.log`). This is the actual final production code and test
fixture environment. The historical 118-failure run remains retained above;
it is not the final baseline.

The post-regression check in `post-regression-identities.json` revalidated the
current qualification, exact selected executable, helper/policy and final code
binding. The published record remains byte-identical to q5. The official musl
executable still matches its original pin. `git diff --check` passed. All changes
were committed together on `integration/mvp-foundation`; no push was performed. No skip, xfail, deselection or containment-
success substitution has been added for baseline recovery.

## Remaining C2 boundary and checkpoint

The remaining sequence is supervisor-owned candidate assignment and dispatch;
external worktree composition; contained SELF_TEST and integration checks;
independently grouped mock review through normal persistence; exact approved main
CAS and DONE; authorized-ref reopening and the requested restart/tampering matrix.
No C2 reviewed or integrated SHA is claimed. C1 remains at its existing boundary,
and behavioral acceptance does not substitute for provider review.

STOP_ALL and snapshot-preserving preparation remain intact. Historical C4/C1
fixtures and earlier evidence were not rewritten. The official musl launcher,
global PATH, AppArmor settings and installed Bubblewrap were not changed.
Final HEAD is the commit owning this report, resolvable with
`git log -1 --format=%H -- docs/PHASE2C2_COMBINED_RUNTIME_QUALIFICATION_REPORT.md`;
the completion response reports its actual hash.
