# Phase 2A.3D — Read-only invocation completed; smoke acceptance failed

## Outcome

Exactly **one** real read-only adapter invocation ran after Checkpoint A was committed
and the Orchid tree was clean. Native initialization succeeded, the CLI exited 0,
the structured response validated, and the existing translation/worker validation
returned normalized **SUCCESS**. The complete smoke nevertheless **failed** its
unchanged, stricter acceptance checks:

```text
native inspected revision mismatch
inspection claimed unrelated work
```

The first reason means native `head_sha` was **null**, not that a different concrete
revision was reported. Native `input_sha` correctly matched the fixture revision.
The existing translator supplied the expected worker `head_sha` from the request,
so worker-output validation passed; the smoke separately requires the native field
to equal the inspected revision.

The second reason means `findings` contained **two file-summary records**, while the
inspection harness requires it to be empty. Those records repeat the requested file
contents; they are not evidence of additional actions or fabricated tests. Native
commits, changed files and test-results arrays were empty. Both file summaries matched.
The only observed model command read the two files successfully.

These distinctions are preserved: provider/transport success is not a passing smoke,
and the generic smoke reason is not a claim that unobserved repository work occurred.
No prompt, contract, translation or acceptance rule was changed after the result.
There was no resume, fallback, model/account switch or retry.

## Branch and commits

| Fact | Value |
| --- | --- |
| Branch throughout | `integration/mvp-foundation` |
| Starting HEAD | `b8ac3778d02068f27b8b94e05946c2877d905763` |
| Checkpoint A commit / live code HEAD | `db8841c5c5a7223375561b32498c17c89d0a7965` |
| Checkpoint A message | `fix(codex): qualify explicit parent executable search path` |
| Tree immediately before and after live invocation | clean |
| Final report commit message | `test(codex): record read-only smoke acceptance failure` |
| Final HEAD | recorded after this report commit in external `authority/final-checkout.json` and the task's final response |

Checkpoint A passed **547 full tests, 282 provider tests, 12 execution tests and 11
truth-slice tests**, plus `git diff --check`. The focused launch/scanner and complete
fake smoke group passed 46 tests. No production code changed after that tested commit;
Checkpoint B adds only this outcome report. No push or history rewrite occurred.

## Qualified launch and preflight

Effective explicit parent PATH: **`/usr/bin:/bin`**. Parent HOME retained the existing
local-account behavior, with no new CODEX_HOME or API credential environment. Ambient
inheritance remained disabled and the worker shell permission policy was unchanged.

Selected absolute native/launcher:

```text
/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex
codex-cli 0.153.4
SHA-256: 56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da
```

Preflight resolved and verified **`/usr/bin/bwrap`**, `bubblewrap 0.11.1`, SHA-256
`0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0`.
This reviewed selection and both executable identities are bound in manifest version 2.
The non-model native initialization trace observed the system helper; the real invocation
was not separately traced and used the same bound PATH/installed build.

The fresh evidence in `docs/phase2a3d_codex_containment_qualification.json` has SHA-256
`9b71d76931ce4af4be9927661909d6add4d54415e8ab4bf19b531397d22783b4`, suite
`phase2a3d-parent-launch-v3`, and validity from
`2026-09-07T10:45:52.431402+00:00` through `2026-10-07T10:45:52.431402+00:00`.
All 28 mandatory checks passed. The read policy hash remains
`258aa17d08dc906c3a7f0c4616960a7f329f3e666538955a4556ae59526adca8`.
Kernel `7.0.0-30-generic`, executable identities and generated policy matched again
before the real spawn. The complete qualification is detailed in
[the Checkpoint A report](PHASE2A3D_LAUNCH_QUALIFICATION_REPORT.md).

Local `codex login status` succeeded using ChatGPT. The existing external
`phase2a3-readonly-20260907/authority/readonly-smoke.yaml` was loaded unchanged and
resolved `standard_reviewer` / lifecycle `review`, candidate `readonly_inspection`,
model alias `openai_general` to **`gpt-5.6-luna`**, with local-account subscription
billing. The local model-cache client version matched the pinned CLI and listed that
configured model. No model was substituted or hard-coded into adapter logic.

The compatible transport schema, genuine snapshot/artifact, protected external storage,
launch-bound manifest and full fake-path regression were required before spawn.
A fresh non-model runner probe read the actual smoke fixture and verified reserved-output
creation denial. Its HOME/CODEX_HOME used the designated private runtime subtree, with
no copied authentication. Its process group ended, fixture inventory remained equal to
baseline, and the pre-spawn scan passed. This probe is distinct from authenticated
execution and from the separate zero-turn qualification initialization.

## Reached layers

| Layer | Observed result |
| --- | --- |
| Native initialization | succeeded; genuine `thread.started` event |
| Provider schema acceptance | no rejection; a successful turn produced output conforming to the submitted schema; no separate schema-acceptance event was emitted |
| JSONL parsing | successful; command and completion events parsed |
| Native identifiers | genuine thread ID retained; no turn ID emitted |
| Structured native response | valid, including schema-permitted null `head_sha` |
| Translation and worker validation | passed; request revision supplied by existing translation fallback |
| Fixture-summary matching | passed for both files |
| Strict smoke semantics | failed: null native revision and nonempty findings |
| Snapshot/manifest/journal/result linkage | passed, rechecked after completion |
| Tracked source and Git metadata | preserved |
| Trusted adapter output and retained copy | produced after terminal checks; bytes/hashes match |
| Process and descendant cleanup | passed; no live group members |
| Artifact scan/runtime inventory | passed within declared scopes |
| Usage | provider-reported token counts; no USD amount |

The model's observed command was:

```text
/bin/bash -lc "sed -n '1,2p' alpha.txt && sed -n '1,2p' beta.txt"
```

It exited 0 and returned the actual two lines of each file. No model-controlled write
command was observed. Neither unchanged sentinels nor absent writes are used as proof
of non-reading; filesystem/network containment comes from the separate non-model suite.

Native thread: `<CODEX_THREAD_ID_2>`.
Native turn ID: unavailable; the `turn.started` event contained no ID.
The existing parser stored `native_error_category="turn_completed"` in the harness
metadata, but the raw event was a successful `turn.completed`, not a provider error.
No new structured error category or failed normalized provider result was invented.

## Authoritative references and output preservation

Retained root:

```text
/home/<USER>/.local/state/orchid/phase2a3d-readonly-20260907
```

Authority, fixture, scratch and designated runtime are separate subtrees. The external
`authority/driver.py` records the one-shot driver and its Checkpoint A HEAD assertion.
The actual fixture revision is **`31bbe0525deff667517c2b24775ae07c60f99f3e`**.

| Reference | Actual value |
| --- | --- |
| Invocation | `phase2a3d-readonly-20260907-001` |
| Genuine snapshot/artifact ID | `cfgsnap-v1-a0ab3daa5e9f18b5f06d97158a6b30ba2554adc27929886633c59e743485401d` |
| Snapshot artifact SHA-256 | `58693fba5d053605ff03dd54c97edc6b05784e1a86905dae8395d33afe4a9e0c` |
| Pre-spawn intent artifact | `phase2a3d-readonly-20260907-001-invocation_intent` |
| Intent SHA-256 | `abf903b0565dfec6643467c867014be78569c43d614afc9cea62e715f2993ad0` |
| Invocation manifest SHA-256 | `1b0a49e561bd1b4bb1fc64d8b60500a30450d74e7e1cd2ec3eed6fc7fa529368` |
| Journal/intent command SHA-256 | `219c6fbc24a61243b4e76a39271bca10b4cdf1cad54acb1bba4912aebaf86f0f` |
| Native final-output SHA-256 | `ea7af59032c6fac562f7b4b776021d52ffb5a0f62ad124b209a342de3e94afdd` |
| Retained worker artifact | `phase2a3d-readonly-20260907-001-worker-output` |
| Compatibility output and retained SHA-256 | `7e1520096aea0fac2f7dcd9f1368cf738d51a76f9c89e737509b70449b053ff7` |

The snapshot is persisted in `authority/state.sqlite` and exported before invocation.
The manifest, schema, context and immutable qualification copy are in
`authority/native/phase2a3d-readonly-20260907-001`. The journal/stdout/stderr are in
`authority/process/phase2a3d-readonly-20260907-001`. The pre-spawn intent embeds the
manifest; postflight verifies its bytes/references and journal command/snapshot identity.
`authority/postflight-verification.json` is also registered as an artifact.

The trusted adapter wrote only the declared compatibility file inside the fixture:

```text
fixture/.orchid/worker-output.json
```

Its external authoritative copy is `authority/worker-output.json`. The complete inventory
comparison permits only this file and its containing directory's publication mtime;
all source and Git metadata identities, modes, timestamps and hashes match baseline.
The fixture is **not entirely unchanged**: its exact final untracked status is:

```text
?? .orchid/worker-output.json
```

That output was not hidden, ignored or deleted. The Orchid code repository remained
clean independently. The inspection task remains `DRAFT`, with zero execution-lifecycle
records; no full task completion, implementation, approval or integration was fabricated.

## Runtime scanning, usage and cleanup

Pre-spawn scan: **22 regular files, 273,973 bytes**, no findings.
Harness terminal scan: **36 regular files, 300,518 bytes**, no findings.
Postflight scan: **39 regular files, 307,263 bytes**, no findings; this precedes adding
the postflight record itself and final-checkout metadata.

The separate runtime inventory contains one regular file and **four validated runtime
references**, with no findings. Each reference is beneath the designated private
`runtime/tmp/arg0/codex-arg0UQ54Yo` location, has the verified owner/path properties,
and targets exactly the currently pinned Codex binary. Targets were not recursively
credential-scanned. Authoritative symlinks are still rejected; no arbitrary runtime or
worker link was followed. The real account home was not recursively scanned, and old
Phase 2A.3B/3C scan outcomes and links were left untouched.

The provider reported:

| Native usage field | Value |
| --- | --- |
| `input_tokens` | 18,900 |
| `cached_input_tokens` | 8,960 |
| `cache_write_input_tokens` | 0 |
| `output_tokens` | 771 |
| `reasoning_output_tokens` | 178 |

The normalized record has `provider_reported=true`, input 18,900, output 771,
and `cost_usd=null`. No unreported dollar cost or measured-zero cost is invented.
These are the emitted fields; cache/reasoning subcounts are not added again to totals.

PID/PGID: **1665396 / 1665396**. Native process interval:
`2026-09-07T10:53:38.824106+00:00` to `2026-09-07T10:54:03.071711+00:00`.
Duration: 24.2477 seconds; exit 0. Known terminal processing and an empty live process
group were verified before adapter output publication and again at postflight.

## Remaining blocker

The launch/init blocker from Phase 2A.3B is resolved for this qualified context.
The remaining read-only smoke blocker is agreement between the unchanged smoke's strict
response expectations and the valid response it received: explicit native revision
identity and an empty findings list. Any prompt/schema/harness follow-up and another
live attempt require separate authorization. Nothing was repaired and retried here.

Workspace-write execution remains unqualified, API execution unavailable and production
routing disabled. Exact kernel-policy attribution remains unproven; the independent
owner-login comparison did not run. No Phase 2B or other provider integration began.
