# Phase 2B2 — Checkpoint B qualification blocked

## Outcome

**B did not qualify candidate writing. C did not run. Real model invocations: 0.**
The candidate filesystem/network policy passed the exercised non-model probes,
but complete invocation writer lifetime remains unproven. The separate generated
runtime inventory also failed its existing strict mode/reference checks.
`CodexCliAdapter.qualify_proposal` remains unchanged and returns
`codex_candidate_proposal_unqualified`; no successful qualification flag, lifetime
receipt, production routing, API execution or live proposal was enabled.

This is a tested, committed failed-qualification checkpoint, not completion of the
proposal-to-real-candidate objective. Commit subject:
`test(codex): record blocked candidate containment qualification`.
The final full commit/HEAD is reported externally after commit.

## Baseline and scope

The branch was clean `integration/mvp-foundation`, exactly at A:
`e81ea6557cedc9e8d4839bb804d400ed714ab504`. The baseline full suite passed:
**688 tests**. The existing proposal bridge report was read and reused. No bridge
redesign, passing read-only model smoke, or ContextProvider audit was repeated.
Only this report and the companion failed-attempt evidence index are changed.

The actual pinned executable remained Codex CLI 0.153.4 at
`/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex`,
SHA-256 `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`.
The approved launch observer passed: parent `PATH=/usr/bin:/bin`, system
`/usr/bin/bwrap`, version 0.11.1, SHA-256
`0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0`.
Kernel: `7.0.0-30-generic`.

All permission probes used the existing `build_candidate_profile`, existing
`_sandbox_command` (`codex sandbox`, never `codex exec`), and LocalProcessRunner
with explicit environment and no ambient inheritance. The profile was not
broadened or renamed to obtain a pass. Private generated HOME/CODEX_HOME paths,
benign fake-auth sentinels and generated endpoints were used. Real authentication
stores were not opened/copied, and no API/model/account/billing switch occurred.

## Actual containment observations

Retained root:
`/home/<USER>/.local/state/orchid/p2b2-b-20260908`.
The source is a prepared no-Git greeting view, with separate authoritative Git
checkout, state, artifacts and scratch. The exact generated policy/command and
pinned launch facts are retained in the `qualification-start` manifest.

The initial existing-file edit reached its started marker, read `greeting.py`,
appended a benign qualification comment and exited 0. A further **34 boundary
probes passed**. Every denial required a positive source read, a started marker,
a permitted denial errno, the exact denial marker and exit 77. Startup failure,
assertion failure and arbitrary nonzero exit did not count as denial. Protected
write destinations were compared before/after. The full argv and native
stdout/stderr/process journals are retained, with no simulated kernel results.

| Boundary | Actual result |
| --- | --- |
| Source read, existing-file edit | allowed |
| Temporary file and atomic replacement inside source | allowed |
| Exact scratch access and required system tool | allowed |
| Generated host-home/fake-auth reads and writes | denied |
| Trusted checkout/Git reads and writes | denied; sentinels unchanged |
| Authority state/schema/snapshot/journal/capture reads and writes | denied; unchanged |
| Sibling source reads/writes | denied |
| Parent traversal and external symlink read | denied |
| Unapproved temporary-directory reads/writes and `/tmp` creation | denied |
| Unrelated environment and agent socket variables | absent |
| Generated parent-only environment sentinel | unavailable to command |
| Active host loopback endpoint | denied |
| External-network connection attempt to documentation address 192.0.2.1 | denied |
| Active Unix socket in otherwise writable scratch | denied |

A preparatory harness assertion used `fixture/repo` instead of the actual
`fixture/product` path. It stopped before launching that probe and did not count
as a denial. The original script and completed observations remain retained;
continuation used the actual manifest repository and skipped already completed
probe IDs, preserving their journals.

The existing initialization-only diagnostic accepted the candidate profile:
`orchid_candidate_edits_v1`, `extends=null`, network disabled, ephemeral thread,
**zero turns**. Its only protocol methods were initialize, initialized and
thread/start. Owned exec tracing observed `/usr/bin/bwrap` and the pinned native
runtime. This proves profile initialization, not a real proposal or inference
success; no read-only smoke was run.

## Lifetime evidence and exact blocker

Three distinct observations must not be conflated:

1. **Native sandbox command:** an owned child called setsid and double-forked,
   recorded PID 4/session 3/group 3 inside the sandbox, then attempted a delayed
   scratch write. Its parent returned and `codex sandbox` exited 0 after 0.145 s.
   No delayed marker appeared during the subsequent 3.5 s observation. This
   supports cleanup for that tested command sandbox; it does not independently
   certify the whole Codex invocation and every native tool/descendant path.
2. **Ordinary traced parent/descendants:** the already installed strace mechanism
   was examined with `--kill-on-exit -f -qqq -e trace=none -e signal=none`. A
   generated setsid/double-fork child completed its delayed marker before strace
   returned, after 1.074 s. Ordinary detach was therefore followed in this case.
3. **Counterexample to treating tracing as a complete job boundary:** a separate
   owned generated x86-64 child used `clone(CLONE_UNTRACED | SIGCHLD)` and setsid.
   The same strace command returned **exit 0**, while its original process group
   was empty. The child wrote its generated marker **0.936430668 seconds after
   runner return** and then self-exited. No unrelated PID was signalled or hunted.

The last experiment was a **host-side lifetime-mechanism test with generated
code**, not a demonstrated Codex filesystem-sandbox escape. It invalidates the
proposed inference that successful tracer termination certifies every descendant.
The passing single-command sandbox observation is not replaced by that finding;
both are retained with their separate scopes.

Exact counterexample: runner/tracer PID 1949365, owned generated child PID
1949369. Runner interval `2026-09-08T13:56:14.277695+00:00` through
`2026-09-08T13:56:14.351038+00:00`, duration 0.073 s. Host monotonic runner-return
value `701759473421014`; child write value `701760409851682`. Generated stdout was
`generated_child_started`; stderr was empty. Postflight found the exact child PID
absent and all enumerated owned original groups empty.

Installed strace: version 6.19, SHA-256
`f47342683309e807bca57d6d89b82f94a9b39aa614e9c28c2b67cefbc35eee58`.
Its installed help advertises kill-on-exit; the actual counterexample demonstrates
why that option alone is insufficient. No tracer wrapper was installed in the
provider route. The existing session cgroup
`/sys/fs/cgroup/user.slice/user-1000.slice/session-1063.scope` exists but is not
writable by this process; no delegated writable job boundary was established.
No cgroup, privilege, AppArmor, authentication or system configuration was changed.

**Blocker:** there is no qualified invocation-wide lifetime boundary from which
the current proposal route can issue a verified, invocation-specific terminal/
lifetime receipt. An empty original PGID or the tested tracer return is insufficient.
The native sandbox result alone does not close the broader evidence link required
before capture/finalization. This does not claim every possible future supervision
implementation is impossible; none was established/qualified here. No new process
supervision platform was introduced to turn this finding into a success.

Consequently no positive candidate qualification was wired into `qualify_proposal`,
and no live capture/finalization path was authorized. The missing lifetime receipt
is explicitly outstanding, not a completed B implementation hidden behind a flag.

## Admission and exact-candidate check readiness

A separate fresh native sandbox probe deliberately created benign `nested/.env`
inside its writable disposable source. The initial probe was rejected during
capture for unsupported directory mode; it was retained unchanged. A separate
probe with explicit ordinary umask 022 exercised the intended path rules:
capture succeeded and admission rejected the entire output for addition without
authority, control path, outside-owned scope and unexpected directory. The file
remains retained; it was never loaded as configuration, sourced or removed to
salvage acceptance. No candidate was finalized from either rejected probe.

Final admission evidence root:
`/home/<USER>/.local/state/orchid/p2b2-b-admission-modes-20260908`.
Capture SHA-256 `454a3bd1eff64b55dff66e1a013ac584f8dd283dedfff5fd292f6fca0365c36a`;
admission SHA-256 `d0fe40568916f88432ae37f250aa46b43c5098bef0102d12cce163b0b6721fcc`.
These are non-model probe journals using the explicitly offline source-hash
convention; they are not claimed as genuine provider invocation snapshots.

The existing exact-candidate runner was independently exercised with the existing
non-model candidate demo, not a repeat of A's provider proposal implementation.
It reused unchanged historical read-only containment evidence
(SHA-256 `9b71d76931ce4af4be9927661909d6add4d54415e8ab4bf19b531397d22783b4`).
A deterministic editor supplied fixture bytes; the trusted finalizer created and
verified the real commit. Both required tests then ran against its exact objects
through `QualifiedFixtureRunner` and the actual native sandbox:

| Check | Actual disposition |
| --- | --- |
| Editable unit tests | **contained, passed, exit 0** |
| Separately authored six-case greeting acceptance | **contained, passed, exit 0** |

These were real contained checks, not simulated observations and not model code.
Root: `/home/<USER>/.local/state/orchid/p2b2-b-checks-20260908`.
Candidate `8aca538fcf0cd757e8c9de781988e0447d8f6b51`, tree
`48b6f51b1e41658ca51fb930351c1530b8479dbd`, dedicated ref
`refs/orchid/candidates/TS-0001/phase2b1-good`, provenance
`orchid_trusted_finalizer`. Main/control HEAD remained at
`fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`. Task remained DRAFT, with zero reviews
and actions. This establishes observed test-runner readiness for that exact
fixture; it does not qualify live writing or grant independent review approval.

## Artifact integrity and retained evidence

The authority credential-shape scan covered **133 files / 442,118 bytes**, with
no findings, before writing its own summary/index. It did not scan real account
homes. The separate designated runtime inventory was **not clean**: 93 ownership/
mode findings and four unaccepted runtime references under the existing strict
validator. Generated runtime entries included group-writable modes; no chmod,
reference-policy relaxation or deletion was used to manufacture a pass. This is
an additional failed gate, not an asserted credential disclosure or sandbox escape.
The full runtime findings remain in `authority/scan-cleanup.json`.

`docs/phase2b2_candidate_containment_attempt.json` is a **failed attempt index**,
not usable positive qualification. It records qualified=false, no expiry grant,
separate gate outcomes, current launch facts, exact lifetime observations and
hashes/paths of 49 retained evidence files. Original process journals/stdout/stderr,
policy/intent, initialization, scripts and all preparatory failures remain in
external authority. No old journals or historical qualification booleans changed.

Historical read-only qualification remains distinct; legacy write qualification
remains false; candidate proposal qualification is blocked; production readiness
remains false. No real invocation budget was consumed, token usage/cost is not
claimed, and no WorkerOutput v1, assigned worker branch, review dispatch, main
advance, DONE transition or production cutover occurred. C remains unstarted.

## Final regression gates and checkpoint

| Command | Result |
| --- | --- |
| `PYTHONPATH=src python -m pytest -q` | **688 passed** |
| `PYTHONPATH=src python -m pytest -q tests/providers` | **344 passed** |
| `PYTHONPATH=src python -m pytest -q tests/execution` | **91 passed** |
| `PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py` | **11 passed** |
| `git diff --check` | passed |
| Failed-attempt index, all 49 referenced file hashes/sizes, pinned binary | verified |

Installed headers independently confirm the counterexample constants:
`/usr/include/x86_64-linux-gnu/asm/unistd_64.h` defines `__NR_clone` as 56;
`/usr/include/linux/sched.h` defines `CLONE_UNTRACED` as `0x00800000` and describes
its prevention of forced clone tracing. No syscall ABI was selected dynamically
from model output.

All ordinary regressions pass; they do not override the failed real qualification
gates. B is committed as blocked, C is unstarted, and live writing remains disabled.
Only the two report/evidence-index files are committed. No push or main merge.
