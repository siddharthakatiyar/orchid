# Phase 2B1 — Checkpoint A; candidate pipeline pending

## Scope and starting evidence

Checkpoint A closes completed native review identity validation. Checkpoint B has
not been started. This is a capacity-limited stop at the separately committed
checkpoint explicitly permitted by the request; it is not Phase 2B1 completion.

Starting branch: `integration/mvp-foundation`.
Starting HEAD: `aea5ff81a03f9ee0504ff72d5141494e07f620b0`, independently resolved
and equal to `aea5ff8^{commit}`. Initial tree clean. Git 2.53.0.
Baseline full suite: **557 passed**. Initial `git diff --check` passed.
Checkpoint A is the commit containing this report, with subject
`fix(codex): validate native review revision before translation`; its resulting
hash is reported externally rather than embedded self-referentially here.
There is no Checkpoint B commit.

## Native review integrity

Inspection confirmed `validate_codex_final_output` substituted the requested
candidate SHA for every native reviewer SHA. There was no earlier adapter guard
protecting completed responses from that substitution.

After transport shape, summary, and existing input-identity validation, a narrow
semantic guard now requires a completed review's native head to be a lowercase
full Git object ID (40 or 64 hexadecimal characters) exactly equal to the assigned
candidate revision. Missing, abbreviated, or disagreeing values raise a dedicated
exception caught by the adapter as `codex_review_revision_invalid`, classified
`INVALID_OUTPUT`. No accepted worker report is published. This adds no quota,
retry, or escalation behavior. Native final-output evidence remains retained.

The guard runs on the terminal `final-output.json` after process completion,
not JSONL progress messages. Failed and blocked outputs keep the existing
translation and failure semantics, including nullable native revisions. Findings
are never removed or rewritten. Transport schema and frozen contracts are unchanged.
The frozen requirement that SHA fields represent full Git object IDs supports
this guard; no contract amendment was needed.

## Offline regression evidence

Tests exercise the fake CLI through the actual adapter/gateway and classifier:

- Exact native candidate identity passes and creates the trusted worker artifact.
- Null, wrong, and abbreviated completed-review revisions yield `INVALID_OUTPUT`,
  retain the native response, and publish no worker artifact.
- Genuine findings and severity survive unchanged on structurally valid reviews.
- Failed/blocked terminal responses with null revision retain failure semantics.
- An early agent progress response with failed status/null head does not override
  a valid completed terminal response.
- The byte-preserved historical failed inspection remains unsuccessful; it now
  fails at the adapter boundary instead of reaching smoke semantic acceptance.
  Its two findings remain in retained native evidence.
- The actual passing native response is retained as a bounded, inspected fixture,
  SHA-256 `843cd31d932a3a8ffc77e8db8580a0bfdc87298a51b18cdf2bf5bae53d9c7a6c`.
  An offline replay binds both request revisions to its original identity and
  proves terminal adapter validity without altering its fields. This is a transport
  regression, not a new live smoke or a replacement for the original passing evidence.

Files changed: `src/providers/codex_cli.py`,
`tests/providers/test_codex_readonly_smoke.py`, `tests/providers/test_codex_cli.py`,
`tests/fixtures/codex/phase2a3e-native-success.json`, and this report.

## Pending Checkpoint B and limits

No candidate source view, captured/admitted manifest, trusted Git finalizer,
interruption recovery, exact-candidate verifier, or candidate demonstration was
implemented in this checkpoint. Their required negative tests and contained
candidate test execution are **not run**. No candidate-production proof is claimed.
No original control/main ref is advanced by this change; only the authorized
Orchid development checkpoint is committed. Test repositories are disposable.

The future bridge remains: native proposal → preserved native evidence →
candidate admission → trusted commit finalization → completed worker result with
explicit provenance → independent verification/review. Current completed
implementation validation still requires an actual commit; no SHA or successful
worker output is fabricated here. Detailed bridge compatibility and existing
candidate-boundary helper inspection remain Checkpoint B work.

Provider-neutral source/candidate manifests remain the intended ContextProvider
entry point (repository identity, pinned revision, paths/content hashes, read
scope, version/hash). No ContextOS integration or indexing was added.
Live write qualification remains pending and unchanged. No model invocation,
API execution, permission redesign, production routing, supervisor cutover,
integration approval, task-state change, or Phase 2B2 work occurred.

## Checkpoint A final gates

- `PYTHONPATH=src python -m pytest -q`: **561 passed**.
- `PYTHONPATH=src python -m pytest -q tests/providers`: **296 passed**.
- `PYTHONPATH=src python -m pytest -q tests/execution`: **12 passed**.
- `PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py`:
  **11 passed**; existing mock truth-slice behavior unchanged.
- `git diff --check`: passed.
