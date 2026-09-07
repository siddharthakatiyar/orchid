# Phase 2A.3E — Read-only output semantics (Checkpoint A)

Starting branch `integration/mvp-foundation`, HEAD
`43076dede067257542368a67915298edc8f89dc5`, clean tree. Baseline: 547 tests passed;
Codex CLI 0.153.4; kernel 7.0.0-30-generic; `git diff --check` passed.
No model invocation occurred in Checkpoint A.

## Actual retained request and response

Inspected both Phase 2A.3D reports and the authoritative prompt, schema, native final
response, translated output, verification diagnostics, invocation manifest, fixture
baseline, and JSONL command events under:

`/home/<USER>/.local/state/orchid/phase2a3d-readonly-20260907/authority`

Native artifacts are in `native/phase2a3d-readonly-20260907-001`; process events are
in `process/phase2a3d-readonly-20260907-001`. The inspected revision was
`31bbe0525deff667517c2b24775ae07c60f99f3e`. Manifest SHA-256:
`1b0a49e561bd1b4bb1fc64d8b60500a30450d74e7e1cd2ec3eed6fc7fa529368`;
fixture baseline SHA-256:
`ca5610bc45413f39f30a38f17f41a21ce2a87516dac47a8b3a98844aecc4d8c6`.
The recorded command used `sed -n '1,2p'` for each file, exited 0, and returned
both actual two-line contents. These observations establish the emitted request,
not inferred wording from a planning document.

| Field | Frozen contract meaning | Actual emitted prompt/schema meaning | Native value | Translation | Smoke requirement | Mismatch |
| --- | --- | --- | --- | --- | --- | --- |
| `head_sha` | For review, must equal the request's candidate revision; completed outputs need a full SHA. A new commit is required only for implementation/revision roles. | Prompt supplied `base_sha` and `candidate_sha`, described inspection, but never defined `head_sha`; schema allowed string/null without description. | null | Reviewer translation always supplies request `candidate_sha`, even for non-null native values. | Native field exactly equals inspected revision. | Missing explicit field-to-inspected-revision mapping; no evidence the prompt defined it as a newly created commit. |
| `input_sha` | Full input Git revision. | Supplied as `base_sha`; schema string. | Correct full fixture SHA. | Exact input identity checked and preserved. | Correct input identity. | None observed. |
| `summary` | Nonempty worker summary string. | Explicitly requested `alpha.txt:` and `beta.txt:` labels and each file's actual two lines; schema nonempty string. | Correct labeled contents for both files. | Preserved as string. | Both file-specific sections match actual contents independently of SHA. | Placement was already stated and satisfied; descriptions were also duplicated into findings. |
| `findings` | Review-only list of finding mappings; structural validator does not classify issue semantics. | Prompt said not to invent findings but did not define them as actionable issues; schema was a generic dynamic-record array. | Two file-summary records. | Both decoded and preserved. | Clean fixture expects zero issues. | Ambiguous purpose allowed descriptions to be treated as findings. |
| `commit_shas`, `files_changed` | Actual commits and changed files; review does not require a commit. | No repository modification or invented commits. | Empty arrays. | Preserved. | Empty arrays for this inspection. | None observed. |
| `commands_run`, `tests_run`, `test_results` | Actual command/test observations; worker v1 has no separate `tests_run` slot. | Read-only inspection; no invented tests. | One actual sed command; both test arrays empty. | Commands decoded; tests_run validated but has no worker slot; test_results preserved. | Truthful commands, no product-test claims. | None observed; native tests_run now independently checked by smoke. |
| `escalation`, `status` | Truthful escalation and completion disposition; no integration approval. | Report actual inspection completion. | null, completed. | Escalation decoded without a worker slot; status preserved. | Completed inspection without unresolved escalation. | None observed; smoke now explicitly checks native escalation. |

The prior wording did not clearly connect the permitted read-only Git verification
method to `head_sha`. Its trusted revision was present, but echoing it alone never
proved file reading. There is no frozen-contract conflict: review already binds
`head_sha` to the reviewed candidate, which this fixture sets to its existing HEAD.
The prior native response remains a failed smoke, despite successful transport and
worker structure. Its old generic diagnostic did not prove unrelated work occurred.

## Focused correction

Only `codex_smoke.py` production code changed. The ticket objective now explicitly
maps `head_sha` to the trusted full existing revision, permits verification by
already-allowed read-only `git rev-parse HEAD`, identifies the existing top-level
summary string, and defines findings as genuine actionable issues. It allows an
empty list when no issue exists while requiring genuine issues to be reported.
It reinforces truthful command, test, change, escalation, and completion claims.
No fixture contents or expected summaries are included in the emitted prompt.

The transport schema and all its nullability, strict shape, and bytes remain
unchanged (SHA-256 `2c5ab8bdd8601e96fa179c6a2b92a24c80900458ee1b825f9c5fe2ea46929599`).
Field descriptions are confined to this inspection ticket; no global reviewer
behavior, translator default, worker validator, permission or launch policy changed.
There is no response repair, findings removal, severity downgrade, or normalization.

The harness independently resolves Git HEAD immediately before spawn and after
execution, compares it with the pinned candidate, and separately compares native
`head_sha`. Its existing pre-spawn intent now also binds exact prompt path, byte
count and SHA-256 beside the embedded schema/launch manifest and genuine snapshot.
Postflight verifies those prompt bytes. Findings have a precise clean-fixture
failure diagnostic rather than implying unobserved repository actions. Native
`tests_run` and `escalation` are checked because those fields lack worker slots.

## Offline evidence

`tests/fixtures/codex/phase2a3d-native-failure.json` is the complete bounded native
JSON response only, inspected for sensitive/unrelated runtime data. It needed no
redaction and preserves the original bytes, SHA-256
`ea7af59032c6fac562f7b4b776021d52ffb5a0f62ad124b209a342de3e94afdd`.
The original external evidence remains untouched.

The complete fake CLI/gateway/adapter/classifier/translator/harness replay uses
that original response without edits. Its original input_sha is bound to the replay
request input; the disposable repository's fresh HEAD remains the inspected candidate.
Translation succeeds, both findings survive, file-content verification passes, and
semantic acceptance fails for null native head_sha and unexpected findings. This
preserves both original rejection requirements with a more precise findings diagnostic.

The positive fake CLI reads the fresh fixture files and reports its actual pinned
revision. The full path passes. Negative cases cover wrong/abbreviated/null revisions,
swapped/missing/incorrect summaries, genuine finding preservation including severity,
native test claims, and escalation. Pre-spawn observation verifies actual prompt and
schema hashes, genuine snapshot persistence, complete wording, no answer leakage,
and absent output before invoking the process runner.

Existing complete-path tests still cover reserved output and symlinks, replacement
of source files, unexpected writes, premature output, invalid responses, timeout,
orphan cleanup, retry rejection, qualification replacement before spawn, trusted
terminal output publication, retained bytes, and unchanged task lifecycle. Existing
provider/execution suites retain identity and containment regression coverage.
The fake CLI cannot itself prove kernel denial; Checkpoint B reuses matching host
qualification and the existing non-model reserved-output denial probe.

Final mandatory gates: full suite **557 passed**, provider suite **292 passed**,
execution suite **12 passed**, truth slice **11 passed**; complete smoke group
**23 passed**; `git diff --check` passed. Checkpoint A commit message:
`fix(smoke): clarify inspected revision and review findings`.

Checkpoint B requires this commit and a clean tree, current matching qualification,
local-account preflight, genuine snapshot, protected prompt/schema binding and the
existing output-denial probe. Only one real invocation is authorized. Write/API
execution and production routing remain disabled; no Phase 2B begins here.
