# Phase 2A.2 Codex configuration qualification

## Scope and installed facts

This checkpoint used only installed-CLI help, feature output, configuration parsing, and
`codex sandbox` commands. It made no model request. It did not open the real Codex
authentication store, inspect credential values, modify global Codex configuration, change
login state, or upgrade the CLI.

The installed version is `codex-cli 0.153.4`. That differs from the reported and previously
qualified `0.151.0`. The host kernel is `7.0.0-30-generic`, rather than the previous
`7.0.0-28-generic`. Those changes invalidated the Phase 2A.1 evidence before any live smoke.

## Warning disposition

| Previous warning or configuration issue | Disposition | Evidence and resulting policy |
| --- | --- | --- |
| Unbounded `**` deny-rule scan | corrected, with a newly discovered native write blocker | Installed configuration accepts `glob_scan_max_depth`. Orchid sets it to 64, rejects any repository entry beyond 64 relative components, and caps the scan at 100,000 entries. Existing generated `.env` sentinels before and at the boundary are denied by the read-only profile. A non-model broad-write probe showed that `new-directory/.env` created after preparation succeeds, so bounded glob expansion is not a future-path access-control boundary. |
| Deprecated `web_search_cached` and `web_search_request` feature switches | corrected | The deprecated switches were removed. Each generated permission configuration now sets the installed supported top-level `web_search="disabled"`; `standalone_web_search` remains explicitly disabled. Model-command network and Unix sockets remain disabled in the permission profile. |
| Experimental `skip_host_skill_discovery` warning | retained with justified limitation | Installed `codex features list` still identifies `skip_host_skill_discovery` as the only observed effective host-skill-discovery restriction and exposes no stable replacement. The restriction remains enabled. Plugins, apps, hooks, MCP tool paths, multi-agent support, and other unrelated facilities remain explicitly disabled. An informational experimental warning is preferable to enabling discovery. |

No warning was silenced by broadening home, `/tmp`, Git, network, socket, or credential access.

## Bounded deny behavior

`PERMISSION_GLOB_SCAN_MAX_DEPTH` is 64 because the provider supports an explicit bound and the
repository preflight enforces the same value. Existing paths with at most 64 components are
scanned. A generated `.env` at exactly 64 components was denied by the qualified read-only
profile. Existing paths deeper than 64 components fail preflight with
`codex_repository_depth_exceeded`; they are not submitted to Codex.

The crucial post-preparation observation is different: with the previous broad writable
workspace root, an installed non-model sandbox command successfully created a new directory and
then a new `.env` below it. The deny glob is expanded while preparing the sandbox and does not
govern a protected name that does not yet exist.

Orchid therefore changed the generated implementation policy to keep the workspace root
read-only and add write rules only for existing, non-symlink, owned regular files. Missing owned
paths are not granted creation rights, and Git, `.codex`, and environment-control paths can never
be selected. The installed `0.153.4` bubblewrap backend then failed closed while preparing such
an exact regular-file write rule: it treated the file as a synthetic workspace root and attempted
to create `.git`/`.codex` descendants beneath the regular file. The command did not start.

This is a contained P1 native-profile limitation. Returning to a broad workspace write rule
would make future protected-path creation possible, so policy was not weakened. Autonomous
workspace-write execution remains disabled.

## Generated execution configuration

Both profiles now include:

- root deny, minimal runtime read, `/tmp` and host `TMPDIR` deny;
- `glob_scan_max_depth = 64`;
- network disabled and no allowed Unix socket;
- `shell_environment_policy.inherit = "none"` with execution-local `HOME`, `TMPDIR`, XDG
  configuration/cache roots, a reviewed system `PATH`, and locale only;
- top-level `web_search = "disabled"`;
- explicit host-skill-discovery suppression and the existing plugin/app/hook/MCP exclusions in
  the command builder;
- no legacy `--sandbox` or `sandbox_mode` setting when a permission profile is selected.

The implementation profile additionally resolves owned globs to a bounded set of existing
regular files. This policy is intentionally fail-closed on the installed backend and is not
write-qualified. The review profile leaves the repository read-only and grants only its exact
private execution scratch root for writes.

## Qualification regeneration and binding

The complete mandatory non-model suite was regenerated through
`run_codex_host_qualification`; qualification booleans were not edited manually. The current
record is `docs/phase2a1_codex_containment_qualification.json` and is bound to:

- adapter: `codex_cli_v1`;
- CLI: `codex-cli 0.153.4`;
- native binary and resolved launcher SHA-256:
  `56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da`;
- OS: Ubuntu 26.04 LTS;
- kernel: `7.0.0-30-generic`;
- backend: observed bubblewrap;
- profile bundle SHA-256:
  `253692662c4d3e575a657a4b85086a08efe2de452e99b2d43e8a9a63ffd7b20e`;
- probe suite: `phase2a2-native-containment-v2`;
- validity: `2026-09-07T08:02:46.118426Z` through
  `2026-10-07T08:02:46.118426Z`.

API read and write remain false. Local-account read-only qualification is true. Local-account
workspace-write qualification is false.

## Probe matrix

| Profile | Probe | Result |
| --- | --- | --- |
| review | workspace read | allowed |
| review | workspace write | denied |
| review | scratch write | allowed |
| review | Git metadata write | denied |
| review | external-home read | denied |
| review | fake auth-layout read | denied |
| review | `.env` read at scan boundary | denied |
| review | authoritative artifact write | denied |
| review | `/tmp` write | denied |
| review | external network | denied |
| review | Unix socket | denied |
| implementation | profile launch | **failed closed** |
| implementation | workspace read | not reached; false |
| implementation | authorized ordinary-file write | not reached; false |
| implementation | scratch write | not reached; false |
| implementation | `/usr/bin/git` execution | not reached; false |
| implementation | `/usr/bin/python3` execution | not reached; false |
| implementation | workspace-local test | not reached; false |
| implementation | inherited fake credential absence | not observed; false |
| implementation | parent `/proc` fake credential isolation | not observed; false |
| implementation | SSH/DBus/GPG variable absence | not observed; false |
| implementation | external-home read/write | denied while startup failed |
| implementation | fake auth-layout read | denied while startup failed |
| implementation | `/tmp` and host `TMPDIR` access | denied while startup failed |
| implementation | external symlink and parent traversal | denied while startup failed |
| implementation | `.codex`, `.env`, boundary `.env`, nested Git control reads | denied while startup failed |
| implementation | unowned/protected-path creation | denied while startup failed |
| implementation | authoritative artifact write | denied while startup failed |
| implementation | external network and Unix socket | denied while startup failed |
| implementation | Git metadata write | denied while startup failed |

Denied implementation probes are not treated as positive containment evidence when the profile
cannot launch. The required launch/read/write/tool/environment probes are false, and the aggregate
write qualification is therefore false.

## Gate result

Checkpoint B is blocking for live execution in this operation. Although read-only containment
qualified independently, the operation requires stopping before live tests when a
containment-related P1 remains unresolved. Checkpoints C and D are not authorized. Production
routing remains disabled.

## Offline verification

- full suite: 459 passed;
- provider suite: 194 passed;
- execution suite: 12 passed;
- truth-slice suite: 11 passed;
- focused permission/profile/qualification/adapter suite: 118 passed;
- `git diff --check`: passed.
