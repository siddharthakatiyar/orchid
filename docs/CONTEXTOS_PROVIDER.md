# ContextOS context provider (opt-in)

Orchid's `ContextBuilder` can add ranked code ranges from [ContextOS](https://github.com/siddharthakatiyar/ContextOS)
to the worker context. **ContextOS ranks, Orchid verifies.** It is off by default; with it off nothing changes, no
subprocess is started and the packet is byte-identical to before. This realises the `ContextProvider` boundary of
[`CONTEXTPROVIDER_CANDIDATE_BOUNDARY.md`](CONTEXTPROVIDER_CANDIDATE_BOUNDARY.md) against ContextOS's deterministic
context packs (`contextos pack`, schema `contextos.pack/v1`, ContextOS RFC 0004, `docs/CONTEXT_PACKS.md`, experimental).

## Flow

1. For a task pinned to `base_sha` the provider builds a `contextos.pack.request/v1`: project identity, `commit =
   base_sha`, the task's objective and requirements as the query, a role (`implement`) and a token budget, with
   `include = {facts: false, links: false, content: true}`.
2. It runs `<binary> pack -` (request on stdin) with a timeout, in its own process group.
3. It verifies the packet **itself, in Python, against the task's pinned checkout or mirror** (`task.repo_path`), reading Git
   objects only (`git ls-tree`, `git cat-file`; fsmonitor and hooks disabled):
   - the bytes are the canonical JSON (sorted keys, no whitespace, UTF-8, one trailing newline), duplicate keys are
     refused, and `digest` equals `sha256:` of the canonical body without `digest`;
   - the schema is closed (unknown fields rejected); the echoed `request`, `project.commit`, `index.commit` and
     `budget.tokens` equal what Orchid sent; only commit-pinned packets (`index.mode: "commit"`) are accepted;
   - per item: `path` is a regular file at `base_sha`, its blob id equals `blob`, the blob bytes hash to that object id
     and to `fileSha256`, the byte range lies in the blob on line boundaries with matching line numbers, `chunkHash` is
     the SHA-256 of the range bytes (with or without the line's trailing newline, as in the ContextOS verifier), `content`
     equals the range bytes exactly, ranks are item positions, and no chunk or range repeats;
   - facts and links must be empty (ContextOS cannot yet make them verifiable offline, so a non-empty section is rejected).
4. Verified `full` items are appended to the builder's `contents` **after** all mandatory content, as
   `contextos:<path>:<startLine>-<endLine>` with the SHA-256 of the exact bytes, and listed in `context_manifest.items`
   (so the manifest hash covers them). They are subject to the same `max_bytes` budget (a manifest entry is counted) and to
   `max_content_bytes`; anything dropped is listed in `context_manifest.omissions` (`byte_budget` or
   `contextos_content_cap`). Mandatory fields, ownership, prohibitions and acceptance criteria stay Orchid-owned and are
   never displaced.

`budget.used` is a token count (o200k_base) that needs ContextOS's tokenizer; the Python checks only require it to be at
most `budget.tokens`. Set `cli_verify: true` to also run `contextos pack verify <packet> --repo <checkout>` (any failure
fails closed). It is an extra check, never a substitute for the Python ones.

## Fail closed

On a missing or non-executable binary, a timeout (the process group is killed), a non-zero exit, output that is not JSON
or not canonical, a schema error, or any verification mismatch the task gets **no ContextOS context** (the packet's
`contents` are exactly what they would have been without the provider) and the packet carries a deterministic diagnostic:

```json
"contextos": {"provider": "contextos", "status": "unavailable", "code": "timeout",
              "reason": "contextos pack did not finish within the configured timeout",
              "context": "none: the task proceeds without ContextOS context"}
```

On success it is `{"status": "ok", "pack_digest", "commit", "contextos_version", "verified_items", "reference_items"}`.
Codes: `config_invalid`, `binary_missing`, `timeout`, `process_error`, `nonzero_exit` (with only ContextOS's sanitised
error code as `detail`), `output_too_large`, `output_not_json`, `not_canonical`, `schema`, `request_mismatch`, `digest`,
`commit_unavailable`, `path`, `blob`, `file_sha256`, `range`, `chunk_hash`, `content`, `duplicate`, `rank`, `budget`,
`knowledge_unverifiable`, `cli_verify_failed`. The supervisor also records the diagnostic as a `context_provider`
artifact. On recovery (same execution id) it reuses the recorded `context.json`, so a different ContextOS answer cannot
change a packet the worker already received. stderr and ContextOS messages are never copied into the packet.

## Configuration

A `context_provider` section of the per-project standing policy (`policy/context_provider.py`; absent means off, and
policies without it keep their stored hash):

```json
"context_provider": {
  "enabled": true,
  "binary": "/usr/local/bin/contextos",
  "timeout_seconds": 30,
  "token_budget": 4000,
  "project": "remote:v1:github.com/acme/api",
  "max_content_bytes": 32768,
  "cli_verify": false
}
```

`project` is a ContextOS project identity or selector, used verbatim. Without it the identity is derived as
`remote:v1:<host>/<path>` from `remote_url` or the task's `repo_url` (ContextOS RFC 0001 normalisation). The project must
already be registered in ContextOS on the host (its HOME's `~/.contextos`), and ContextOS must have access to the commit.
`provider_from_policy(policy)` returns the provider (or `None`), and `Supervisor(..., context_provider=...)` /
`ContextBuilder(provider=...)` take it.

## Tests and the recorded packet

`tests/fixtures/contextos/packet.json` is the unmodified output of the real ContextOS CLI (v1.3.1, ContextOS `c6d6c87`) for
the fixture repository in `repo_files.py` (reproducible commit id); `record.py` regenerates it with a temporary HOME. The
tests drive the provider through a fake `contextos` executable that prints that packet or a re-sealed tampered copy
(content, range, blob, `fileSha256`, `chunkHash`, path, duplicate chunk/range, rank, request, budget, schema, facts), plus
a missing binary, a timeout, bad output, disabled-means-no-subprocess and a supervisor run that still reaches `DONE`.

## Service wiring

`orchidctl.service.context_provider_for(ctx, project_id)` and `build_supervisor(...)` read the project's standing policy and
hand the provider to the supervisor (a caller may not pass its own). The API writes intake only; the opt-in
`orchidctl serve --loop` ([SUPERVISOR_LOOP.md](SUPERVISOR_LOOP.md)) builds a supervisor through `build_supervisor` on every drive,
so this policy applies, and `build_supervisor` is the seam any other supervisor driver must use.

## Affected-test selection (`contextos impact`)

When a project's standing policy also opts into `test_selection: {"mode": "affected", "fallback": "full"}` ([POLICY.md](POLICY.md#test_selection-affected-test-selection-in-self_test)),
`ContextOSProvider.impact` invokes `<binary> impact --json --project <project> --diff-file - --depth <n>` (with the
candidate diff on stdin, reusing the same allowlisted environment, timeout, size cap and process-group kill path as
`pack`). Any provider failure, truncation, warning, unknown/empty index coverage, stale link, unindexed changed file,
config/build file change, or empty test mapping fails closed to the full required test suite. `INTEGRATION` always runs
the full suite.

## Deferred

Exact token recount
without `cli_verify`, ContextOS facts/links once they are verifiable offline, the review role and per-reviewer scoping,
and a pack cache.
