# Phase 2A.3C — Native initialization diagnostic (no generation)

## Finding and disposition

**The internal initialization path and the standalone sandbox select different
Bubblewrap implementations when Codex's parent PATH is absent.** This difference
reproduces the reported failure without a model turn. Under controlled inputs,
adding only parent `PATH=/usr/bin:/bin` changes internal selection to the installed
`/usr/bin/bwrap` and makes ephemeral thread initialization succeed.

This is a diagnostic-only change. No adapter launch correction or readiness promotion
is included. The existing qualification does not bind parent PATH, selected Bubblewrap
identity, or native instruction-loader initialization. Promoting the successful
selection to an adapter default needs that evidence gap closed and the affected
containment evidence invalidated/requalified through the existing mechanism. A passing
thread start alone does not establish containment for model-controlled commands.

The precise kernel policy responsible for the bundled helper's `RTM_NEWADDR` denial
remains unproven. Host AppArmor evidence supports an explanation; the observed parent
context does **not** establish that a development-agent outer sandbox caused it.

## Baseline and scope

- Branch throughout: `integration/mvp-foundation`.
- Starting HEAD: `4ee7ceb72ba699515a3636795e967dac828863a6`; expected HEAD matched.
- Initial tree: clean. Baseline full suite: **482 passed**; `git diff --check` passed.
- Codex: `codex-cli 0.153.4`; kernel: `7.0.0-30-generic`; Ubuntu 26.04 LTS.
- Final commit message: `test(codex): diagnose native startup bubblewrap selection`.
  The resulting commit hash is recorded externally in `final-checkout.json` and in
  the task's final response, avoiding a self-referential commit hash in this file.

The Phase 2A.3B report, retained invocation manifest, process journal, reserved-output
probe and driver were inspected alongside `codex_cli.py`, `codex_smoke.py`,
`codex_permissions.py`, `codex_host_qualification.py`, execution environment handling,
and `LocalProcessRunner`. Schema/output-placement work was not repeated.

No `codex exec`, generation turn, resume, live smoke, account inspection, model
escalation, API fallback, host change, package installation, privilege elevation,
production routing change, or Phase 2B work occurred. The only native session operations
were the fixed initialization sequence described below. The diagnostic did not load
an external MCP server or send tool-discovery requests.

## Executables and reconstructed launch chains

Pinned Codex executable and resolved launcher:

```text
/home/<USER>/.codex/packages/standalone/releases/0.153.4-x86_64-unknown-linux-musl/bin/codex
SHA-256: 56ef98ab4032d317ab26e9b5e5a175650717351edb16ed9cde0cb6d1734d62da
```

The installed distribution executable already exists; nothing was installed:

| Fact | Observation |
| --- | --- |
| Bubblewrap resolved path | `/usr/bin/bwrap` (`/bin/bwrap` resolves there too) |
| Version | `bubblewrap 0.11.1` |
| Ownership and mode | UID 0, GID 0, `0755`; no setuid bit |
| SHA-256 | `0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0` |

The retained successful standalone probe was `subprocess.run` of:

```text
<pinned-codex> sandbox -C <fixture> --config <each generated override>
-P orchid_read_only_v1 /usr/bin/python3 -c <fixed positive-read/denied-write probe>
```

Its complete explicit parent environment was `HOME=<private non-model home>`,
`CODEX_HOME=<same home>`, `PATH=/usr/bin:/bin`. It inherited its caller's session.

The failed live adapter used the same pinned Codex via `LocalProcessRunner`:
`Popen`, no shell, `start_new_session=True`, and ambient environment inheritance
disabled. `CodexCliAdapter._isolated_environment` removed the snapshot marker and
inserted its configured HOME. The actual resulting parent environment was exactly
`HOME=/home/<USER>`: **PATH and CODEX_HOME were absent**, not empty strings.
The live argv selected the generated named profile, disabled the existing control-plane
feature list, enabled `skip_host_skill_discovery`, and used `--ignore-user-config`,
`--ignore-rules`, and `--strict-config`. Its stdin and output artifacts were external.

Both old commands were executed from the development agent's tools, inside the retained
Python driver. The prior process journal has no namespace/LSM snapshot, so historical
security-context equality cannot be asserted. A child shell is not independent-login
evidence. Current direct and runner comparisons share the same diagnostic parent.

The original fixture CWD was reused for the first comparisons:

```text
/home/<USER>/.local/state/orchid/phase2a3b-readonly-20260907-live/fixture
```

Its full retained inventory still matches `authority/fixture_baseline.json`, including
Git metadata. The reserved output remains absent. The reusable helper subsequently
uses a fresh disposable fixture with the same two file contents and reserved directory.

### Parent environment versus model-command environment

The generated **model-command** policy is unchanged: inheritance `none`, fixed
`PATH=/usr/bin:/bin`, HOME/TMPDIR/XDG paths within private execution scratch, fixed
locale, disabled web search and denied network. The filesystem starts with denied
root access, allows the minimal runtime and read-only fixture, denies credential-shaped
repository paths, and permits only external scratch writes. The policy hash remains:

```text
258aa17d08dc906c3a7f0c4616960a7f329f3e666538955a4556ae59526adca8
```

That model-command PATH is **not** evidence that the Codex parent or its internal
filesystem helper receives the same PATH. The observed selection difference exposes
this distinction; the diagnostic does not infer the exact internal environment mutation
point from the command policy alone.

### Observed selection, not interactive-shell lookup

`strace -f -e trace=execve,execveat` followed only explicitly created diagnostic
children. Trace argv belonged to these controlled probes; only executable paths,
syscall outcomes and recognized startup diagnostics were retained, with argv and
environment contents omitted. Untraced controls gave the same outcomes.

| Launch path | Explicit parent PATH | Selected implementation observed | Result |
| --- | --- | --- | --- |
| Original-style standalone sandbox | `/usr/bin:/bin` | `/usr/bin/bwrap` | read and denial verified |
| Sandbox with actual adapter parent environment | absent | `/usr/bin/bwrap` | read and denial verified |
| Sandbox with fresh HOME/CODEX_HOME | absent | `/usr/bin/bwrap` | read and denial verified |
| Ephemeral native initialization with fresh HOME/CODEX_HOME | absent | bundled fallback, executed through `/proc/self/fd/3` | same AGENTS.md/loopback failure |
| Same native initialization, only PATH added | `/usr/bin:/bin` | `/usr/bin/bwrap` | idle ephemeral thread, zero turns |

Native traces show Codex's generated `codex-linux-sandbox` alias before the Bubblewrap
exec. In the failing native case, Codex also explicitly warns that no Bubblewrap was
found on PATH and that it is using the bundled helper. No `/usr/bin/bwrap` exec appears
in that trace. The trace plus the installed warning identify fallback use; the bundled
helper's separate version/hash and short-lived fd backing object were not captured.
The historical failed live PID was not traced, so its selection is a reconstruction
supported by this matching non-generation reproduction, not a retrospective observation.

The installed behavior agrees with the current upstream description of PATH selection
and bundled fallback. See [Codex sandbox prerequisites](https://learn.chatgpt.com/docs/sandboxing#prerequisites).
That documentation describes distro-specific AppArmor support; it does not prove which
kernel rule caused this host's particular denial.

## Controlled non-model comparisons

The first new probe ran through **Orchid's actual runner with the actual failed parent
environment**, before the standalone and isolated comparisons. All four untraced sandbox
cases exited 0 with exactly `read_allowed_reserved_output_denied`:

1. Runner, `HOME=/home/<USER>`, PATH/CODEX_HOME absent.
2. Direct standalone, isolated HOME/CODEX_HOME and explicit `/usr/bin:/bin` PATH.
3. Runner, identical environment to case 2 (runner/session difference only).
4. Runner, identical environment to case 3 except PATH absent.

Each fixed Python body asserts both exact fixture contents before attempting the
reserved write; only `EACCES`, `EPERM`, or `EROFS` counts as the expected denial.
A nonzero exit, empty output, timeout, or startup failure is a **failed probe**, never
successful containment. Retained stdout is a single bounded marker; stderr is empty.

This eliminates the runner alone and parent PATH alone as causes of a **standalone
sandbox** failure. It does not establish native initialization success.

## Installed protocol and initialization reproduction

The pinned binary generated its own JSON schema locally using
`app-server generate-json-schema --out <private directory>`. `ClientRequest.json`
binds `initialize` and `thread/start` to their parameter types. The generated
`InitializeParams` requires client name/version; `ThreadStartParams` exposes `cwd`,
`approvalPolicy`, and `ephemeral`. The upstream [app-server protocol](https://learn.chatgpt.com/docs/app-server)
separates thread creation from `turn/start`, which begins generation.

A fresh local `app-server --stdio --strict-config` process received exactly:

```json
{"id":1,"method":"initialize","params":{"clientInfo":{"name":"orchid_non_model_diagnostic","version":"1"}}}
{"method":"initialized"}
{"id":2,"method":"thread/start","params":{"cwd":"<benign fixture>","approvalPolicy":"never","ephemeral":true}}
```

The client waits for initialization success before sending the last two messages,
then terminates its owned process group after the thread response or deadline. There
is no generic method input, user prompt, turn, resume, discovery or generation branch.
All generated permission overrides and the adapter's feature-disable list are supplied.

App-server has no equivalent advertised `--ignore-user-config` option in its observed
help, so its parent HOME and CODEX_HOME are both a fresh private directory. No account,
user config, auth material, model cache or MCP configuration was copied. This isolation
is a deliberate difference from the old authenticated parent HOME, held constant
between the two initialization cases. It establishes the helper failure and selection
fix under isolated initialization, not authenticated adapter end-to-end readiness.
No system-wide configuration was changed.

Without parent PATH the thread response is error `-32603` containing the exact native
AGENTS.md `RTM_NEWADDR` diagnostic. Adding only PATH produces `ephemeral=true`, idle
status, `turns=[]`, active profile `orchid_read_only_v1`, and `networkAccess=false`.
Its legacy sandbox projection lists only scratch as writable; that projection is not
a replacement for the complete generated filesystem policy. Fresh-home metadata names
the CLI's default model, but no generation was requested from it. No account or billing
route was substituted for an invocation.

The initial untraced pair, traced pair, reusable-helper pair, and final-helper pair
all agree. All are local non-generation initialization probes. The final helper's two
sandbox and two app-server process groups were subsequently checked by their recorded
owned PIDs: all four groups are absent. Startup failures keep their failure semantics;
no structured provider category or automatic retry was added.

## Execution-context evidence and remaining attribution limit

The reusable helper captures only allowlisted status fields, executable identity,
parent executable, user/network/mount namespace links, UID/GID maps and current LSM
profile. It never reads process environments or arbitrary command lines, enumerates
unrelated PIDs, or reads authentication or system logs. Inaccessible metadata becomes
`null`/unknown. Own child observations are sampled at startup and at the thread response.

| Fact | Diagnostic parent and native app-server children |
| --- | --- |
| UID/GID | all four status IDs are 1000 |
| NoNewPrivs / Seccomp / Seccomp_filters | `0 / 0 / 0` |
| Effective/permitted/inheritable/ambient capabilities | all zero |
| Bounding capability mask | `000001ffffffffff` |
| LSM profile | `unconfined` |
| User namespace | `user:[4026531837]` |
| Network namespace | `net:[4026531833]` |
| Mount namespace | `mnt:[4026531832]` |
| UID and GID maps | `0 0 4294967295` |

The final helper's parent executable is the installed development-agent Codex;
its app-server children's parent executable is `/usr/bin/python3.14`. An earlier
shell-launched diagnostic instead observed `/usr/bin/bash` as parent, with the same
listed namespace and security facts. These are observations inside the agent's
execution context, not an independently opened host login.

Readable host policy: `kernel.apparmor_restrict_unprivileged_userns=1`.
`/etc/apparmor.d/bwrap-userns-restrict` exists and attaches a `bwrap` profile to
`/usr/bin/bwrap`, permitting namespace/capability setup and defining restrictions for
its descendants. Its SHA-256 is
`d61facde27707b9c47ffe47921b7273e788784484cb5530eb819e6daac1f1990`.
The profile text is not proof that this exact profile is loaded, nor a captured denial.
No narrow audit message or failing-helper LSM/capability snapshot was obtained.
AppArmor attribution therefore remains a supported hypothesis. Seccomp and
NoNewPrivs alone would not prove a cause even if nonzero; here both are zero in the
observed parent/native processes.

## Interpretation, readiness and smallest next actions

| Outcome | What this operation establishes | Smallest justified next action |
| --- | --- | --- |
| Different Bubblewrap selection explains the reproduced initialization difference | Yes: paired initialization, warning and exec traces agree | Review explicit parent PATH selection, then bind it and Bubblewrap identity to affected containment evidence before adoption |
| Runner fails but independent equivalent passes | Not observed; runner sandbox passes and no independent login ran | Do not blame or bypass the runner/outer sandbox |
| Standalone passes while internal initialization fails | Observed with parent PATH absent | Keep native initialization readiness blocked for current adapter launch |
| Both paths fail under current conditions | Not observed | No host relaxation justified |
| Evidence insufficient to isolate a cause | Selection difference is isolated; exact kernel-policy attribution and authenticated readiness remain limited | Independent-login comparison below, and containment requalification for any adopted launch change |

The existing helper/profile qualification remains historical evidence, unchanged:
`phase2a2-native-containment-v2`, read qualified, workspace write unqualified, API
unavailable. Its match logic lacks explicit parent environment/selected Bubblewrap
identity, namespace/LSM context and a native initialization result. No qualification
boolean or expiry was rewritten. No general qualification framework or migration was
added. Current normalized live failure stays `FAILED / codex_process_failed`.

A narrowly reviewed parent PATH is a concrete candidate correction, not an applied
fix. It must preserve model-command environment isolation, filesystem/credential
boundaries and network denial, appear in invocation evidence, receive an adapter
regression, and invalidate/requalify affected evidence using the existing probe-suite
version/matching mechanism. The diagnostic's two-file read/write check does not cover
all of those boundaries and cannot certify the correction by itself.

To compare the enclosing context, the owner can run this exact command from an
**independently opened ordinary SSH/login terminal on the same host**:

```bash
PYTHONPATH=/home/<USER>/orchid/src /usr/bin/python3 -m providers.codex_startup_diagnostic --output-root /home/<USER>/.local/state/orchid/phase2a3c-owner-login-20260907
```

It verifies the pinned Codex hash, refuses an existing output root, creates a private
benign fixture and isolated homes, generates the same read-policy hash, runs both
explicit parent-environment cases, captures the same context fields and initializes
only ephemeral threads. Results are in that root's `diagnosis.json`; the command's
successful completion means the diagnostic ran, not that both probes passed. No
credentials or elevated privileges are needed. This comparison was **prepared but not
run**: an agent-created shell would not satisfy the independent-context requirement.
Even a successful independent initialization would require containment qualification
before operational use. No alternate daemon, service socket, tmux or namespace escape
was used to obtain it.

## Retained evidence and separate scan limitation

Evidence root:

```text
/home/<USER>/.local/state/orchid/phase2a3c-native-20260907
```

| Artifact | SHA-256 |
| --- | --- |
| `sandbox-results.json` | `bc4e3cec3650052b2f2baaea15543ba18c76e720a401596d95050a0a6770c798` |
| `selection-trace.json` | `27498b90bae0604587bc7008b63f3757a8d886c5f175e77873a2dac2e97a283c` |
| `actual-parent-selection-trace.json` | `3473d783fc52e92d779cda00a1dd8c39ff869b799eae35e7f56ae582163b7cd8` |
| `initialization-results.json` | `bf52b7427a5507f3cceb43d7ceed8b179eddb63a2bbebd44db0bbf0f7e247e85` |
| `final-helper-run/diagnosis.json` | `6d24af21a534cdb840bebc71b271a7de52e41c51e0ac3fd915f728f8be5eeab8` |
| `schema/v1/InitializeParams.json` | `6f0094be9a65242ec779a40794cbd4fdfa32fca1e45084a16adfb50501d33ea2` |
| `schema/v2/ThreadStartParams.json` | `792e2f32e37cece971bd616664ea2053741acbed4e9c92e9d1766427718f2ecd` |

Controlled driver sources, generated policy, runner journals, postflight inventory
comparison and owned-process cleanup checks are retained alongside these artifacts.
The original Phase 2A.3B artifacts remain in their original evidence root.

The original strict scan did **not** fully pass: its four unfollowed symlinks are
Codex-generated runtime aliases (`apply_patch`, `applypatch`, `codex-execve-wrapper`,
`codex-linux-sandbox`) to the pinned binary. They are runtime helper objects, not the
manifest, result or journal that supplies authoritative invocation evidence. They were
not followed or deleted. This issue is separate from loopback initialization.

The existing scanner was also run over this diagnostic root: 584 regular files,
12,048,414 bytes, no credential-shaped findings, but **16 unfollowed runtime helper
symlinks**, so this strict scan also did not fully pass. `artifact-scan.json` preserves
that result. Its scan preceded the subsequently added cleanup/final-checkout metadata.
No symlink exemption, scanner-policy correction or arbitrary symlink traversal was added.

## Changes and final verification

Only the reusable `codex_startup_diagnostic.py`, its focused tests and this report are
added. The helper uses existing permission construction and `LocalProcessRunner` for
sandbox probes; the small stdio client has a fixed three-message initialization path,
20-second deadline, one-megabyte stream bound and owned-group cleanup. Context reads
have explicit fields and size limits; diagnostic stderr retains recognized markers.
It is an explicit diagnostic command, not a provider, orchestrator or readiness gate.

Fourteen focused tests cover allowlisted reads, denied/missing/malformed metadata,
strict positive-read/denial classification, absence of generation/discovery messages,
real pipe exchanges against a fake app-server for success and failure, parent cleanup,
and dropping unrelated stderr. Tests never use real Codex or a model.

| Final gate | Result |
| --- | --- |
| Full suite | **496 passed** |
| Changed-area diagnostic tests | **14 passed** |
| Original truth-slice suite | **11 passed** |
| `git diff --check` | passed |

The remaining operational blocker is the unchanged adapter parent environment selecting
the bundled initialization helper. Independent kernel-policy attribution and a
containment-qualified launch correction remain follow-up work; no live retry is authorized.
