# Phase 2B2 — Checkpoint A proposal bridge

## Checkpoint disposition

Checkpoint A implements the separate edits-only proposal operation and complete
offline proof. This is the capacity-limited, separately tested/committed stopping
point permitted by the request. **Checkpoint B and Checkpoint C are pending.**
There were **zero real model/API invocations**. No live candidate qualification,
contained test acceptance, production readiness or task completion is claimed.

Branch: `integration/mvp-foundation`. Starting HEAD:
`ba44402243707bc587797a741c5de77b71d50f3b`, matching the requested baseline.
The initial tree was clean; the six-commit history included B-input
`bfbacda76974e8a0655f5b5f68306ac33e247796` and B-finalize. Baseline full suite:
**640 passed**; `git diff --check` passed. Installed observations: Codex CLI
0.153.4, Git 2.53.0, kernel `7.0.0-30-generic`. Installed `codex exec --help`
explicitly lists `--skip-git-repo-check`. Only help/version commands ran against
installed Codex in this checkpoint; fake executions used generated executables.

Checkpoint A commit subject:
`feat(providers): add edits-only candidate proposal execution`.
Its full hash/final HEAD is reported externally after commit, avoiding a
self-referential hash here. No B or C commit exists in this checkpoint.

## Proposal contract and gateway

`providers.proposal` defines the internal `candidate-proposal/v1` schema,
`CandidateProposal`, `CommandClaim`, `ProposalRequest` and
`ProposalExecutionResult`. The proposal fields are version, terminal status
(`proposed`, `blocked`, `failed`), `input_sha`, `source_manifest_sha256`, summary,
claimed changed paths, command/test claims, risks and nullable blocking reason.
There is no candidate head, commit list, undefined findings mapping or completed
WorkerOutput. `proposed` means editing finished; it grants no admission, commit,
test, review, integration or lifecycle success.

The root and command-claim objects are closed, every field is required, and
nullability is explicit. Limits are 64 KiB total native response, 4,096 characters
per summary/risk/command/reason, 256 changed paths (512 characters each), and 32
command/test/risk entries. Context is independently limited to 32 KiB. Parsing
rejects duplicate keys, non-finite JSON, malformed/deep/oversized data, missing or
extra fields, invalid paths and duplicate path claims. Semantic validation requires
exact assigned input/source identity and disposition/blocking-reason consistency.
No field repair, claim rewriting or native output translation occurs.

The existing local strict-schema validator is reused, with additive `maxLength`
and `maxItems` checks for the new bounded schema. The ordinary Codex schema is
unchanged. Local compatibility is tested; actual provider acceptance of this new
schema has **not** been observed because no generation is authorized in A.

`ProviderGateway.invoke_proposal` is an additive internal boundary. It reloads the
verified snapshot, checks the exact selected target and registered provider/model/
organization identity, dispatches only the explicit proposal method, and handles
cancellation, deadline and unknown results without completed-worker classification.
It returns the validated provider-neutral proposal plus retained native execution
facts. It never fabricates `ProviderExecutionResult(SUCCESS)`.

`CodexCliAdapter.invoke_proposal` delegates only operation-specific preparation and
validation to `providers.codex_proposal`. `_execute_cli` extracts the existing
argv/runner, explicit environment, JSONL parser, polling, session recording,
cancellation, timeout, usage and stream-artifact collection into one shared
primitive. Ordinary invocation and the native-review exact-revision guard retain
their existing behavior, covered by their original regression tests.

## Source, prompt and external evidence

`execution.candidate_demo.prepare_candidate_fixture` is extracted from the
existing greeting demonstration and reused by both paths. The original fake
editor demo remains available. `execution.candidate_proposal` prepares and runs
the configured proposal path using the same CandidateInputs/finalizer/check APIs.

`prepare_candidate_proposal` requires a separately loaded configuration with only
one enabled implementation role, one selected candidate, no fallback, one total
invocation and no retryable failure kinds. It uses `ConfiguredExecutionService`
and the existing resolver, environment builder, snapshot builder, persistence and
reload verification. Selection must be local-account Codex/subscription without
API credential references. No production config file is changed. The retained
fixture config selects `gpt-5.6-luna`; adapter logic does not hard-code that model.
Availability observations and qualification are simulated in the fake tests;
live readiness remains subject to actual preflight and Checkpoint B.

The assigned cwd is exactly the verified, prepared no-Git SourceView. Its physical
inventory must match the original files and directories before spawn. Source,
authority and scratch cannot overlap. Native artifacts, process journals and
qualification references must remain under CandidateInputs authority, outside
source and scratch. The explicit proposal command alone adds
`--skip-git-repo-check`; missing capability, review role, legacy sandbox or resume
cannot borrow this mode. No Git initialization or model report file is created.

The prompt repeats mandatory task requirements, ownership, prohibitions, frozen
interfaces, non-goals and acceptance criteria, and supplies pinned revision and
source-manifest identity as assignment facts. Supplementary context is separated.
Authoritative repository/control locations and independently authored test program
source are not exposed as model instructions. The prompt explicitly forbids Git
operations, new/deleted files and report/control files; it requests only actual
command/test claims and makes editing-time tests optional. These claims never
substitute for trusted exact-candidate checks. This is an internal proposal prompt,
not a producer of the frozen completed-worker contract.

Before spawn, private external files retain exact prompt, schema, context,
configuration snapshot, generated permission policy and launch qualification bytes.
Writes are exclusive, synchronized and reread against the construction bytes.
The immutable `candidate-proposal-intent/v1` record binds their paths/hashes/sizes,
operation, task/source hashes, genuine `cfgsnap-v1-<sha256>` identity, selected
provider/model/organization facts, policy identity, qualification reference,
source/scratch topology and exact argv/runner command hash. Snapshot, artifacts,
qualification and original source inventory are rechecked immediately before
spawn; a persistent exclusive spawn claim prevents redispatch after interruption.

The real process journal uses the genuine configuration snapshot ID. The source
manifest is bound separately through the intent. `CandidateInputs._terminal`
retains historical deterministic-editor checking, but for proposal operations
requires the immutable source/intent/result linkage, verified snapshot artifact
(including task/project/invocation/roles), command hash, exact process result and
native-response/log hashes. Missing, altered or arbitrary snapshot markers fail.
These links are rechecked through capture, admission and finalization. Old journals
and their explicitly offline source-hash convention are not rewritten.

A successful process must have exactly one successful native terminal turn and no
failed terminal turn, valid JSONL, a valid final proposal and an empty known process
group. Unknown, failed, blocked, cancelled or incomplete outcomes cannot finalize.
Gateway rejection is retained; a late adapter return cannot repair an uncertain
operation into acceptance. Replay refuses another invocation. Local finalizer
recovery remains the existing independently tested recovery mechanism.

## Permission and lifetime limits

The prospective `orchid_candidate_edits_v1` profile uses the existing native
permission renderer's minimal system reads, exact runtime paths, denied network/
Unix sockets, strict command environment and scratch paths. Its sole source
change is a writable disposable root, without Git read roots, legacy profile
mixing or unsupported regular-file write mounts. This is **policy construction,
not qualification**. Output admission still rejects a newly created `.env`; no
kernel-denial claim is made for that in-source creation.

`CodexCliAdapter.qualify_proposal` deliberately returns
`codex_candidate_proposal_unqualified`. Historical read-only/write evidence cannot
open this gate. Only tests replace the qualification observation with a labelled
simulation. Existing read-only qualification and historical failed legacy-write
evidence remain untouched; general write routing remains disabled.

The observed empty PGID does not establish absence of detached writers. No detached
lifetime or host containment qualification was run here. **B must establish the
native sandbox/job lifetime property and operation/topology-specific evidence
before the live gate can be implemented or C considered.** A grants no fixture
write qualification, API access or production readiness.

## Complete offline proof

The principal positive regression runs the actual configuration loader/resolver,
snapshot persistence, gateway, Codex adapter/shared CLI transport, fake executable,
strict proposal parser, CandidateInputs capture/admission, trusted finalizer,
actual Git object/protected-state verification and exact-candidate test mechanism.
Admission and finalization are not mocked. The fake CLI writes only the two
existing source files and returns native JSON; it creates no Git metadata,
commits or worker report. It also checks the persisted manifest/snapshot/claim
before editing. Test observations are **simulated** and cannot set real acceptance.

A separately retained execution of that same path is under:
`/home/<USER>/.local/state/orchid/phase2b2-a-offline-20260907/run`.
Authority includes the generated executable/config, state DB, source/intent/result/
capture/admission/finalization/test records, exact native bytes and process logs.
The `offline-proof` manifest records:

| Identity/result | Value |
| --- | --- |
| Base, unchanged main/control HEAD | `fcc1b9c32bb1fd70ab05fff6d159ba5d764a5eb2` |
| Genuine snapshot | `cfgsnap-v1-33360f787125867a59276540a996c3dd2262bf5886a388c394bf8b2499ba2015` |
| Source manifest | `ad7a0e84642185b755427d82cb81092d1b2b91cb2e6e455629ce5594961a90de` |
| Capture | `451e7ba9e007f4df97dd16cce3ab5f6fc0654fa3e0bbe01210d825d27d9cffdc` |
| Admission | `6cab88b5d313d509ac6f38e07a11cae5c70494cd1e386d758f5f2dd3a89ac73b` |
| Actual candidate tree | `48b6f51b1e41658ca51fb930351c1530b8479dbd` |
| Actual candidate commit | `5944137644feb06889b506c7b1c29d5c63beb51e` |
| Candidate ref | `refs/orchid/candidates/TS-0001/proposal-test` |
| Trusted commit provenance | `orchid_trusted_finalizer` |
| Native response SHA-256 | `b8fbaaeb2a4963aca236335f704ade53bb9e6271705d71e17ebefd33dbba901d` |
| Changed paths | `greeting.py`, `test_greeting.py` |
| Object/protected-ref verification | passed |
| Required/independent check observations | both simulated passed; contained acceptance false |
| Lifecycle | DRAFT; zero reviews/actions |
| Real invocations | 0; fake usage is not real token consumption or cost |

The actual commit was created by Orchid's finalizer, not the fake CLI/model.
README and unexposed base entries are preserved. No assigned worker branch is
published and no review/integration/DONE transition occurs.

Negative regressions cover missing/wrong input and source identities; malformed,
incomplete, duplicate-key, non-finite, oversized-field/array and extra-field output;
future SHA/findings fields; missing or contradictory terminal events; wrong change
claims; additions/deletions; nested `.env`; source/schema/prompt/qualification/native/
journal/snapshot tampering; uncertain transport; running cancellation/timeout;
surviving owned writer; injected capture/admission/finalizer failure; selected
identity changes; missing no-Git capability; and replay refusal. Rejected output is
retained and is not repaired or removed to salvage admission.

## Files and handoff

Changed APIs/files: `src/providers/proposal.py`, `src/providers/codex_proposal.py`,
`src/providers/codex_cli.py`, `src/providers/codex_schema.py`,
`src/providers/gateway.py`, `src/execution/candidate_proposal.py`,
`src/execution/candidate.py`, `src/execution/candidate_demo.py`,
`tests/providers/test_candidate_proposal.py`, this report and
`docs/CONTEXTPROVIDER_CANDIDATE_BOUNDARY.md`.

The bounded ContextProvider note uses the implemented source/test-view manifests.
Only Orchid was exposed in the project inventory; ContextOS revision/APIs and
implementation compatibility remain unverified. No runtime integration was added.

B remains responsible for real non-model containment probes, detached-writer
lifetime proof and separate expiring operation/topology-bound qualification.
C remains conditional on committed A/B, matching qualification and local-account
preflight, and a clean regression-tested branch. Its authorization is at most one
real configured invocation, with no retry/resume/model/API fallback. No C invocation
has been consumed. Assigned-branch publication, completed WorkerOutput provenance,
independent review and supervisor integration remain deferred beyond this phase.
No reset, rebase, push, main merge, upgrade, auth/config change, frozen-contract or
database migration occurred.

## Final Checkpoint A gates

| Command | Result |
| --- | --- |
| `PYTHONPATH=src python -m pytest -q` | **688 passed** |
| `PYTHONPATH=src python -m pytest -q tests/providers` | **344 passed** |
| `PYTHONPATH=src python -m pytest -q tests/execution` | **91 passed** |
| `PYTHONPATH=src python -m pytest -q tests/supervisor/test_truth_slice.py` | **11 passed** |
| New complete proposal regression group | **48 passed** |
| `git diff --check` | passed |

The stop is at committed Checkpoint A, with the candidate live gate closed and
B/C unstarted. The full phase is not complete. No real invocation was made.
