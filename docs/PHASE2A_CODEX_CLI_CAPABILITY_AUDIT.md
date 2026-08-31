# Phase 2A Installed Codex CLI Capability Audit

## Safe observation

The audit ran against the installed binary at
`/home/<USER>/.nvm/versions/node/v22.23.2/bin/codex`. It did not read
`~/.codex/auth.json`, token contents, keyring contents, or a complete user configuration.

Observed commands were:

```text
command -v codex
codex --version
codex --help
codex exec --help
codex exec resume --help
codex login status
codex doctor --help
codex doctor --json
codex debug --help
codex debug models --help
codex debug models --bundled
codex features list
```

`codex doctor --json` is documented by its help as redacted, but it produced no output and
remained live beyond 30 seconds. Only the audit processes started for that command were stopped.
No doctor result is inferred.

## Installed result

| Capability | Observation |
|---|---|
| Binary | Present at the path above |
| Version | `codex-cli 0.151.0` |
| Non-interactive exec | Supported |
| JSONL events | `codex exec --json` supported |
| JSON Schema final response | `--output-schema <FILE>` supported |
| Last-message artifact | `--output-last-message <FILE>` supported |
| Explicit model | `--model <MODEL>` supported |
| New-run working directory | `--cd <DIR>` supported |
| Resume | `codex exec resume [SESSION_ID]` supported |
| Sandbox | `read-only`, `workspace-write`, and `danger-full-access` are recognized; the adapter forbids the last |
| Approval policy | Root `--ask-for-approval never` supported |
| User-config isolation | `--ignore-user-config` supported; authentication still uses `CODEX_HOME` |
| Repository/user exec-policy isolation | `--ignore-rules` supported |
| Config/feature overrides | `--config`, `--enable`, and `--disable` supported |
| Login-status probe | Supported; returned `Logged in using ChatGPT` |
| Observed auth mode | Normalized to `local_account` |
| CLI-native network denial | No explicit safe network-denial capability was observed |

The last row is fail-closed: prompt text is not considered network containment, so the installed
record sets `supports_network_isolation` to false. A real adapter preflight cannot become ready
until an execution boundary independently proves network isolation.

## Bundled model IDs

`codex debug models --bundled` was used to avoid a catalog refresh or model call. It exposed the
following shipped IDs:

```text
gpt-5.6-sol
gpt-5.6-terra
gpt-5.6-luna
gpt-daybreak-blue-latest
gpt-daybreak-red-latest
gpt-5.5
gpt-5.4
gpt-5.4-mini
gpt-5.2
codex-auto-review
```

This is bundled visibility, not proof of account entitlement or capacity. Preflight can reject a
configured ID that is absent, but it does not make a paid call to prove entitlement.

## Feature isolation

The installed feature registry safely exposed explicit feature names. The command builder disables
apps, browser surfaces, hooks, image generation, multi-agent dispatch, network proxy/search,
plugins and plugin sharing, skill/MCP dependency installation, host skill search, MCP elicitation,
and workspace dependency discovery. It enables `skip_host_skill_discovery`. User config and
exec-policy rules are ignored. Repository `AGENTS.md` instructions are not ignored.

The adapter also refuses a worktree containing unreviewed `.codex/config.toml`, `.codex/plugins`,
or `.codex/mcp` controls. This preserves repository instructions without letting repository Codex
configuration widen the control-plane sandbox or tool policy.

## Machine-readable record

The sanitized record is `docs/phase2a_codex_cli_capabilities.json`. It contains no credential
value, user configuration content, auth-store content, or refreshed provider response.
