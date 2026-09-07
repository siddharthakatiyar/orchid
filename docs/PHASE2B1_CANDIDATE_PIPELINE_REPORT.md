# Phase 2B1 — Native review integrity and offline candidates

Checkpoint B is complete through B-input and B-finalize below. Earlier pending
statements are preserved as historical checkpoint evidence. This is an offline,
edits-only candidate-production proof, not live write qualification or integration.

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


## B-finalize — completed standalone candidate production

B-input is `bfbacda76974e8a0655f5b5f68306ac33e247796`. B-finalize is the commit
containing this completed report, subject
`feat(execution): finalize admitted candidates into verified commits`;
its final hash is reported externally. Both are on `integration/mvp-foundation`.
Checkpoint A remains `da5b62892ea0db5c29c18d5246bdf1737e506574`; its guard and
native-output contracts were not changed in this continuation.

### Trusted finalization and recovery

`execution.candidate_finalize.CandidateFinalizer` consumes verified source,
capture, and admission records. `CommitIdentity`, `FinalizationIntent`,
`FinalizationReceipt`, and `ObjectVerification` are frozen internal records.
Before object creation, immutable artifacts bind the operation/task, repository,
base, source/capture/admission hashes, authorized ref and expected old value,
exact approved message, fixed author/committer identities and UTC timestamps,
Git executable identity, and protected-checkout fingerprint.

The installed Git 2.53.0 help/man pages and actual disposable operations confirm
the syntax used. Finalization uses:

- `cat-file -t/-s` and raw commit/tree/blob reads, with size/type/content-ID checks;
- `hash-object -w --stdin --no-filters` for admitted source blobs;
- `hash-object -w -t tree --stdin --no-filters` for affected raw base trees;
- `commit-tree --no-gpg-sign <tree> -p <base>` with message on stdin and explicit
  author/committer name, email, and fixed timestamps; and
- `update-ref --no-deref <candidate-ref> <commit> <expected-old>` for publication.

Explicit tree construction replaces only the admitted blob IDs in affected base
trees. Every unchanged entry retains its original mode/object ID, including
unexposed files and empty subtrees. Neither the primary index nor a mutable
worktree is staged. Binary bytes and CRLF are preserved exactly. The new commit
has one actual parent equal to the pinned base. This initial finalizer supports
one required commit and edits-only admission; it does not infer addition/deletion
permission or weaken a larger minimum-commit requirement.

Git uses an explicit trusted ordinary repository and files-ref backend, not editor
metadata. Global/system configuration, ambient GIT variables, replace objects,
lazy promisor fetch, and all remote protocols are disabled. The installed manual
confirms `GIT_NO_LAZY_FETCH` and `GIT_ALLOW_PROTOCOL`; missing promisor objects fail
without a remote helper. Hooks use a verified empty trusted directory, signing is
disabled, UTF-8 commit encoding is explicit, and attributes cannot filter admitted
bytes. Repository configuration and the authoritative Git database remain trusted
inputs; this is not protection against a privileged concurrent metadata attacker.

Only `refs/orchid/candidates/<task-id>/<operation-id>` is accepted. Symbolic refs,
physical namespace aliases/hard links, and conflicting old values fail closed.
`--no-deref` prevents a symbolic-ref race from redirecting publication to `main`.
A race between inspection and CAS is tested. Protected refs, HEAD, the primary
index, and checked-out files/modes/identities are compared before and after;
object files and the dedicated candidate ref are explicitly allowed to change.
No claim is made that all Git metadata stays byte-identical.

The existing StateStore artifact table holds intent, protected-state fingerprint,
object receipt, completion receipt, and verification evidence. Same-operation
inputs must match exactly. Fixed timestamps make object identities deterministic.
A verified replay returns the same receipt without creating a commit chain or
redispatching the editor. Recovery is tested after capture, after the commit object
exists but before object/publication evidence, and after publication but before
completion evidence. Recovery reads actual objects/ref and prior intent; missing
or corrupt receipted objects are rejected rather than silently recreated. Ref
conflicts, altered intents, and changed protected checkout facts remain failures.
There is no new database table, task state, transaction framework, or model retry.

B-finalize also retains a separate terminal-editor artifact and rechecks its
journal identity/hash, result, and empty process group at admission/finalization.
A capture rejection cannot later become success through evidence repair.

### Independent object and test verification

The verifier reads actual raw commits and the full Git file inventory. It checks
exact parent/tree, every blob/mode, authoritative changed paths, prohibited and
unexposed preservation, approved subject/trailers and explicit commit identities,
candidate ref, and the protected checkout. It does not accept a finalizer summary
as proof. SHA-1 and SHA-256 repositories are covered by actual object tests.

`execution.candidate_checks` materializes a separate test view directly from the
actual candidate commit and records its revision, exposure/omissions, paths,
content identities, and canonical hash. The mutable editor directory is never the
test source. `PythonCheck` programs are trusted fixture authority and must match
**every exact required-test argv in order** before execution. An independent
acceptance check is mandatory. Content/view identity is checked before and after
each runner call. `CandidateTestDisposition` distinguishes contained, simulated,
and not-run observations; simulated success cannot become real test acceptance.
None of these records grants independent-review/integration approval.

The optional `execution.candidate_contained.QualifiedFixtureRunner` uses the
existing qualified Codex **sandbox command only**, never `exec`, a model, login,
or API. Its existing read-only profile selector does not relabel an implementation
as a review worker. It reuses permission/profile, qualification, scratch,
credential-free parent-environment, sandbox-command, and process-runner helpers.
Missing/stale/mismatched qualification produces not-run evidence, without
qualification probes, access broadening, or a permission redesign.

For the final host demonstrations, current executable/version/kernel/policy/launch
facts matched the unchanged qualification file
`docs/phase2a3d_codex_containment_qualification.json`, SHA-256
`9b71d76931ce4af4be9927661909d6add4d54415e8ab4bf19b531397d22783b4`.
The read-only policy hash remained
`258aa17d08dc906c3a7f0c4616960a7f329f3e666538955a4556ae59526adca8`.
Each check used fresh private HOME/CODEX_HOME and scratch, no inherited credentials,
no network, and read-only candidate source. `/usr/bin/python3 -I -B -S` prevents
user/site configuration and source bytecode writes. Trusted check preludes impose
a 1 MiB output-file limit and 5-second CPU limit; the existing runner bounds wall
time at 10 seconds. Logs, exit status, completion marker, journal linkage, and
empty process group were retained. No candidate code ran inside host pytest or the
credential-owning supervisor process.

### Actual greeting demonstrations

`execution.candidate_demo` reuses `create_demo_fixture` and its subject/trailers.
The fixture helper gained an optional explicit Git environment; existing callers
retain their behavior. The new disposable task explicitly requires both exact
contained Python check commands and preserves ordinary, empty, whitespace,
punctuation/newline, Unicode, and apostrophe names. The deterministic editor
writes only `greeting.py` and `test_greeting.py`, runs no commit, emits no accepted
WorkerOutput, and terminates. Orchid's trusted finalizer creates the commit.

Author: `Orchid Fixture <orchid-fixture@example.invalid>`, timestamp
`1788134400 +0000`. Committer: `Orchid Finalizer <orchid-finalizer@example.invalid>`,
timestamp `1788134401 +0000`. Subject: `Punctuate greeting`. Trailers identify
`TS-0001` and respectively `phase2b1-good` / `phase2b1-weakened`.

Final evidence root:
`/home/<USER>/.local/state/orchid/phase2b1-candidates-20260907`.
Authoritative final demonstrations are `good-final` and `weakened-final`.
Earlier `good` and `weakened` pre-contract-binding demonstrations remain untouched;
the final runs supersede them for exact task-command proof. No live read-only
smoke or real model invocation was repeated.

| Fact | Good candidate | Weakened-test negative candidate |
| --- | --- | --- |
| Base SHA | `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2` | same |
| Source manifest SHA-256 | `6558928487777864b8f608fed140e21f81817952dcdc866c3dbf3abb869c4c69` | `5f0c8356ad97821fff18429b4fc45adf3f1170adf5de42c3ba19dcd820b1c307` |
| Captured manifest SHA-256 | `693d775bf3b05ed811f6665b192c54357826c54e902358fa933be7798e87241a` | `5b5eb3b2034774e4374b186b98187a60aa99f57716f7d9cc984524da1012b9e3` |
| Admitted manifest SHA-256 | `ee07556964105f20194b5f25f46fdde7c6caf99f88ed6bd891e8f46b0e468907` | `b936bba0e30751e17c70848e74d3f9f3e1155aadde34dad7c6abd841d4422733` |
| Candidate tree ID | `48b6f51b1e41658ca51fb930351c1530b8479dbd` | `76258ee5ebc3ee5fc671ebafecd9d90f29d6eabe` |
| Candidate commit ID | `8aca538fcf0cd757e8c9de781988e0447d8f6b51` | `5f5c9481ff182f05d2f97468ecc90773614071d3` |
| Candidate ref | `refs/orchid/candidates/TS-0001/phase2b1-good` | `refs/orchid/candidates/TS-0001/phase2b1-weakened` |
| Changed paths | `greeting.py`, `test_greeting.py` | same |
| Object verification | passed | passed |
| Editable tests, real contained execution | 2 tests passed, exit 0 | deliberately weakened test passed, exit 0 |
| Independent acceptance, real contained execution | all 6 cases passed, exit 0 | failed, exit 1 |
| Main and control HEAD | unchanged at base | unchanged at base |
| Lifecycle/review/integration | DRAFT; zero executions/reviews/actions | same |

The negative candidate called `name.strip()` while its editable test asserted
only true. Independent acceptance caught the whitespace case:
`'  Orchid  '` produced `'Hello, Orchid!'` rather than `'Hello,   Orchid  !'`.
A genuine commit and passing editable tests therefore did not manufacture
acceptance. The candidate remains evidence, with no review/integration approval.

Each final case retains `authority/manifests`, sealed `authority/captures`,
`authority/state.sqlite`, editor/test process journals and stdout/stderr, finalization
intent/receipts, and an `independent-postflight` artifact. Supplemental postflight
reloaded the records using current code, verified actual Git objects and protected
state, matched required child argv to the sandbox command and existing runner
command hash, checked stream/journal hashes and empty groups, and confirmed DRAFT
with no executions/reviews/actions. An initial supplemental checker used the wrong
command-hash delimiter and child-argv length; the checker was corrected to reuse
the runner's hash helper. Original execution evidence was not modified or rerun.

### Frozen worker-output bridge and remaining work

The intended future order remains:

native proposal → preserved native response → admitted candidate → trusted-created
commit → completed execution-level worker result with explicit provenance →
independent verification/review.

`FROZEN_CONTRACTS.md` says: “`head_sha` and `commit_shas` are required for completed
implementation/revision output and must resolve on the assigned branch.” It also
says: “Every worker writes one report even when blocked.” Neither explicitly
requires the model process itself to run `git commit`. The present Codex adapter
already publishes the translated worker artifact from trusted terminal processing.
Thus execution-level finalization can be compatible in principle, provided a
later reviewed bridge preserves native proposal evidence and separately records
trusted commit origin. This checkpoint's candidate namespace is deliberately not
an assigned worker branch; branch/report/validation integration remains future
work, not an implicit contract amendment.

Current implementation translation still consumes native head/commit claims and
the frozen validator still requires implementation commit IDs for later resolution. No missing SHA
is replaced with base, no commit list is fabricated, no model response is rewritten,
and no minimum-count validation or reviewer identity guard is weakened. These
standalone records are not wired to ProviderGateway, a real writer adapter, or
TruthSliceSupervisor.

Future live writing still requires qualification of editable-source containment,
credential and authority-store isolation, escaped/unknown writer handling, live
proposal capture, and the explicit worker-output/provenance bridge. Changes to
addition/deletion authority and broader file/mode support require a bounded,
reviewed extension. Production routing, API execution, and write qualification
remain disabled/unavailable as before; independent review remains mandatory.

The provider-neutral source/capture/test-view manifest identities provide the
ContextProvider seam: project/repository, pinned base or candidate revision,
materialized paths/content hashes, explicit read scope/omissions, and version/hash.
No ContextOS dependency, indexer, memory policy, MCP exposure, or Phase 2B2 work
was introduced.

### B-finalize changed files and regression gate

Added `execution/candidate_finalize.py`, `candidate_checks.py`,
`candidate_contained.py`, and `candidate_demo.py`; extended `candidate.py` and
`git/candidate.py`; added the fixture's optional explicit Git environment in
`supervisor/demo.py`; expanded candidate input tests and added
`tests/execution/test_candidate_finalize.py` and `test_candidate_checks.py`.
This report preserves both earlier checkpoints and records the final result.

Tests additionally cover exact SHA-256 objects, empty-subtree preservation,
byte/CRLF preservation, reference conflicts and symbolic/physical aliases,
CAS races, idempotency, changed operation metadata, capture/object/publication
interruptions, missing receipted objects, tampered artifacts, terminal evidence
rechecks, hook/filter/signing/ambient-Git and promisor-helper denial, exact committed
test views, substituted test-program rejection, not-run defaults, and simulated
failure/success separation. Real weakening detection is evidenced above; ordinary
pytest runner observations remain explicitly simulated.


Final B-finalize gates:

| Command | Result |
| --- | --- |
| `PYTHONPATH=src python -m pytest -q` | **640 passed** |
| `PYTHONPATH=src python -m pytest -q tests/providers` | **296 passed** |
| `PYTHONPATH=src python -m pytest -q tests/execution` | **91 passed** |
| `PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py` | **11 passed** |
| `git diff --check` | passed |

All required offline stages and both internal commit boundaries are complete.
The good candidate's real contained checks passed; the weakened candidate's
independent acceptance failed as intended. No real model/API invocation, live
write smoke, qualification promotion, production cutover, integration approval,
or Phase 2B2 work occurred.
