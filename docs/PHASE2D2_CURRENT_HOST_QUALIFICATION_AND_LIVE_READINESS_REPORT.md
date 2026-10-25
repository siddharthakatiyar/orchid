# Phase 2D2 — Current-host qualification and live-writer readiness

**The current-host offline baseline is restored.** All 38 non-generating qualification probes passed, the required ordinary offline demonstrations passed, and the complete regression suite passed **1,332 tests with exit 0**. The restricted implementation-only connection is technically ready as tested wiring; an actual live invocation remains blocked by current account/generation qualification and a fresh explicit allowance. Independent real review and live DONE remain blocked.

## Checkpoint and scope

Starting HEAD and the locally resolved Phase 2D1 report owner: `a5f2eecc1cd060128684ca6bfe7cf9a338715a91`. The starting tree was clean on `integration/mvp-foundation`; controller UID/GID is 1000. The final HEAD is the commit owning this report, resolved with `git log -1 --format=%H -- docs/PHASE2D2_CURRENT_HOST_QUALIFICATION_AND_LIVE_READINESS_REPORT.md`; the completion response supplies its concrete hash. No push is performed.

The current kernel is **7.0.0-38-generic**. The October 23 record qualified **7.0.0-30-generic**, so its mismatch was legitimate. That historical record remains byte-for-byte unchanged. The only product-source change selects `docs/phase2d2_installed_helper_qualification.json`; the restricted writer route, resolver, snapshots, authorization, cancellation, no-redispatch, completion and review boundaries are unchanged.

Durable evidence: `/home/<USER>/.orchid-d2-20261025`. Fresh private tmpfs roots are `/dev/shm/orchid-d2-20261025/{tmp,pytest,native}`; qualification uses sibling `q2`, and demonstrations use sibling `demo`. These roots are owned by UID/GID 1000 with mode 0700. Worker scratch and TMPDIR remain separately prepared by the existing invocation policy. `preflight.json` records filesystem types, devices/inodes, ownership, bytes and inode capacity. Initial tmpfs availability exceeded 7 GB; the evidence directory uses the home filesystem. No global TMPDIR, PATH, umask or security setting changed.

The attached tool sessions run an invocation-local `track.py` evidence wrapper. It starts an ordinary child, waits for its actual exit, and records command, allowlisted environment, interpreter, controller/child PID and process start identity, start/end timestamps, elapsed time, terminal code and SHA-256 of complete output. Status is atomically replaced and synced; no detached test runner is used. The interpreter is `/home/<USER>/hack/tools/python/bin/python`, pytest 9.1.1. The environment includes only explicit user identity, local paths, locale, private temporary roots and local user-manager connection; inherited provider credentials are excluded. This is operation evidence capture, not a product execution framework.

## Runtime identities and applicable qualification

| Artifact | Verified SHA-256 |
| --- | --- |
| Reviewed patched Codex at `/home/<USER>/.orchid-codex-descriptor-20260922/staged/bin/codex` | `b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1` |
| `/opt/orchid/bubblewrap/0.12.0/bin/bwrap` | `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0` |
| `/etc/apparmor.d/orchid-bwrap-012` | `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4` |
| Retained staged build manifest | `ce5f5e2189bb75d3cf7bca92d75893e326a85c397f6605c9c907fbfe1559818f` |
| Original official musl CLI, unchanged and not substituted for offline execution | `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da` |

Existing identity validators checked ownership, modes, path safety and executable bytes. Read-only build verification confirmed source commit `3d2ee51ca2d5db578f328aa75e20aa22c0197c9a`, corrected lock `a2cb91dfb2e8112bc81d05158fa00b9698e2df8cc1ae0547b5dc5606a44904d3` and both descriptor patch postimages against the pinned manifest. No Cargo build or descriptor test rerun occurred. The loaded child AppArmor attachment was `orchid_bwrap_012//&orchid_unpriv_bwrap_012 (enforce)`, with NoNewPrivs=1, Seccomp=2 and zero effective/permitted capabilities.

The existing `providers.codex_host_qualification.run_codex_host_qualification` ran the complete `phase2c2-combined-offline-v6` workflow. Exact invocation and environment are in `qualification-tmpfs.status.json`; `qualify-tmpfs.py` calls that existing function with the reviewed executable/launcher, version `codex-cli 0.153.4` and fresh root `/dev/shm/orchid-d2-20261025/q2`. It publishes only after all 38 results are true, then calls the ordinary selector.

The successful tracked command was:

```sh
python /home/<USER>/.orchid-d2-20261025/track.py qualification-tmpfs \
  /home/<USER>/hack/tools/python/bin/python \
  /home/<USER>/.orchid-d2-20261025/qualify-tmpfs.py
```

**38/38 passed, exit 0, 178.00 seconds.** Scope: `offline_contained_checks`; qualified at `2026-10-25T09:01:36.989780+00:00`, expiring `2026-11-24T09:01:36.989780+00:00`. The published record is byte-identical to `q2/authority/qualification.json`. It binds the current kernel, exact runtime/helper/policy and final code/launch identities. Qualification and ordinary selection succeeded without relabeling historical evidence or changing generation scope. Launch policy SHA-256: `19f37d16dbf1e3a2a14c04b62057dee83b7180b1e6e09e3152ca9f35413fd8cd`; launch implementation SHA-256: `bc8052080094d926a003327fc4837779dd4ab6e114d5e97e1d52e0c682f15d5c`.

The matrix retained actual startup/initialization, loaded-policy checks, positive source/scratch/TMPDIR controls, exact denial markers, regular-file and descriptor protection, account/authority/sibling isolation, shared-temp/network/socket denial, shell/filesystem-helper parity, scaffolds, managed transport, timeout, cancellation, lifetime recovery, retirement and cleanup. Native initialization had zero turns. Runtime and artifact scans had no findings. Raw qualification evidence is copied to `q2-retained` for durability; inode-bound reopening uses the original tmpfs paths, not that copy.

### Retained initial failure

`qualification.status.json` records exit 1 after 64.16 seconds. All 31 completed boundary checks passed, but initialization returned `initialization_unavailable`, so native initialization and observed system-Bubblewrap startup were false. Only `initialize` was sent; no generation was requested. No qualification was issued. The concurrent status wrapper was observed in a filesystem wait, and truth-slice wall time was 41.95 seconds despite pytest taking 6.59 seconds. The evidence is consistent with durable-filesystem latency; it does not prove a kernel isolation defect. Moving fresh native runtime/probe storage to the already validated private tmpfs allowed the same unchanged matrix and deadline to pass. No denial, timeout or containment assertion was weakened. The failed `q` artifacts remain intact.

## Offline and regression results

The independent original truth slice passed **11 tests in 6.59 seconds**, exit 0 (`truth.log`, `truth.xml`, `truth.status.json`). Final focused coverage passed **181 tests in 201.34 seconds**, exit 0 (tracked wall time 202.32 seconds). Modules cover current qualification/selection, kernel/identity/expiry/scope rejection, private TMPDIR, restricted authority, cancellation, uncertain completion, immutable contributor identity, real-review rejection and ordinary handoff. Existing tests cover the selector change; no test assertions, skips or xfails were added.

All ordinary demonstrations passed, exit 0, tracked elapsed **469.71 seconds** (`demonstrations.status.json`). The exact existing entrypoints and argument paths are retained in `demonstrate.py`. Ordinary scaffold/filesystem-helper preparation, native retirement and managed transport succeeded using the current selector. The good candidate passed editable and independent acceptance; the weakened candidate passed the editable test but failed independent acceptance as required. Both used actual capture, admission, trusted Git finalization, contained checks and postflight. The simulated account-aware pipeline also passed with current scaffold and retirement policies; its generated account, generator/session and usage facts are explicitly FAKE.

The C1 proof (`demo/c1/worker-completion-proof.json`) passed prospective assignment, exact candidate identity, ordinary WorkerOutput ingestion, interruption/restart recovery and independent process reopening. Its terminal boundary is **RUNNING, one successful execution, zero reviews, no integration result**. The candidate is `ed239aeb0ff6aa3aa5bba774fa8f1262ca63d0d7`; main and primary HEAD remain at fixture base `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`. The 181-test focused run separately passed both Phase 2D1 FAKE-protocol completion tests, including the configured supervisor's one-call/no-redispatch recovery and refusal to proceed into real review or DONE.

`demonstrations-retained` preserves the raw artifacts outside tmpfs without asserting that inode-bound fixtures can be reopened at a copied path. Full regression completed against the unchanged implementation after `full-preflight.json` verified current selection, private-root identity, **7,714,385,920 free bytes and 1,887,583 free inodes**.

### Complete regression terminal result

```sh
HOME=/home/<USER> \
PATH=/home/<USER>/hack/tools/python/bin:/usr/bin:/bin \
TMPDIR=/dev/shm/orchid-d2-20261025/tmp \
ORCHID_NATIVE_TEST_ROOT=/dev/shm/orchid-d2-20261025/native \
ORCHID_TRANSPORT_EVIDENCE_ROOT=/dev/shm/orchid-d2-20261025/q2/transport \
PYTHONPATH=src:. python -m pytest -q --durations=15 \
  --basetemp=/dev/shm/orchid-d2-20261025/pytest/full \
  --junitxml=/home/<USER>/.orchid-d2-20261025/full.xml
```

This command ran through the attached status-capture wrapper with its recorded allowlisted environment; it did not inherit provider credentials. Exactly **1,332 test cases ran: 1,332 passed, 0 failed, 0 errors, 0 skipped, 0 xfailed/xpassed**. Pytest summary: `1332 passed in 2952.03s (0:49:12)`. The tracked child returned **exit 0**, with total wall time **2952.75 seconds**. Start: `2026-10-25T09:11:27.073536+00:00`; finish: `2026-10-25T10:00:39.820489+00:00`. Complete output, independently counted JUnit cases and terminal process evidence are retained in `full.log`, `full.xml` and `full.status.json`.

The slowest checks were supervisor candidate restart boundaries (412.20 seconds) and prospective worker completion (327.69 seconds); rejection/ref-conflict cases took 145.61 and 130.76 seconds. FAKE native completion and configured-supervisor completion took 86.41 and 77.58 seconds. These explain long pauses between progress dots. No timeout, assertion or security-sensitive execution was weakened. The complete suite ran once in this checkpoint, without deselection, skips or xfails. Its log SHA-256 is `9db6ca989b9d61a9bf372bc21b93a7d92f9302933304af50312a39845af2cb04`.

There were no focused or full-suite failures. The only failed validation attempt was the initial home-filesystem qualification described above; it is retained separately from the successful tmpfs qualification. Phase 2D1's 334-dot partial log remains incomplete historical evidence and is not counted toward this result.

## Restricted live implementation-only readiness

| Requirement | Decision | Evidence / prerequisite |
| --- | --- | --- |
| Restricted writer connection | TECHNICALLY READY as tested wiring | Existing `RestrictedCandidateExecution`, actual resolver/gateway/C1 and FAKE protocol tests; no new adapter or dispatcher. |
| Exact native/runtime offline eligibility | READY for offline scope | Current 38-probe qualification and ordinary selection. Offline scope cannot authorize generation. |
| Actual local-account eligibility | NOT VERIFIED | Real credential stores were not read; simulated account observations establish no real eligibility. |
| Applicable generation/account/native qualification | BLOCKED | No fresh applicable generation/account evidence exists for the future task, snapshot and source. |
| Specific future allowance | BLOCKED | No newly authorized, unconsumed allowance exists. Historical scopes remain consumed. |
| Capture/admission/finalization/handoff | READY in current offline demonstrations | Real capture/admission, Git, contained checks and C1 handoff passed; provider/session/usage output remains explicitly simulated. |
| Separation from review/integration/DONE | READY as a blocking boundary | Implementation-only completion cannot borrow writer authority for review; independent real-review readiness remains blocked. |

The route being implemented is distinct from a current account/runtime being qualified for generation, and both are distinct from a particular invocation holding an unconsumed allowance. No live invocation is authorized by this checkpoint.

The smallest future trial requires separately authorized current-account eligibility/status preparation, applicable generation/native/runtime/scaffold evidence and an explicit new fixed controller scope supported by the existing grant machinery. Its owner grant must bind the actual future task/source/immutable selection, config and prompt/schema hashes, exact executable/helper/policy and account/runtime identity, qualification expiry, edit/permission bounds and completion policies. Those values must be prepared and verified, not copied from C4 or invented here.

The requested invocation is exactly one `implementation_worker` / `implement` / `candidate_proposal`, `codex_cli_v1`, OpenAI, `gpt-5.6-luna`, local-account subscription billing, no API credential references, a maximum 180-second deadline, one invocation, zero retries, zero fallback and zero revisions. The existing greeting fixture permits edits only to existing `greeting.py` and `test_greeting.py`; README, creation/deletion and model-owned Git/completion authority remain prohibited. Reservation, pre-release authority, no-redispatch, `account-native-retirement/v2`, `candidate-empty-mount-scaffolds/v1`, capture, contained acceptance and exact WorkerOutput handoff must all remain bound to that invocation. It stops before real review, integration or DONE.

## Fully live review/integration/DONE readiness

| Requirement | Decision | Additional prerequisite |
| --- | --- | --- |
| Actual independent real reviewer adapter | BLOCKED | Only the existing OpenAI native adapter is implemented in this composition; catalog placeholders are not usable independent reviewers. |
| Genuine contributor/reviewer independence | BLOCKED for a live run | Must resolve an available independent real identity from the persisted implementation contributor; no invented alias/group or mock substitution. |
| Review-specific authorization | BLOCKED | Existing writer grants authorize candidate proposal, not review. A separately bounded reviewer grant and contract are required. |
| Exact-candidate live review qualification | BLOCKED | Reviewer capabilities, profile/account/billing and exact candidate SHA must be qualified independently. |
| Live integration and DONE | BLOCKED | Requires actual authorized independent review and the existing exact-SHA integration/DONE evidence. Offline DONE and FAKE writer tests do not establish this. |

No remaining live reviewer or integration workflow was implemented. Production defaults remain unchanged.

## Final integrity and stop boundary

`postflight.json` revalidated the current kernel, applicable qualification, exact executable/helper/policy, final tested code binding and original official CLI. The new qualification is still byte-identical to the successful probe record. The October 23 qualification is unchanged. All **20 historical allowance files across three controller roots** retain their original hashes, sizes and modes (`historical-controller-after.json`). Qualification authority/runtime scans and ordinary scaffold, retirement, candidate-check and C1 postflight all passed; the demonstration verifier reopened contained completion evidence rather than accepting exit zero alone. Evidence hashes are retained in `artifact-hashes.json`.

Zero real model/API calls, generation turns or resumes occurred. Native initialization remained non-generating; all account layouts used for probes were generated fixtures. No real account credential store was accessed or changed. No live allowance was created, consumed, reused, refunded or reset. No executable was rebuilt, replaced or installed; no AppArmor, Bubblewrap, global environment, dependency, production activation, frozen contract, schema or task-file authority changed.

`git diff --check` passed. The focused changes and this report are committed together on `integration/mvp-foundation`, with a clean post-commit tree and no push. The final response provides the actual owning commit. The restored offline baseline does **not** satisfy the separate current-account, generation qualification and explicit invocation-authorization prerequisites above, or the additional independent real-review/DONE requirements.
