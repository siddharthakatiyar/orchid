# Durable root

Orchid keeps everything it must not lose under one private directory: the SQLite state database, process and
worktree journals, bare mirrors, task worktrees and logs. The default is `~/.orchid` (home taken from the passwd
database, not `$HOME`, which sandboxes rewrite).

```
~/.orchid/                0700, owned by you
  state/                  orchid.db (SQLite state), boot.json (boot marker used by recovery)
  journals/               process and managed-job journals
  mirrors/<host>/<path>.git   bare mirrors, one per remote
  worktrees/<host>/<path>/<task>   task worktrees cut from a mirror
  logs/                   process logs
  caches/<project>/<stage>/<ecosystem>/<lockfile_hash>   opt-in stage-isolated shared dependency caches (uv/pip/npm), LRU-bounded
```

## Choosing the root

First match wins:

1. `--root PATH` on `orchidctl`.
2. `$ORCHID_HOME`.
3. An optional top-level `root:` key in `config/host.yaml` (or the file named by `$ORCHID_HOST_CONFIG`); a leading
   `~` means the passwd home.
4. `~/.orchid`.

`--db PATH` still places the state database anywhere. Roots set explicitly (1, 2) are honoured wherever they point,
including a temporary directory, so existing setups keep working; the checks below that concern the *location*
apply to the default and to a configured `root:`.

## Startup check

Before any command opens state, the root is vetted. Orchid refuses to start (exit code 6, stable error `code`, the
reason and the remedy in the message) unless:

| Check | Error code |
| --- | --- |
| it is owned by the current user | `root_wrong_owner` (not fixable by Orchid) |
| mode is `0700` or tighter (no group or other bits) | `root_unsafe` (fixable) |
| it is a directory; a symlink is allowed only if its target passes every check and is not a temporary location | `root_not_directory`, `root_symlink_unexpected` |
| it is not under a temporary directory (`/tmp`, `/var/tmp`, `/dev/shm`, …) or on `tmpfs`/`ramfs` (Linux) | `root_ephemeral` |
| no ancestor is group- or world-writable without the sticky bit | `root_ancestor_writable` |
| a missing root can be created (mode `0700`) | `root_unusable` |

## `orchidctl init`

```
orchidctl init [--root PATH] [--fix-permissions] [--json]
```

Creates the root and its subdirectories with mode `0700` (or verifies them) and migrates the state database. With
`--fix-permissions` it narrows the mode of a root you already own to `0700`. It never changes ownership, never
widens a mode and never follows an unexpected symlink; those cases stay errors.
