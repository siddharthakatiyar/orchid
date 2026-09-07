# ContextProvider boundary audit — Phase 2B2 A

This is a bounded design note, not an installed ContextOS integration. Inspection
was limited to the current workspace and explicitly exposed project/connector
inventory. The only exposed project is Orchid. No ContextOS working copy or
repository connection was available for `<OWNER>/ContextOS`; its current
revision and integration APIs are **unverified**. No home search, installation,
repository script, MCP call to ContextOS, or runtime dependency was introduced.
Implementation compatibility remains unverified and does not block candidate work.

## Proposed input

A future `ContextProvider` receives an Orchid-authorized task and logical/lifecycle
role, an exact verified `execution.candidate.SourceView` or
`execution.candidate_checks.CandidateTestView`, explicit read scope and omissions,
and a bounded byte/token budget. Orchid passes the project, execution/invocation,
repository identity, pinned revision, object format, manifest version/hash and
per-file path/blob/content SHA-256/mode/size identities from those existing records.
For candidate tests, the revision is the trusted-created exact candidate commit;
mutable editor bytes are never substituted. Source manifests also preserve the
complete bounded base inventory and omissions, distinguishing unexposed files
from deleted files.

## Proposed output

A closed, versioned supplementary packet contains bounded source excerpts, their
exact repository-relative paths and byte ranges, original file/content hashes,
source/candidate manifest identity, revision, provenance, explicit omissions
(including budget or scope omissions), and a canonical packet SHA-256. Orchid
would validate range/content identity against its pinned objects before use.
Unknown or mismatched provenance fails closed; packet text cannot expand scope,
change selected execution identity, grant write authority, or establish acceptance.

Mandatory requirements, ownership, prohibitions, frozen interfaces, non-goals and
acceptance criteria remain Orchid-owned prompt inputs, even when retrieval is
empty or unavailable. The new proposal prompt keeps those mandatory fields apart
from the bounded supplementary context. Retrieval cannot make requirements
optional or replace task policy with its own summary.

## Isolation and deferred API work

Packet storage/cache keys must include project, repository, revision, source or
candidate manifest hash, execution/invocation, role and reviewer visibility scope.
A changed revision, read scope, candidate, budget or visibility policy requires a
new packet identity. Reviewer packets must not silently inherit implementation
private context or another reviewer's findings. Cross-project reuse is disallowed
without a separately authorized provenance-preserving design.

The input/output described here is a proposed Orchid boundary, **not a claim about
ContextOS APIs**. Its actual API adaptation, indexing, shared memory, authentication,
MCP integration and runtime execution are deferred. No frozen contract changes,
provider/model strategy changes, or new context authority are proposed here.
