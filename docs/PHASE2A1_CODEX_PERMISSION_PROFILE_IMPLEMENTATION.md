# Phase 2A.1 Checkpoint B: Execution-Scoped Permission Profiles

> Historical implementation notice: Phase 2A.2 adds bounded glob scanning and narrows the
> implementation workspace root to read-only plus exact existing owned-file grants. On installed
> Codex 0.153.4, that safer write shape fails closed in bubblewrap and is not write-qualified.
> See `docs/PHASE2A2_CONFIGURATION_QUALIFICATION_REPORT.md`.

## Result

The Codex adapter now prepares one deterministic native permission profile and one fresh private
scratch tree for every invocation. Implementation and revision select
`orchid_workspace_only_v1`; review selects `orchid_read_only_v1`. Native-profile execution does
not pass `--sandbox`, `sandbox_mode`, or `sandbox_workspace_write.*`.

This checkpoint implements the boundary but does not qualify autonomous Codex. Local-account
credential-isolation readiness still depends on the host-bound Checkpoint C evidence.

## Generated implementation profile

`orchid_workspace_only_v1` extends `:workspace` and resolves the following effective rules at
invocation preparation:

```text
:root = deny
:minimal = read
:tmpdir = deny
:slash_tmp = deny
:workspace_roots "." = write
:workspace_roots ".git" = read
:workspace_roots "**/.git" = deny
:workspace_roots "**/.git/**" = deny
:workspace_roots ".codex/**" = deny
:workspace_roots ".env" = deny
:workspace_roots ".env.*" = deny
:workspace_roots "**/.codex/**" = deny
:workspace_roots "**/.env" = deny
:workspace_roots "**/.env.*" = deny
<fresh invocation scratch> = write
<exact installed Codex runtime files> = read
<validated Git worktree metadata, when external> = read
network.enabled = false
network.dangerously_allow_all_unix_sockets = false
network.unix_sockets = {}
```

The installed bwrap backend fails to start when a direct `.codex = deny` directory rule targets a
nonexistent path. The installed-safe equivalent is `.codex/** = deny`, which was behaviorally
verified against a generated file. Repository preflight independently rejects
`.codex/config.toml`, `.codex/plugins`, and `.codex/mcp` before spawn. No policy was weakened to
work around the backend behavior.

## Generated review profile

`orchid_read_only_v1` does not inherit the writable built-in profile. It uses the same root,
minimal-runtime, temporary-path, environment-file, `.codex`, network, Unix-socket, and exact
runtime rules, with:

```text
:workspace_roots "." = read
<fresh invocation scratch> = write
```

There is no other write rule. Codex parent-process output collection remains outside the authority
of model-controlled commands, so the repository does not need to become writable for structured
output.

## Scratch and shell environment

The engine supplies an absolute control-plane scratch base outside the worktree. Every invocation
atomically creates a private `0700` tree containing only:

```text
<invocation>/
  home/
  tmp/
  cache/
  config/
```

The profile grants that exact invocation root and no sibling. Model-controlled commands use
`shell_environment_policy.inherit = "none"` and the explicit values:

```text
HOME=<scratch>/home
TMPDIR=<scratch>/tmp
XDG_CONFIG_HOME=<scratch>/config
XDG_CACHE_HOME=<scratch>/cache
PATH=/usr/bin:/bin
LANG=C.UTF-8
LC_ALL=C.UTF-8
```

`CODEX_HOME`, the real `HOME`, SSH/DBus/GPG agent variables, and unrelated secret-like variables
are absent from this shell policy. The Codex parent process receives a separately configured real
home (and optional existing `CODEX_HOME`) for local-account authentication; no authentication file
is read or copied by Orchid. Successful execution removes only its invocation scratch. Failed
execution retains the private bounded tree with the existing process evidence.

## Repository escape controls

Before scratch or model process creation, the adapter now rejects:

- any worktree symlink whose resolved target is outside the worktree, while allowing internal
  symlinks;
- absolute or parent-traversing owned/prohibited file policy entries;
- context-packet path fields that are absolute outside the worktree, traverse parents, or resolve
  through an escaping symlink;
- an output path that no longer resolves inside the worktree;
- malformed, symlinked, or repository-external Git control metadata.

Normal linked-worktree Git metadata is granted exact read access only when it resolves beneath the
authoritative repository's `.git` tree. Workspace write rules are overridden by read-only `.git`
rules, so model-controlled Git metadata mutation is not authorized.

## Toolchain policy

The model shell PATH contains only `/usr/bin:/bin`. The installed Codex native runtime receives an
exact read rule because this host installs it below nvm; neither nvm nor the home directory is
granted broadly. System `/usr/bin/git`, `/usr/bin/python3`, and `/usr/bin/bash` come from
`:minimal`. Workspace-local virtual environments or `node_modules` may be invoked by exact path
under the already-authorized worktree. Production projects should prefer workspace-local
toolchains instead of requesting user-home runtime grants.

## Command builder

Native-profile invocations pass the complete `permissions.<name>` table,
`default_permissions`, and shell environment through deterministic `--config` session flags. They
also pass `--ignore-user-config`, `--ignore-rules`, `--strict-config`, explicit non-interactive
approval, exact working directory and model, JSONL, and structured-output paths. Optional apps,
plugins, MCP-adjacent surfaces, hooks, skills, browser/computer tools, permission escalation, web
search, and network-proxy features remain disabled.

The legacy read-only/workspace-write builder remains only for deterministic compatibility tests.
It is not used by the adapter and cannot satisfy the new preflight capability set.
