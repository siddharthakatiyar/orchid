# Phase 2D3.3 — matching Code Mode host and supervised implementation

**SUCCESS.** The matching runtime executed real Code Mode tools; exactly one new supervised invocation produced an independently accepted candidate and ordinary WorkerOutput. The task remains RUNNING before review or integration.

## Starting state and retained authority

The starting HEAD was `a8700f85f9857e8b21a186bcf6fccf8085bc0a88`. Work continues on `integration/mvp-foundation`, from a clean tree, ordinary UID/GID 1000, kernel `7.0.0-38-generic`. The D3.2 report-owning commit and its consumed grant remain historical. This phase does not reset or replay that trial.

D3.2 completed one real remote turn, but its native stream reported `Code Mode is unavailable because failed to spawn code-mode host`; the expected staged sibling executable was absent. There were no edits, candidate commit or WorkerOutput. Its historical uncertain recovery state is retained unchanged.

Evidence is retained at `/home/<USER>/.orchid-d33-20261027`; initial native proof roots are under `/dev/shm/od33`, and refreshed prerequisites plus the real trial are under `/dev/shm/od33-29`. Durable copies of the final proofs, trial and controller are in `retained-native` and `retained-controller` beneath the evidence directory. The owner instruction SHA-256 is `3893cdada887a1502f00f33065a428716346941881247c7bdee6be137d1e8e50`. `historical-before.json` indexes 1,700 historical files/symlinks before this phase.

## Exact build and pair

The pinned `codex-rs/code-mode-host/Cargo.toml` defines the separate package and binary `codex-code-mode-host`, entry `src/main.rs`, version 0.153.4, with no feature override. The reviewed patched source is commit `3d2ee51ca2d5db578f328aa75e20aa22c0197c9a`; corrected Cargo.lock SHA-256 `a2cb91dfb2e8112bc81d05158fa00b9698e2df8cc1ae0547b5dc5606a44904d3`; descriptor patch SHA-256 `3cf353d076b5a8e55f44128947e4ec2b635dbc37404b2add57dc6c28859b3e35`. Source inspection before and after the build was identical.

Exactly one build was run:

```
cargo build --frozen --release --target x86_64-unknown-linux-gnu -p codex-code-mode-host --bin codex-code-mode-host -j2
```

It used the retained Rust 1.95 toolchain, private Cargo home, disk target, private TMPDIR, original release configuration and pinned local V8 archive/bindings from the reviewed CLI build manifest. Exit 0; Cargo reported 5m55s, tracked outer operation 362.07 seconds. No dependencies, lockfile, patch, system packages or main CLI were changed. The host build manifest digest is `d3424c2da96a3871aeb277fd295d9d5b3380834a82357b035e38365246a04c72`.

The byte-verified host was copied, without a symlink, to `/home/<USER>/.orchid-codex-descriptor-20260922/staged/bin/codex-code-mode-host`: SHA-256 `4811033bfe264a66c641bb813a8bd472e408070819418046692349d6ef330283`, 172,154,496 bytes, owner/group 1000, mode 0700. `readelf -h -l -d` identifies x86-64 ELF, interpreter `/lib64/ld-linux-x86-64.so.2`, dynamic dependencies `libgcc_s.so.1`, `libm.so.6`, `libc.so.6`, and `ld-linux-x86-64.so.2`; no `ldd` was used. V8 and ICU data are linked into the host; startup and JavaScript execution required no adjacent downloaded assets.

The sibling staged CLI remains SHA-256 `b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1`. Its original build manifest remains `ce5f5e2189bb75d3cf7bca92d75893e326a85c397f6605c9c907fbfe1559818f`. The pair is recorded in `docs/phase2d3_3_runtime_pair.json` and independently checked by the native selector.

## Launch contract and containment coverage

`InstallContext::code_mode_host_program` resolves this unpackaged staged installation to the sibling host. `ProcessOwnedCodeModeSessionProvider` starts it with piped stdio and a separate process group. The protocol uses little-endian length-prefixed JSON, V1 negotiation, explicit session open/execute/shutdown and delegated tool requests. Default startup uses stdio and does not enable telemetry listeners. The host runs parent-side; it is not itself a Bubblewrap command. V8 executes JavaScript and tools delegate back to the CLI's command dispatcher.

No new worker filesystem grant was necessary: the parent can execute its verified sibling, while sandboxed commands retain the existing exact-CLI-file projection. HOME, staging directories, Cargo/cache/build roots and credential/authority storage are not broadly granted. The existing native setup PATH and restricted worker PATH remain separate. Bubblewrap and AppArmor identities and effective enforcement remain required.

A direct V1 test passed handshake, `text(2 + 3)` yielding `5`, session shutdown and exit 0. The integrated offline probe then called a fixed tool through the actual host protocol. Its trusted delegate used the existing CLI `sandbox` builder, not hand-built Bubblewrap argv, to run one fixed local Python command. The command succeeded, read permitted source, wrote private TMPDIR, denied source writes and account/authority/sibling/shared-temp reads, and reported no extra setup descriptors. Both host and command exited and their process groups were empty.

This is **direct host-protocol coverage with a CLI sandbox delegate**. It is not a non-generating execution of the CLI's model-initiated Code Mode dispatcher. No such established endpoint was found in the pinned CLI; the actual model-to-host/tool relationship is reserved for the sole authorized trial. No preliminary generation was used.

## Qualification and recovery

The current suite adds `review_code_mode_host_protocol` to the previous 38 probes. Pair path/hash and build identities are bound by launch policy; exact file ownership, executable mode, capabilities and content are checked before selection. Offline qualification remains `offline_contained_checks`, and account remote-verification/generation-readiness fields remain false. Historical v5/v6 records retain their original probe interpretation and cannot satisfy the new suite.

Future terminal blocked/admission failures receive a prospective `terminal-failure` record only after verifying retained proposal, transport stream, completed turn, managed completion, runtime retirement/postflight, source and snapshot. Restart reopens that evidence into ordinary `worker_blocked` or `worker_failed` results, preserving native timestamps, streams and usage. It never creates a successful WorkerOutput, candidate acceptance or retry. Without that marker or complete evidence, existing uncertain handling remains in force. The public capture/admission proposal verifier still rejects blocked proposals.

## Verification evidence

The current 39/39 qualification was published at `2026-10-29T14:16:11.807003+00:00`, expires `2026-11-28T14:16:11.807003+00:00`, and took 180.53 seconds. The earlier final-code qualification passed on October 27 in 180.83 seconds; it was archived before this refresh. After the pause, account-status evidence exceeded its 24-hour limit, so all applicable non-generating prerequisites were refreshed in a new directory before release. It binds the final recovery and historical-suite interpretation code. An earlier 39/39 development run is retained separately; an intermediate refresh correctly rejected a changed implementation binding while the historical-suite correction was being completed. Neither earlier run authorizes the trial.

| Check | Observed result |
| --- | --- |
| Host identity/startup/protocol negative controls | 12 passed |
| Qualification, reviewed selection and host controls | 115 passed |
| Fixed runtime-pair grant and terminal recovery | 20 passed; 26 unrelated cases deselected in this targeted command |
| Original truth slice, independent command | 11 passed |
| Generated and selected-account runtime proof | Exit 0; 65.11 seconds; zero generation; no scan findings |
| Selected-account zero-turn retirement | Exit 0; 10.93 seconds; helper absent after orderly shutdown |
| Ordinary operational scaffold proof | Exit 0; 11.27 seconds; no maintenance-only substitution |
| Full regression suite | 1,402 passed in 3,227.66 seconds (53m47s), no skips or xfails |

The full suite includes the cases deselected by the earlier targeted command. No tests were changed to skip, xfail or weaken an assertion. Native probes do not establish general remote model eligibility.

## Fresh authorization and real execution

The fresh task is `D33-0001`, operation `exec-D33-0001-1`, under `/dev/shm/od33-29/trial`. Source base SHA is `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2`; immutable source manifest SHA-256 is `a1b5180c493a7d05ba3ce16dd969d801c00bf8fa6692cef115848a8a49a8ce29`. The selected snapshot is `cfgsnap-v1-e94ea49dee4c8cf5b05e9c4022c0a1f645ed92f3da566444f28419ee65312f63`. The editable source is `trial/candidate/exec-D33-0001-1/editable`; the assigned worker checkout is `trial/candidate/assigned/D33-0001-exec-D33-0001-1`.

The fixed grant `phase2d3-3-runtime-pair-20261027` was newly issued on October 29; its identifier retains the phase preparation date. Authorization SHA-256 is `a456103a9ac85e247b4222d4ee3501af74c9dc79196b1177f1f37653b9064eca`. Its full binding is retained in `trial/pre-dispatch.json` and the immutable controller authorization. It binds the actual task, source, snapshot, prompt/schema, scaffold, account runtime, complete pair, qualification and 180-second deadline. The preflight record verified final tested implementation hashes and absence of both grant and trial before release.

Exactly **one** real `gpt-5.6-luna` invocation ran through the configured supervisor, RestrictedCandidateExecution and real CodexCliAdapter, with OpenAI local-account subscription billing. There were zero preliminary generations, retries, fallback calls, automatic revisions or reviewer calls. `disposition.json` records `actual_dispatch_count: 1`, `managed_release_observed: true`, `process_state: succeeded`, and `allowance_reusable: false`. No permanent remote eligibility was inferred from this success.

The real session is `<CODEX_THREAD_ID_8>`, turn `<CODEX_THREAD_ID_9>`. The native stream has one `turn.completed`, input tokens 27,245, cached input tokens 17,408, output tokens 990, reasoning output tokens 194; reported cost is null. Managed execution timestamps are `2026-10-29T14:21:43.856950+00:00` through `2026-10-29T14:22:29.962929+00:00`, exit 0. The full controller took 298.48 seconds including preparation, candidate checks and recovery; this is not the generation duration.

The retained native session confirms two actual Code Mode `exec` calls, with paired successful outputs:

1. `tools.exec_command` inspected the three assigned source files using `ls` and `sed`. The structured native command event reports exit 0 and the actual file contents.
2. `tools.apply_patch` updated `greeting.py` to return `Hello, {name}!` and changed the owned test expectation. The Code Mode call completed; native file-change events and independent capture confirm the two updates.

This establishes actual CLI-to-host model-initiated execution beyond the earlier direct protocol proof. The model did not execute tests and accurately reported an empty `tests_run`. Its final proposed response is retained with SHA-256 `042beeecb353ec733402058ff6c87c28b6019d4686d5e0343cfdc9ee91763aea`. Raw tool events and the session are retained in `real-code-mode-calls.json` and `real-native-session.jsonl`; the latter SHA-256 is `baa14dd5e16dc44db9a58daebc172738c3d4e352ce91ff3dcef33834cc7cae5d`.

## Candidate, acceptance and completion boundary

Trusted capture SHA-256 is `4d4e1a3032c610b5c8302ee44f3415eb45de204cd75fe9e7e3cd67e7af9542d5`. Admission accepted exactly `greeting.py` and `test_greeting.py`, with no violations, additions, deletions or mode changes. README remains unchanged. Orchid's trusted finalizer, not the model, created candidate commit **`b8473299e29c34d372f8fa3e859edd4f0b6b922e`**.

Both `editable-unit` and `independent-acceptance` passed in contained mode with exit 0, bound to that candidate SHA and verification eligible. Their check SHA-256 values are respectively `e538362abc1e49fb68e7c10a54bbcd680b341b98004a1c75dfa1b634fcb147c5` and `eadf1a8a8b527f2094dfa5c227239523f7cbaeef41d2a41094db377e85659f97`. No independent checks were weakened or replaced by the model's report.

The ordinary completion bridge verified the assigned worker branch and produced schema-valid WorkerOutput SHA-256 `b1a68b1ded6fd1da739b9158df1b2702e3ee75ddf152d405dd28834bbfc9d723`. Persisted execution status is `succeeded`, `uncertain: false`, with observed head equal to the candidate. Supervisor state is **RUNNING**, one implementation execution, zero reviews, no integration result and no MARK_DONE action. The fixture's main branch remains at the original base SHA.

Same-process restart recovery passed. A separate Python process then reopened the persisted evidence twice through the existing supervisor entry point with an empty adapter registry and a factory that raises if preparation/dispatch is attempted. It recovered the identical normalized completion, verified the completion bridge, and confirmed exactly one provider invocation and byte-identical grant records. This was non-generating reopening, not a second implementation attempt.

## Retirement, preservation and final checkpoint

Independent reopening validated managed completion and the v2 native retirement receipt, SHA-256 `b210fb1690131d05523f87b55752b27374942b0039e4a5b493b8f26c3e97ec1d`. There were no runtime findings; the attributed helper was absent after verified whole-job completion. Scoped account/authority scans had no findings. Own non-generating scratch was retained, removed and its receipts reopened successfully.

Final postflight passed: all 1,700 indexed historical files/symlinks and the separately indexed D3.2 real session remained unchanged. The tested launch/execution/controller source hashes were unchanged after release. The staged CLI and original build manifest, active official CLI, Bubblewrap and AppArmor policy retained their expected identities. The official CLI SHA-256 remains `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`. The new host is the only added native executable; no active installation was replaced.

The blocked-response recovery correction is covered by focused blocked/admission, incomplete-completion and uncertainty tests and the full regression. The real trial exercised successful recovery; it did not supply a second live blocked-response experiment. D3.2's historical failed/uncertain outcome was not rewritten.

`git diff --check` passed. Final HEAD is the commit containing this report, titled `feat(orchid): complete code mode runtime and verify real candidate handoff`; its full SHA and post-commit clean-tree observation are recorded outside the repository in `/home/<USER>/.orchid-d33-20261027/final-checkpoint.json` to avoid a self-referential commit hash. The branch remains `integration/mvp-foundation`; no push was performed.

There is no blocker to the authorized implementation checkpoint. Real review, integration and DONE remain unperformed and require a subsequent authorized phase. The one-use grant is exhausted and must never be reused.
