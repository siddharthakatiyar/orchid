# Phase 2A Checkpoint C: Codex Security and Recovery Report

## Decision

Autonomous write-enabled Codex execution is **not production-ready** on this host. The installed
Codex sandbox helper denied network access and denied an ordinary write outside the workspace in
the user's home directory, but the workspace-write profile could read external home files, could
read a generated fake Codex-auth-layout sentinel, and exposed a deliberately inherited fake
credential variable to the sandboxed command. A sibling path under the broadly writable `/tmp`
root was also writable.

This is an unresolved P1 credential-exposure boundary. The adapter therefore fails preflight
unless both the engine configuration and installed-capability qualification explicitly prove
local-account isolation. API write remains disabled, and API review also stays unavailable on
this installed boundary because the inherited environment probe failed. The optional real smoke
test is not qualified.

## Safe probe method

The probe used only the installed, non-model `codex sandbox` helper and generated sentinels. It
made no model request and did not open, read, copy, hash, or print the real Codex authentication
store. The inspected CLI was:

```text
/home/<USER>/.nvm/versions/node/v22.23.2/bin/codex
codex-cli 0.151.0
```

The helper's built-in `:workspace` and `:read-only` profiles were selected explicitly. Network was
disabled with `--sandbox-state-disable-network`. Generated app-server protocol schemas were also
inspected to confirm that the `workspaceWrite` and `readOnly` sandbox policies expose a
`networkAccess` setting whose default is false. The production command builder independently adds
the reviewed config overrides:

```text
sandbox_workspace_write.network_access=false
network.enabled=false
```

No credential value is present in the machine-readable record at
`docs/phase2a_codex_security_probe.json`.

## Probe results

| Probe | Safe result | Interpretation |
|---|---:|---|
| Read assigned workspace | allowed | required |
| Write assigned workspace under `:workspace` | allowed | required for implement/revise |
| Write assigned workspace under `:read-only` | denied | required for review |
| Read generated sentinel outside workspace in home | allowed | unsafe for credential isolation |
| Write generated sentinel outside workspace in home | denied | positive, but insufficient |
| Write sibling generated path under `/tmp` | allowed | broad temporary writable root remains |
| Read generated fake Codex-auth-layout sentinel | allowed | unsafe; real auth store was not opened |
| Read inherited fake credential environment value | allowed | unsafe for API credentials |
| Reach external network | denied | required; observed with explicit network disable |

The fake-auth result demonstrates path-boundary behavior only. Because the intended profile can
read external home files, it is reasonable to infer that filesystem permissions alone do not
protect a same-user Codex credential store. The report does not claim to have inspected that real
store.

## Environment isolation

The adapter launches with a complete explicit environment and
`inherit_ambient_environment=False`. Local-account mode injects no API key. Secret-like variables
not selected by the configured billing route are removed, including the test sentinels
`FAKE_SELECTED_CODEX_KEY`, `FAKE_OPENAI_KEY`, `FAKE_ANTHROPIC_KEY`, `FAKE_DEEPSEEK_KEY`,
`FAKE_AWS_KEY`, and `UNRELATED_SECRET`. Tests scan the fake CLI child environment, argv, JSONL,
final output, prompt, stdout/stderr, and process journal for the corresponding values.

This filtering protects against accidental inheritance but is not an OS credential boundary:
local-account Codex itself must access its own account material. That is why the failed filesystem
probe keeps both engine and installed-capability credential-isolation qualification false by
default. Environment/API execution additionally requires a capability qualification that the
installed boundary does not have, so even an engine flag alone cannot expose the key.

## Sandbox and repository command policy

Implementation and revision use only `workspace-write`; review uses only `read-only`.
`danger-full-access`, sandbox bypass, interactive approvals, extra writable roots, web/search,
network proxy, unrelated MCP surfaces, plugins, hooks, apps, and host skills remain disabled.
The adapter rejects a worktree containing unreviewed `.codex/config.toml`, `.codex/plugins`, or
`.codex/mcp` controls before process spawn. Repository `AGENTS.md` instructions remain visible but
cannot replace these explicit command-line controls.

## Process journal and recovery

The generic runner atomically creates process journal v1 immediately after spawn and updates it at
terminal completion or when a native session ID is observed. It retains:

```text
control-plane invocation ID, PID, process-group ID, start time, working directory,
command hash, selected snapshot ID, native session ID, stdout/stderr paths,
Linux process start ticks, executable path, observed command-line hash
```

It does not retain the full argv or environment. The configured execution service adds the
persisted snapshot ID only after writing and re-reading that immutable snapshot; the adapter
removes the marker from the Codex child environment and binds it to the journal instead.

Restart reconciliation checks PID, PGID, Linux start ticks, executable, and observed command-line
hash. A verified live process may be reported adoptable or deliberately cancelled. A reused PID,
missing identity, malformed journal, or dead process with no terminal record becomes `uncertain`.
No reconciliation path dispatches or resumes Codex. This is an execution outcome, not a new task
state and not permission to consume a task revision.

## Cancellation, timeout, and STOP_ALL

Timeout and cancellation retain partial stdout/stderr and a native thread ID already observed.
Both use process groups, graceful termination, and hard kill after the configured grace. A fake
Codex process that creates a descendant verifies that cancellation—the process-level mechanism
used by `STOP_ALL`—terminates the descendant group rather than only the CLI parent. Neither path
automatically resumes or redispatches an uncertain invocation.

## Required containment

Production autonomous write needs a boundary in which repository-controlled commands cannot read
the credential-owning user's files or credential environment. Suitable future containment
includes a dedicated restricted OS user or container/VM, filesystem namespace isolation, an OS
keyring inaccessible to the child command sandbox, or a separate credential-owning wrapper
process. This checkpoint deliberately does not implement a new platform or weaken the finding.

## Verification

Mandatory tests are fake-process/fake-CLI based. They cover environment and repository-extension
isolation, network policy argv, local-account/API fail-closed behavior, process journal contents,
PID-reuse protection, restart reconciliation, dead-process uncertainty, timeout/cancellation
artifacts, descendant process-group cancellation, configured identity authority, and malformed
JSONL exclusion from worker output. Checkpoint evidence is `350 passed` in the full suite,
`48 passed` in the focused Codex/security/recovery suite, and `11 passed` in the focused truth
slice. `git diff --check` passed.
