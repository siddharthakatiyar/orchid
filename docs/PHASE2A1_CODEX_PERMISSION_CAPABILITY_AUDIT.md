# Phase 2A.1 Checkpoint A: Native Permission-Profile Capability Audit

## Decision

The installed `codex-cli 0.151.0` supports the native custom-permission-profile
features required to begin Checkpoint B. This is a capability decision, not a
credential-isolation qualification. Both local-account and API credential-isolation facts remain
false until the complete non-model containment suite passes.

No model request occurred. The audit code did not open the real authentication file, and the
operation did not read, copy, hash, print, or move it. Global `~/.codex/config.toml` was not
modified. Schema/config-resolution probes used an empty temporary `CODEX_HOME`; the separate,
sanitized `codex login status` observation reported `Logged in using ChatGPT` without exposing a
credential value.

## Installed observations

The installed binary reported `codex-cli 0.151.0`. Its `exec` help exposes complete TOML session
overrides, `--ignore-user-config` (with the explicit statement that authentication still uses
`CODEX_HOME`), `--ignore-rules`, `--strict-config`, model selection, JSONL, and structured output.
Its non-model `sandbox` helper exposes named profile selection as
`-P, --permission-profile <NAME>`.

An app-server protocol schema was generated locally under an empty temporary `CODEX_HOME`. It
exposes named permission profiles, `default_permissions`, profile ancestry, runtime workspace
roots, filesystem access modes, network policy, and the rule that permission profiles cannot be
combined with legacy sandbox policy. A non-model `config/read` request resolved session-flag
overrides containing all of:

```text
default_permissions = "audit"
permissions.audit.extends = ":workspace"
permissions.audit.filesystem.":root" = "deny"
permissions.audit.filesystem.":minimal" = "read"
permissions.audit.filesystem.":tmpdir" = "deny"
permissions.audit.filesystem.":slash_tmp" = "deny"
permissions.audit.filesystem.":workspace_roots"."." = "read"
permissions.audit.network.enabled = false
shell_environment_policy.inherit = "none"
shell_environment_policy.set = { HOME, TMPDIR, PATH }
```

The helper selected that generated profile, executed a trusted runtime command, read the assigned
workspace, denied a generated file outside the workspace under the user's home, and denied `/tmp`.
The root-deny profile needed one exact read grant for the installed native Codex executable because
this host's npm installation places it below the user's nvm directory. This is an approved exact
runtime file, not a grant to nvm or the home directory.

## Capability facts

| Installed capability | Result |
|---|---:|
| Named custom permission profiles | supported |
| `default_permissions` | supported |
| `permissions.<name>.extends` and `:workspace` | supported |
| `:root = deny` | supported |
| `:minimal = read` | supported |
| `:workspace_roots` rules | supported |
| `:tmpdir = deny` | supported |
| `:slash_tmp = deny` | supported |
| Filesystem read/write/deny rules | supported |
| `network.enabled = false` | supported |
| One-execution profile selection | supported |
| User-config isolation | supported |
| Local-account auth with isolated config | supported by installed help/status |
| `shell_environment_policy.inherit = none` | supported |
| Explicit shell environment setting | supported |

The sanitized machine-readable facts are in
`docs/phase2a1_codex_permission_capabilities.json`.

## One execution, one permission mechanism

Permission-profile mode must not contain `--sandbox`, `sandbox_mode`, or any
`sandbox_workspace_write.*` setting. The installed protocol schema explicitly marks the two modes
as mutually exclusive, and the control-plane validator now fails closed if they are mixed. The old
sandbox builder remains unchanged at this checkpoint and is not newly qualified.

## Execution-scoped configuration strategy

Checkpoint B is authorized to use only per-invocation `--config` session overrides:

1. pass `--ignore-user-config` so `$CODEX_HOME/config.toml` is not loaded;
2. supply the entire generated `permissions` table and `default_permissions` as session overrides;
3. keep the normal parent-process `CODEX_HOME` only so the Codex parent can use existing
   local-account authentication;
4. pass `--ignore-rules`, disable optional plugin/MCP/app/hook/skill/network features, and reject
   repository `.codex` controls before spawn;
5. do not pass `--profile`, do not create a file under the real `CODEX_HOME`, and do not copy auth
   material.

The generated configuration contains absolute worktree, scratch, and exact runtime paths but no
credentials. Repository content cannot supply or replace the profile.

## Checkpoint A boundary

`CUSTOM_PERMISSION_PROFILE_UNAVAILABLE` does not apply on this installed binary. Checkpoint B is
authorized. Autonomous Codex remains disabled until Checkpoint C proves both profiles and binds
host-specific qualification evidence.
