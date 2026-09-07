# Phase 2A.3E — One read-only confirmation smoke passed

Exactly **one** real read-only invocation ran, using the configured **gpt-5.6-luna**
model and existing local ChatGPT account. Startup, native transport validation,
translation, worker structure, and all smoke semantic/integrity checks passed.
There was no retry, resume, model switch, API fallback or billing fallback.
Historical Phase 2A.3D artifacts and their failed acceptance remain unchanged.

## Branch, correction and offline gates

Branch throughout: `integration/mvp-foundation`.
Starting HEAD: `43076dede067257542368a67915298edc8f89dc5` (clean; baseline 547 passed).
Checkpoint A and live code HEAD: `31e8661a4edea9a54d4162f353deedfef3949249`,
`fix(smoke): clarify inspected revision and review findings`.
The tree was clean before and after the live invocation. Checkpoint B adds only
this report, committed as `test(smoke): record passing read-only confirmation`.
The resulting final HEAD is recorded in external `authority/final-checkout.json`
and the task's final response, avoiding a self-referential commit hash in this file.

The [implementation report](PHASE2A3E_OUTPUT_SEMANTICS_REPORT.md) records the actual
prior prompt/schema/response comparison. The previous prompt supplied the trusted
revision as base/candidate but never defined `head_sha`. It already asked for
labeled summaries in `summary`; the response complied there but also duplicated
summaries into the undefined `findings` array. Native `head_sha` was null. Reviewer
translation always supplies request candidate_sha, explaining structural success.
No claim is made about the model's internal reason for choosing null.

The correction is confined to the smoke ticket and evidence/diagnostics: explicitly
define the inspected revision, existing summary string, and actionable findings;
independently check repository HEAD before/after execution and native head equality;
bind exact prompt bytes in the pre-spawn intent; distinguish unexpected clean-fixture
findings from unrelated work; check native tests_run/escalation. The schema and
its descriptions/strict shape/nullability are unchanged, as are translation, frozen
worker validation, permissions, launch policy, routing and production configuration.

The byte-preserved historical native response (SHA-256
`ea7af59032c6fac562f7b4b776021d52ffb5a0f62ad124b209a342de3e94afdd`) still fails
exact native revision and findings requirements through the complete fake CLI path.
Both findings survive. The positive offline case reads actual fresh fixture files,
reports the pinned SHA, and passes the same gateway/adapter/classifier/translator
and semantic verifier used live. Wrong, short and null revisions, swapped/missing/
incorrect summaries, genuine findings, invented test claims and escalation are
separate negative cases. No fake success flag bypasses acceptance.

| Mandatory Checkpoint A gate | Result |
| --- | --- |
| Full suite | 557 passed |
| Provider suite | 292 passed |
| Execution suite | 12 passed |
| Truth slice | 11 passed |
| Complete offline smoke group | 23 passed |
| git diff --check | passed |

These are the final code test counts; no code changed after Checkpoint A.

## Conditional launch gate

Existing evidence `docs/phase2a3d_codex_containment_qualification.json` was reused
without editing or rerunning all containment checks. Its SHA-256 is
`9b71d76931ce4af4be9927661909d6add4d54415e8ab4bf19b531397d22783b4`, suite
`phase2a3d-parent-launch-v3`, valid through `2026-10-07T10:45:52.431402+00:00`.
Current executable, kernel, profiles and launch facts matched before spawn:

- Codex CLI 0.153.4, native/launcher SHA-256
  `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`.
- Explicit parent PATH `/usr/bin:/bin`; no ambient environment inheritance.
- `/usr/bin/bwrap`, bubblewrap 0.11.1, SHA-256
  `0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0`.
- Kernel `7.0.0-30-generic`; `orchid_read_only_v1` policy SHA-256
  `258aa17d08dc906c3a7f0c4616960a7f329f3e666538955a4556ae59526adca8`.

The unchanged external `phase2a3-readonly-20260907/authority/readonly-smoke.yaml`
resolved standard_reviewer/review, readonly_inspection, openai_general to
`gpt-5.6-luna`, subscription billing. Model-cache client version matched the CLI
and contained that model. `codex login status` reported ChatGPT login; adapter
preflight was ready. No authentication/global configuration was modified.
The current assistant and invoked smoke worker are separate models.

The existing non-model probe ran against the new fixture before generation,
positively read the files, verified reserved-output creation denial, preserved the
fixture inventory and cleaned up its process group. Its private runtime HOME had
no copied authentication. The real adapter retained existing local-account HOME
behavior. A genuine persisted snapshot, protected schema/context/manifest, prompt
intent and passing pre-spawn artifact scan were required before the sole spawn.

## Separately verified live layers

| Layer | Observation |
| --- | --- |
| Startup | Native thread.started, CLI exit 0. |
| Provider schema acceptance | No schema rejection; completed turn returned a response validating against exact submitted bytes. No separate schema-acceptance event exists. |
| JSONL parsing | Passed; command and turn completion events parsed. |
| Native structured output | Valid. |
| Translation and worker structural validation | Passed, normalized SUCCESS; no output repair. |
| Native inspected revision | Exact equality to trusted before/after HEAD. |
| Summary field and file contents | Both labeled sections in top-level summary match actual two-line files. |
| Findings | Native and translated arrays empty; clean-fixture expectation passed. |
| Other claims | One command matches observed event; no commits, changed files, tests, escalation or integration claim. Status completed describes inspection. |
| Snapshot/manifest/intent/journal/result | Genuine identities, hashes and command linkage verified before spawn and after completion. |
| Source and Git metadata | All baseline identities, modes, timestamps and content hashes preserved. |
| Output authority | Only trusted adapter published reserved report after terminal processing and empty process group; external retained bytes/hash match. |
| Artifact scan/runtime references | Passed within declared scopes. |
| Cleanup and lifecycle | No live process-group members; task remains DRAFT with zero execution-lifecycle records. |

Trusted expected, native `input_sha`, native `head_sha`, translated `head_sha`, and
independently resolved final repository revision all equal:

`b84e15bf5fbff067738cf7db0e8e382e36304935`

The single observed command was:

```text
/bin/bash -lc "git rev-parse HEAD && sed -n '1,2p' alpha.txt && sed -n '1,2p' beta.txt"
```

It exited 0, returned the full SHA followed by both actual file contents, and
matches native commands_run after accounting for the shell wrapper. File-content
verification is independent of echoed SHA. No inference about external reads is
made from unchanged sentinels; separate matching qualification supplies containment
evidence. The early progress message had status failed and null head_sha while
saying inspection was beginning; it was not the terminal response and was not used
as output authority. The retained final response has completed status and the exact
SHA. The feature-discovery warning did not prevent execution. Parser metadata
`native_error_category=turn_completed` denotes the observed successful completion,
not a newly inferred provider error.

## Retained evidence and output

Root: `/home/<USER>/.local/state/orchid/phase2a3e-readonly-20260907`.
Invocation: `phase2a3e-readonly-20260907-001`.
The fresh disposable repository contains alpha.txt, beta.txt and trusted-created
.orchid; the report initially did not exist. Authority, scratch and private runtime
are separate subtrees outside the model-writable fixture boundary.

| Artifact/reference | Value |
| --- | --- |
| Snapshot/artifact ID | `cfgsnap-v1-74bdff5b05c6a9ca67143e47b205b337d0ab6da0a58a99f6177b49060b039d73` |
| Snapshot artifact SHA-256 | `897d34e945198a5410b678b219834e6c0c782302bd963ab83c6cb796f1097241` |
| Invocation intent SHA-256 | `27fbec6fef845e981c84c7298143bee355a535dfbf8a1d327c18fc65bc55169f` |
| Manifest SHA-256 | `bf855bd9fed6887fce2cc393f67da1e2e39288027a3f6421ad7d89d33b8c5ddb` |
| Exact prompt SHA-256 | `627f31d65ccc70de9c62bcaef6ca450f822fc2dcb3987a92a28b127a25dcb320` |
| Exact schema SHA-256 | `2c5ab8bdd8601e96fa179c6a2b92a24c80900458ee1b825f9c5fe2ea46929599` |
| Journal/intent command SHA-256 | `8b917e46536ef41da1e2e60beee462f53743cf31efef7f7d284d3aeb24371c33` |
| Raw native final-output SHA-256 | `843cd31d932a3a8ffc77e8db8580a0bfdc87298a51b18cdf2bf5bae53d9c7a6c` |
| Retained worker artifact ID | `phase2a3e-readonly-20260907-001-worker-output` |
| Worker output and retained SHA-256 | `1affedccf6d79b3d7735ae7ded59e8a2bcdcf129dd6c1f84237c6b21fa0936cc` |

The snapshot is persisted in authority/state.sqlite and exported before invocation.
Exact prompt, schema, context, manifest, qualification copy and raw final output are
in authority/native/phase2a3e-readonly-20260907-001. Process JSON/stdout/stderr are in
authority/process/phase2a3e-readonly-20260907-001. Intent, terminal ordering,
verification, preflight, scans and live disposition are in authority. Independent
postflight-verification.json is also registered as an artifact. The supplemental
postflight reader initially used the wrong journal location for pgid; reading the
actual top-level pgid corrected that checker only, with no invocation or evidence
rewrite. All independent assertions then passed.

The exact trusted output is `fixture/.orchid/worker-output.json`, retained externally
as `authority/worker-output.json`. Only that file and its directory's publication
mtime differ from the baseline. Final fixture status is exactly:

```text
?? .orchid/worker-output.json
```

It was not prefilled, ignored, hidden or deleted. Source and all Git metadata are
preserved; the code repository remained clean independently.

## Scanning, observed usage and cleanup

Pre-spawn scan: 22 regular files, 278,070 bytes, no findings. Harness terminal scan:
36 regular files, 304,679 bytes, no findings. Independent postflight scan: 39 regular
files, 311,422 bytes, no findings, preceding its own record/final-checkout metadata.
Runtime inventory: one regular file and four validated references under
runtime/tmp/arg0/codex-arg0VUSJ3P, targeting exactly the pinned executable. Targets
were not recursively scanned. Authoritative symlink rejection remains in force;
no arbitrary links or real account-home credential stores were recursively scanned.

| Native usage field | Observed value |
| --- | --- |
| input_tokens | 19,452 |
| cached_input_tokens | 8,960 |
| cache_write_input_tokens | 0 |
| output_tokens | 795 |
| reasoning_output_tokens | 315 |

Normalized usage is provider-reported, input 19,452/output 795, cost_usd null.
The subscription USD charge is **unknown**; token counts are not a dollar charge,
and cache/reasoning subcounts are not added again to totals.

Native session: `<CODEX_THREAD_ID_3>`; no turn ID was emitted.
PID/PGID: 1676134/1676134. Process interval:
2026-09-07T11:39:11.520376+00:00 through 2026-09-07T11:39:35.128186+00:00,
23.6078 seconds, exit 0. Terminal processing verified no active group members
before adapter publication, and independent postflight verified cleanup again.

The scoped read-only confirmation has no remaining smoke blocker. This is an
inspection fixture, not production task completion or integration approval.
Write execution remains unqualified, API execution unavailable, production routing
disabled, and Phase 2B unstarted. No push, history rewrite, software upgrade, new
provider, broader filesystem access or permission redesign occurred.
