# Standing per-project execution policy

Today every live provider call needs its own owner authorization (one call, no retries). That cannot work once
another system submits tasks. A **standing policy** is the owner's durable answer to "what may Orchid do in this
project without asking again". It covers routine work; anything outside it still needs a per-call grant.

**Default: no standing policy.** A project without one behaves exactly as before: nothing is consulted, nothing is
recorded, every grant requirement is unchanged.

## The record

One record per project (`project_id`), stored in `project_policies` (migration `0004`), validated on every write.
Every list defaults to empty, which allows nothing.

```json
{
  "policy_version": 1,
  "allowed_engines": ["codex_cli"],
  "allowed_providers": ["openai_primary"],
  "allowed_commands": ["git status", "ruff check"],
  "test_commands": ["pytest -q"],
  "network": {"mode": "allowlist", "allowlist": ["github.com"]},
  "max_runtime_seconds": 1800,
  "budget": {"max_usd_per_task": 5, "max_usd_per_day": 20},
  "human_grant_required": ["deploy", "escalation", "merge", "paid_api_spend"]
}
```

| Field | Meaning |
| --- | --- |
| `allowed_engines`, `allowed_providers` | Engine and provider aliases from the control-plane configuration that may be used. |
| `allowed_commands`, `test_commands` | Argv **prefixes** (`pytest -q` allows `pytest -q tests/x.py`, not `pytest`, not `sh -c ...`). Shell syntax (`; & \| $ \` < >`) is rejected when the policy is written. Required test commands must be in `test_commands`; `allowed_commands` also accepts every test command. For git, pytest and file readers, what follows the prefix is also checked (see [argument checks](#argument-checks)). |
| `network` | `none` (default), `allowlist` (hosts listed) or `unrestricted`. |
| `integration_mode` | Optional per-repository integration choice (`local_ff` or `pull_request`). See [pull request integration](EXECUTION_API.md#pull-request-integration). |
| `max_runtime_seconds` | Required. A call whose timeout is longer is outside the policy. |
| `budget` | `max_usd_per_task` and `max_usd_per_day`, default 0. |
| `scope_amendment` | Optional. Lets a task's `owned_files` grow by a recorded decision: `auto_approve`, `never`, `max_paths_per_task`, `max_amendments_per_task`, `implicit_requests`. Absent = off, and absent from the stored document, so existing policy hashes do not change. See [SCOPE_AMENDMENTS.md](SCOPE_AMENDMENTS.md). |
| `human_grant_required` | Actions that always need a human grant. Default `paid_api_spend`, `escalation`, `deploy`, `merge`. Known names: those plus `credential_use`. Removing a name is the owner's explicit choice to pre-authorize it. |

## How it is consulted

`policy.gate.authorize` is the single decision point and the supervisor calls it:

1. **Provider calls.** After routing selects a target and before anything is invoked, the selected engine, provider,
   billing mode and timeout are evaluated against the policy.
2. **Verification.** Before the deterministic verifier runs the task's required tests, each test command is evaluated.
3. **Escalation routes.** `escalation_authorized` in the routing request is true only if the policy exists and the owner
   removed `escalation` from `human_grant_required`.

The result is one of:

| Source | When | What happens |
| --- | --- | --- |
| `no_policy` | the project has no policy | nothing recorded; the existing per-call mechanism applies untouched |
| `standing_policy` | the request is inside the policy | proceeds without a grant |
| `per_call_grant` | outside the policy, but a grant is attached to the run | proceeds; the grant is still verified by its own code |
| `grant_required` | outside the policy, no grant | the task is `BLOCKED` with reason `policy_grant_required:<codes>` before anything runs |

A run that consulted a policy leaves one `policy_authorization` artifact per decision (source, reason codes, policy
version and hash) and cites it as the block evidence. The grant that counts as "attached" is whatever the run already
carries: a restricted-trial authorization on the offline candidate route or an operator review-continuation
authorization. Those files are still verified exactly as before.

Reason codes: `engine_not_allowed`, `provider_not_allowed`, `runtime_exceeds_policy`, `command_not_allowed`,
`test_command_not_allowed`, `command_option_not_allowed`, `command_path_outside_worktree`, `network_not_allowed`, `paid_api_spend_needs_grant`, `budget_not_established`,
`budget_exceeded`, `escalation_needs_grant`, `<action>_needs_grant`.

A task blocked this way is recoverable: the owner widens the policy (`orchidctl policy set`) and moves the task
`BLOCKED -> READY`. There is no per-call grant for test commands today, so those are only ever opened by changing the policy.

## Argument checks

A prefix match alone would let an allowed command become another one through its options: `git diff --output=<path>`
writes anywhere, `python3 -m pytest -p <plugin>` imports code by name, `cat ~/.ssh/id_rsa` reads host secrets. After a
prefix match, `policy/arguments.py` parses the whole argv of the commands below and refuses with
`command_option_not_allowed` or `command_path_outside_worktree`.

| Command | Rule |
| --- | --- |
| `git` | **Allowlist.** Before the subcommand only `--no-pager`, `-P`, `--no-optional-locks`, `--literal-pathspecs`, `--no-advice`, `--no-replace-objects` (so `-c`, `--config-env`, `--exec-path`, `--git-dir`, `--work-tree`, `--namespace`, `-C`, `--super-prefix`, `--attr-source`, `-p` are refused). `status`, `diff`, `log`, `show`, `add`, `commit`, `rev-parse` accept only their listed options, spelled exactly: `--outp` is refused although git expands it. Not listed: `--output`, `--ext-diff`, `--textconv` (these two only enable helpers named in host git config and are never needed to read a change; `--no-ext-diff`/`--no-textconv` stay), `--no-index`, `-O<orderfile>`, `--show-signature`, `commit --template`/`-t`, `-e`, `-c`, `-p`, `-S`, `--pathspec-from-file`. `commit -F`/`--file` must name a file in the worktree (`-F -` is stdin). `commit --no-verify` is allowed: it only skips hooks. `add -A` is allowed: it stages the worker's own worktree. Revisions and pathspecs must not name a path outside the worktree (`git diff /etc/hosts f` silently diffs outside the repository). Other subcommands keep prefix behaviour with a best-effort denylist (`--upload-pack`, `--receive-pack`, `--exec`, `--template`, `--output*`, `--config`, `format-patch -o`, `grep -O`, `rebase -x`, ...). |
| `pytest`, `py.test`, `python[3[.N]] -m pytest`, `uv run ... pytest` | **Denylist**, because installed plugins add options an allowlist cannot know. Refused: `-p <name>` (`-p no:<name>` only disables a plugin and stays allowed), `-c`, `--config-file`, `--inifile`, `-o`/`--override-ini`, `--rootdir`, `--confcutdir`, `--pyargs` (test arguments would name modules outside the worktree), `--pdbcls`, any argument starting with `@` (argparse reads more arguments from that file, also when it is an option value such as `-k @args`; `--opt=@x` is refused too), a `-W`/`--pythonwarnings` category naming a module (`error::pkg.Warn` imports `pkg`). `--basetemp` (deleted and recreated), `--junitxml`, `--log-file`, `--resultlog`, `--report-log`, `--debug=` must be inside the worktree, as must test paths (`tests/x.py::name`). Short clusters are expanded (`-qpfoo` is `-q -p foo`, `-po` is `-p o`) and long names are matched by prefix too. `--import-mode` is allowed: it only chooses how already-collected test files are imported. Python options before `-m` cannot appear, because the entry pins `python3 -m pytest`. |
| `ls`, `cat`, `head`, `tail`, `wc`, `stat`, `file`, `nl`, `du`, `tree`, `grep`, `egrep`, `fgrep`, `rg`, `find` | Every path argument and option value must be inside the worktree. Not checked: the grep/rg pattern (the first positional, unless `-e`/`-f`/`--regexp`/`--file` or `rg --files` gives it), `-e` values, and rg glob/type/replacement values (`-g`, `--iglob`, `-t`, `-T`, `-r`, ...). grep (`-A -B -C -D -d -e -f -m`) and rg value-taking short options are modelled per tool: the first value-taking letter of a cluster takes the rest of it or the next token (`-drecurse`, `-tpy`, `-A 3`); a long option takes a separate value only when its exact name is known to take one, so an unknown option never hides the token after it. find's leading options (GNU `-H -P -D <opts> -O<level>`, BSD `-E -H -P -X -d -s -x` and `-f <path>`) are skipped, and every starting point up to the first primary is checked. Refused: `rg --pre`, `rg --hostname-bin`, `find -exec`, `-execdir`, `-ok`, `-okdir`, `-delete`, `-fprint*`, `-fls`; options that read the list of files from a file (`wc`/`du --files0-from`, `file -f`/`--files-from`, `tree --fromfile`, `find -files0-from`); recursion through symbolic links (`grep -R`/`--dereference-recursive`, BSD `grep -S`, `rg -L`/`--follow`, `find -L`/`-follow`, `du -L`/`--dereference`, `tree -l`, `ls -L`/`--dereference`); `tree -o`/`--output` (writes a file) and `tree -R` (re-runs tree through a shell). `grep -r` stays allowed. |

A path is outside when it starts with `~`, escapes with `..`, or is absolute and not inside the worktree. The T3
approval gate passes the attempt worktree, so relative paths are resolved against it and symlinks pointing outside are
caught. Verification test commands carry no worktree and are checked lexically (no absolute path, `~` or `..` escape).

**Owner control.** A risky option or path written into the policy entry itself is the owner's explicit choice and still
matches as written: with `"git diff --output"` listed, `git diff --output report.txt` is allowed; with
`"python3 -m pytest -p myplugin"`, that plugin loads but `-p other` after it does not. Only what follows the entry is
checked; when several entries match, the longest decides.

**Known limits.** Every other command (`make test`, `ruff check`, `npm test`, ...) is still matched by prefix only; an
entry such as `python3`, `sh` or `make` allows whatever follows it, so list the narrowest prefix that works. Options
added by pytest plugins are not checked (`--cov-report=html:<dir>`), nor are environment variables (`PYTEST_ADDOPTS`) or
the worktree's own configuration (`addopts` in `pyproject.toml`, `conftest.py`), which run the worker's code by design.
An unknown pytest short flag is read as a flag, so `-nauto` is refused (it contains `o`); write `-n auto`. Default git
behaviour still runs helpers named in host git config (textconv and external diff drivers, hooks, the pager); the
worker cannot change that configuration through a file approval (`.git` is protected).

## Not covered yet

- **Paid API spend** stays a per-call grant by default. Even when the owner removes `paid_api_spend` from
  `human_grant_required`, a call is only inside the policy if its estimated cost is known and within
  `max_usd_per_task`; Orchid does not yet estimate per-call cost, so it reports `budget_not_established`. `max_usd_per_day`
  is recorded and validated but not yet enforced.
- **The Codex restricted-trial and OpenCode review grants** are hash-bound, one-use controller records verified deep in
  the candidate pipeline (`providers/codex_trial_authorization.py` and the managed-job code). The standing policy decides
  whether a *call* needs one; it does not mint or replace them. Making routine Codex work run without a trial grant means
  changing the host-pinned and managed-job files, which this change does not touch.
- Network and `allowed_commands` are decided by the policy but enforced only where Orchid launches the command through
  the gate (test commands today); sandbox-level egress control is the Phase 3 work.

## `orchidctl policy`

```
orchidctl policy show [--project P] [--history] [--json]
orchidctl policy set --project P <file|-|json> [--reason R] [--json]
orchidctl policy clear --project P [--reason R] [--json]
```

- `show --project P` prints the policy (`"policy": null` when none). Without `--project` it lists every policy.
  `--history` adds the journal.
- `set` validates the whole document (all problems listed, exit 2) and replaces the policy. Setting an identical
  document changes nothing.
- `clear` removes the policy, returning the project to per-call grants.

JSON documents carry `kind` (`policy` or `policy_list`) and `schema_version`; they are orchidctl-local shapes the
Execution API draft does not define.

## Journal

Every `set` and `clear` appends a row to `policy_journal` in the same transaction as the change: sequence, project,
action, actor (`operator` for the CLI), reason, and the full before and after documents with their SHA-256. The table
is append-only: triggers abort any `UPDATE` or `DELETE`.

## `flaky_reruns`

An integer 0 to 5, default 0 (off; absent from the stored document, so existing policy hashes do not change). When a
required test (any command) fails, the **full original command** is rerun, unchanged, up to this many times before the gate fails. No case selection is used, so the whole suite reruns (bounded). Attempts are reserved durably before launch, so the budget holds across restarts and an interrupted attempt is never replenished; a pass on rerun is recorded as a
visible `flaky` verdict, not hidden (see [EXECUTION_API.md](EXECUTION_API.md#events)). The setting is read from the durable policy
whenever tests run.

## `context_provider` and the service

`orchidctl.service.build_supervisor(ctx, project_id, repo_path, ...)` is the one place a service-managed supervisor is built.
It reads the project's standing policy and passes `context_provider` (a `ContextOSProvider`, or none when absent or
`enabled: false`) to the supervisor, so `orchidctl policy set` takes effect on the next supervisor built. The supervisor is bound to that project and refuses a ticket naming another one. Disabling the provider after a dispatch does not strand a running task: the recorded packet is reused and a `context_provider_disabled` event notes it.
See [CONTEXTOS_PROVIDER.md](CONTEXTOS_PROVIDER.md).

## `test_selection` (affected-test selection in `SELF_TEST`)

**Default: off** (absent from the stored document, so existing policy hashes and verification artifacts are byte-identical).

```json
"test_selection": {
  "mode": "affected",
  "fallback": "full",
  "always_run": ["tests/test_smoke.py"],
  "full_run_patterns": ["config/*.yaml"],
  "depth": 2
}
```

| Field | Meaning |
| --- | --- |
| `mode` | `"full"` (default, off) or `"affected"`. |
| `fallback` | `"full"` (the only supported fallback; fail closed). |
| `always_run` | Optional list of required `test_id`s (which run their full command) and/or safe worktree-relative pytest selectors always appended to selected targets. |
| `full_run_patterns` | Optional extra relative glob patterns that force a full run in addition to the built-in config/build/lock/test-infrastructure patterns (`pyproject.toml`, `conftest.py`, `uv.lock`, `package-lock.json`, `.github/**`, ...). |
| `depth` | Optional ContextOS impact traversal depth in `[1, 12]` (default `2`). |

When `mode: "affected"` is set:

- **`SELF_TEST` (`stage="candidate"`):** using the same hardened `--no-renames`, NUL-delimited, `--ignore-submodules=none` changed-file list as scope verification, if `context_provider.enabled` is true and no changed file touches submodules/gitlinks or config/build/test-infra patterns, Orchid queries `contextos impact --json` for the candidate diff (`base_sha..head_sha`) and narrows recognised pytest required-test commands to the affected test files/node ids (verified against the worktree's files and Python AST) plus any `always_run` selectors. Every narrowed command is re-checked against the standing policy.
- **Fail closed to full:** Orchid runs the full required test command whenever `context_provider` is disabled, ContextOS is unavailable/times out/returns invalid JSON, the impact report is truncated/partial/has warnings/unknown repos/unindexed non-test files (including changed helper modules under `tests/` that do not match pytest's `python_files` patterns)/stale links, any changed entry is a submodule/gitlink or touches config/build files (including `.gitmodules` and `conftest.py`), pytest CLI options or config `addopts` enable doctests (`--doctest-modules`, `--doctest-glob`, etc.) or other collection-widening options, an `always_run` selector is missing, changed non-test files map to no test selectors, or a required test is not a recognised pytest command.
- **`INTEGRATION` (`stage="integration"`):** always runs the **full** required test suite (never weakens the final gate).
- **Observability and recovery:** the chosen mode, reason code, selectors and per-test commands are recorded in `verification.json` (`test_selection`), as a durable `test_selection` artifact (reused on recovery), and as a `test_selection` event (mapped to `state_changed` on `/v1/events`).

## `dependency_cache` (shared per-project dependency caches)

**Default: off** (opt-in per project so existing policy hashes and test environments are unchanged until enabled).

```json
"dependency_cache": {
  "enabled": true,
  "ecosystems": ["uv", "pip", "npm"],
  "max_bytes": 1073741824
}
```

| Field | Meaning |
| --- | --- |
| `enabled` | `false` (default) or `true`. |
| `ecosystems` | Optional non-empty subset of `["uv", "pip", "npm"]` (default: all three). |
| `max_bytes` | Optional per-project cache size cap in bytes, in `[1024, 68719476736]` (default: 1 GiB). |

When enabled, worktree test runs reuse private (`0700`) cache directories under `<durable_root>/caches/<project_key>/<stage>/<ecosystem>/<lockfile_hash>` (keyed by verification stage `candidate` or `integration`, plus SHA-256 of the worktree's lockfiles or manifest fallback / `default`), passed to local worktree test processes via `UV_CACHE_DIR`, `PIP_CACHE_DIR` and `npm_config_cache` while preserving any credential stripping on the child environment. Keying by stage ensures candidate-stage runs and `INTEGRATION` never share a writable cache leaf. Cache directories are checked for symlinks, foreign ownership and loose permissions; tampered leaf directories self-heal and unrecoverable cache errors degrade to an uncached run rather than aborting verification. Active runs hold per-project lease files (with PID and TTL staleness reaping) so concurrent LRU pruning skips actively leased leaves while staying within `max_bytes`. (Sandbox bind-mount wiring for Bubblewrap test runs is not enabled on this path.)
