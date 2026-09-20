# Phase 2C2 — Bubblewrap provenance verified; requalification blocked

**Containment is not restored.** The exact owner-named candidate is an authentic
Ubuntu package binary, but its package reverted a sandbox-setup security fix.
The security prerequisite remains unresolved for this use. Per the requested
stop condition, no candidate execution, qualification, policy selection or
supervisor-route implementation proceeded. This is a blocked maintenance report,
not a successful qualification or C2 completion.

## Starting checkpoint and retained work

Branch `integration/mvp-foundation`, HEAD
`d6e05cc3fca9cf625a49bc315d52ca443b50829e`, clean tree, six-entry log and
`git diff --check` verified. The transactional STOP_ALL guards and selected-operation
preparation remain intact. No runtime code or test was changed.
The [previous partial C2 report](PHASE2C2_SUPERVISOR_CANDIDATE_TRUTH_SLICE_REPORT.md)
and its evidence index retain their original failed full-suite results.

## Exact identity and independently authenticated provenance

| Observation | Result |
| --- | --- |
| Path and resolution | `/usr/bin/bwrap`, regular file, not a symlink |
| Type | ELF 64-bit x86-64 PIE, dynamically linked, stripped |
| Owner/group, mode | root/root (0/0), 0755; no file capabilities |
| Size, device, inode | 80,424 bytes; device 2050 (8:2); inode 526577 |
| Package | Ubuntu `bubblewrap 0.11.1-1ubuntu0.3`, amd64 |
| Origin | Existing Ubuntu resolute-security/main and resolute-updates/main |
| Diversion/alternative | No diversion for this path; no bwrap alternatives database entry |
| Candidate SHA-256 | `523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6` |
| Unchanged selected SHA-256 | `0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0` |

The retained local resolute-security InRelease verified with `gpgv` and the
existing `/usr/share/keyrings/ubuntu-archive-keyring.gpg`. Its valid signing key
fingerprint is `F6ECB3762474EDA9D21B7022871920D1991BC93C` (Ubuntu Archive Automatic
Signing Key 2018), signature time 2026-09-20 07:40:11 IST. Its SHA-256 entry and
size match the retained uncompressed main/amd64 Packages file. The exact package
stanza supplies checksum
`d3a6c1b6b0e0474eaed6dbd055c0d601fd875af153976a0dc4aae75f4ea10868`
and size 51,032 bytes for the downloaded `.deb`. Both match. The executable
extracted from that authenticated package matches `/usr/bin/bwrap` byte for byte.
A second verification streams the executable directly from the package archive.
No extracted executable or maintainer script ran; the system package database,
repositories, keyrings and installed binary were not changed.

Private evidence root:
`/home/<USER>/.orchid-bwrap-requalification-20260920` (0700).
It retains signed metadata, package, extracted package contents, verification
script, metadata observations, relevant logs and advisory snapshots. The
[evidence index](phase2c2_bubblewrap_requalification_evidence.json) binds these
artifacts, including the complete archive authentication chain.

## Established update history and security stop

Relevant dpkg and apt logs record unattended upgrades from ubuntu0.1 to
ubuntu0.2 on September 18, then ubuntu0.2 to ubuntu0.3 on September 20 at
06:45:52–06:45:53 local time. Apt records `/usr/bin/unattended-upgrade` for both.
This establishes the update mechanism and timing; the human who configured or
initiated that mechanism is not established. The historical reviewed executable
was not recovered from its package, so no package-version attribution of the old
hash is asserted.

The authenticated package changelog states that ubuntu0.3 drops the
CVE-2026-87766 patches to repair Flatpak compatibility.
[Ubuntu USN-8779-2](https://ubuntu.com/security/notices/USN-8779-2) confirms the
reversion pending a complete fix; the
[Ubuntu CVE tracker](https://ubuntu.com/security/CVE-2026-87766) currently lists
Resolute as vulnerable. The
[upstream advisory](https://github.com/containers/bubblewrap/security/advisories/GHSA-pxhw-h44j-8pfx)
explains that file creation over attacker-controlled filesystem content during
sandbox setup can follow symlinks into the host. Applicability depends on the
mount/setup arguments, rather than merely the upstream version number.

Orchid delegates sandbox construction to the pinned native Codex executable
(`codex_host_qualification._sandbox_command`), including the contained test path.
Repository symlink validation and the three protected empty mount scaffolds are
existing defenses, but neither constitutes a complete argument that all native
setup over candidate-controlled content is unaffected by this vulnerability.
**This review has not demonstrated an exploit in Orchid; it also has not
established that the affected setup mechanism is safely excluded.** That unresolved
security prerequisite prevents approval. A passing fixed-sentinel probe matrix
would not by itself settle this setup vulnerability. No exploit test, host change,
downgrade or unrelated incident investigation was attempted.

## Candidate approval versus current readiness

Observed identity is established; permission to qualify was conditional on the
security review passing; current readiness additionally requires matching fresh
successful qualification. Those are distinct facts. The second prerequisite did
not pass, so the proposed typed maintenance input was not implemented and the
normal observer was not changed. An actual final normal observation rejected
`Bubblewrap identity changed` before its version subprocess. The candidate hash
was unchanged on final read. No version/help invocation ran, so an observed runtime
version for the new helper is not claimed.

No fresh native positive/denial, retirement, scaffold, managed transport/lifetime,
contained good/weakened or C1 completion proof ran. No successful qualification
record, expiry, historical receipt or dependent code binding was rewritten.
Historical qualification does not authorize the currently installed bytes.
Legacy-write/API support and production provider routing remain unchanged.

## Preservation and actual validation

All 488 C4 files/nine dependencies and 290 C1 files/one dependency matched their
original hashes. Original code bindings matched their historical Git objects.
SQLite inspection used copied database/WAL bytes and checked that original hashes
remained unchanged. C4 remains DRAFT (zero attempts/executions/reviews); C1 remains
RUNNING (one attempt, one execution, zero reviews). Original candidate and
main/control refs are unchanged. No historical fixture or live allowance was
modified; zero model/API generation and zero new grants occurred.

| Gate run in this operation | Actual result |
| --- | --- |
| Existing launch-identity, STOP_ALL and selected-operation modules | 63 passed, 8.74s |
| Original truth-slice module, independently | 11 passed, 6.41s |
| Archive authentication and installed byte comparison | Passed |
| Actual normal launch observer | Expected identity rejection, before execution |
| Full suite | Not run: early security stop |
| Native qualification and dependent proof refresh | Not run: early security stop |
| `git diff --check` | Passed |

The existing launch unit tests simulate observations; they are not native host
qualification. No tests were skipped, xfailed, deselected or altered to hide the
host prerequisite. No new maintenance-path tests are claimed because that path
was not implemented. The latest full-suite result remains the retained **930
passed, 157 failed, 51 setup errors** from the prior checkpoint, not a new run.
The retained C2 failure analysis was used rather than repeating that cascade.

C2 cannot resume native candidate dispatch on this checkpoint. It still requires
an explicitly reviewed identity with resolved security applicability, successful
native qualification and refreshed dependent proof, followed by the requested
regression gates. Remaining supervisor-to-DONE work is untouched. One report and
evidence checkpoint is committed; no push or host/package changes occurred.

## Future dependency maintenance

Keep security updates enabled. When a dependency changes, first authenticate its
exact package bytes through existing trusted archive metadata and review the
actual distribution patches/advisories. Treat unresolved applicability as a stop.
Only after that review passes, supply an exact trusted maintenance candidate to
the same launch observer for bounded generated-data qualification; normal callers
must retain strict pins. Select the identity only after required fresh probes,
refresh code-bound dependent proofs, then run the regression gates. Preserve old
receipts as history and never repin automatically or substitute digests in old
results. Separating hermetic unit tests from explicit host qualification is future
work, not a reason to suppress existing failing coverage.
