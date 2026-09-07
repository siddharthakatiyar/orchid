# Phase 2B1 — Native review integrity and offline candidates

## Checkpoint A historical scope and starting evidence

Checkpoint A closes completed native review identity validation. Checkpoint B has
not been started. This is a capacity-limited stop at the separately committed
checkpoint explicitly permitted by the request; it is not Phase 2B1 completion.

Starting branch: `integration/mvp-foundation`.
Starting HEAD: `aea5ff81a03f9ee0504ff72d5141494e07f620b0`, independently resolved
and equal to `aea5ff8^{commit}`. Initial tree clean. Git 2.53.0.
Baseline full suite: **557 passed**. Initial `git diff --check` passed.
Checkpoint A was committed as `da5b62892ea0db5c29c18d5246bdf1737e506574`,
`fix(codex): validate native review revision before translation`.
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

## Checkpoint A handoff: pending Checkpoint B and limits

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


## Checkpoint B continuation and B-input

The historical pending statements above describe the Checkpoint A handoff.
**B-input now implements source exposure, capture, and admission. B-finalize is
still pending at this internal commit.** No candidate commit or candidate test
execution is claimed by B-input.

Continuation started on clean `integration/mvp-foundation` at
`da5b62892ea0db5c29c18d5246bdf1737e506574`, also the discovered Checkpoint A hash.
Its subject, native-review guard, and report were present. The independently
checked ancestor `aea5ff81a03f9ee0504ff72d5141494e07f620b0` remained in history.
Installed Git: 2.53.0. Continuation baseline: **561 passed**; diff check clean.

### APIs, authority, and source exposure

`execution.candidate.CandidateInputs` accepts an existing StateStore task,
explicit trusted `git.candidate.CandidateGit`, authority directory, and bounded
limits. Task bytes must match the stored contract. `prepare`, `capture`, `admit`,
`admitted_bytes`, `load_source`, and `load_capture` operate on frozen
`SourceView`, `CapturedCandidate`, and `AdmissionDecision` records. Their hashes
use the existing canonical JSON encoder; persistence uses the existing immutable
artifact table, not a new store/schema. No WorkerOutput is produced.

Source views bind project/repository, full base revision and object format,
authorized read patterns, task/policy hash, original paths/blob IDs/content
hashes/modes/sizes, a complete bounded base inventory, explicit omissions,
materialization location, limits, version, and canonical manifest hash. Existing
task glob matching is reused. Missing unexposed files are never deletions.

Only exact Git commit/tree/blob objects are read. Sizes and object hashes are
checked; no export script, working-tree copy, archive extraction, filters, or
repository index staging is used. Dirty/untracked checkout files and `.git`
never enter the editing view. Source Git metadata, state, process evidence,
manifests, and captured bytes remain in separate trusted directories.

Initial support is deliberately narrow: ordinary files with Git modes 100644 or
100755; normalized ASCII source paths; default maximum 256 entries, depth 16,
512-byte paths, 1 MiB per file and 8 MiB aggregate. These limits also bound the
base inventory. Symlinks, submodules, special files, ambiguous paths, and
unsupported mode representations are rejected. There is no automatic ignore
policy. The original greeting fixture's `.gitignore` is recorded as an unexposed
base entry; it does not hide any candidate output.

Existing WorktreeManager and DeterministicVerifier Git wrappers were inspected:
they inherit ambient Git configuration and operate on worktrees, so they are not
used to expose or finalize untrusted source. The narrowly scoped CandidateGit
wrapper uses `/usr/bin/git`, an explicit trusted `.git` directory, fresh trusted
HOME, empty verified hooks directory, no ambient GIT variables or global/system
configuration, no replace objects, and explicit hook/signing/fsmonitor/credential
helper/auto-maintenance overrides. It rejects alternates, grafts, and shallow
metadata. The repository configuration/database themselves remain trusted inputs.

### Terminal capture and admission

The fake editor uses the existing LocalProcessRunner and never imports candidate
code or runs Git. Its existing process journal binds the operation, cwd, and
source-manifest hash (used as the offline context identity in the journal's
snapshot-ID slot; this is not a provider configuration snapshot). Capture requires
a successful terminal result matching that journal, recovery classification, and
an empty Linux process group. The existing group-inspection implementation was
moved to `execution.process` for reuse; the smoke helper retains its compatibility
wrapper and error type. No permission profile or native-review guard changed.

Capture walks descriptor-relative paths with no-follow opens, regular-file and
single-link checks, bounded reads, inode/mode/size/time comparisons before and
after reads, directory identity checks, and a second complete inventory. It
rechecks terminal evidence and group emptiness before sealing. Hash-named copies
are staged outside the editing directory and verified against the canonical
capture record and immutable artifact. Admission/future finalization consume
those copies. Later edits to the disposable source do not alter admitted bytes.
Manifest or staged-content replacement fails verification.

This detects observed replacement/mutation and surviving known process-group
writers. It does not detect arbitrary invisible/detached writers or protect
against a privileged attacker modifying the trusted store. Ownership/chmod are
layout measures, not proof of live isolation. Live containment remains unqualified.

Admission rejects the whole proposal for non-owned/prohibited/frozen changes,
control paths (including nested `.env`), unexpected directories, mode transitions,
or mismatched change claims. Actual inventory determines changed paths. V1 is
**edits-only**: the frozen contract supplies no structured creation/deletion
permission, so all additions/deletions fail closed rather than interpreting prose
or introducing new task-policy fields. Tasks needing them require a later explicit
compatibility decision. Untouched unexposed base entries remain available to the
finalizer. Generated configuration is never loaded, sourced, or executed.

Filesystem containment protects the host while the editor runs. Output admission
separately decides which bytes can be committed: an editor may create a forbidden
filename inside its disposable directory, but that candidate is rejected. This
does not qualify the historical failed write profile under a new interpretation.

One capture directory per operation bounds retained sealed/partial bytes by the
configured aggregate limit; canonical evidence is separately bounded. Invalid
inventory retains a bounded rejection reason, not an unbounded unsafe tree copy.
Rejected admitted inventories retain their captured bytes and decision. Reusing
a failed capture does not silently repair output. Disposable fixture lifetime
controls eventual retention; no global cleanup or evidence rewriting was added.

### B-input tests and commit boundary

Focused tests cover pinned-source fidelity; dirty/untracked exclusion; omissions;
authorized owned edits; prohibited README; additions/deletions; nested environment
and agent-control files; symlinks, hard links, FIFO/socket, path ambiguity, and
unsupported modes; file/aggregate/count/depth bounds; dishonest change claims;
uncertain journals and live child writers; mutation during/after capture;
manifest/content/task tampering; source recovery; and unchanged DRAFT lifecycle.
No candidate Python code or editable tests run in host pytest.

B-input commit subject: `feat(execution): capture and admit scoped candidate changes`.
Its actual hash is reported externally at commit time and may be recorded in the
later B-finalize report. B-finalize, real candidate identities, interruption/ref
publication proofs, and contained candidate test disposition remain pending here.

B-input regression gates: **600 full-suite**, **296 provider**, **51 execution**,
and **11 truth-slice** tests passed; `git diff --check` passed. All editor actions
were deterministic fixture code; no candidate code execution or model call occurred.
