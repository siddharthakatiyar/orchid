# `orchid bench`: the PR replay benchmark

`orchid bench` replays merged human PRs through Orchid and scores the result. It measures Orchid on changes to
*existing* code, where the task contract is hardest to fill and the tests are not Orchid's own. It is the tier-2
benchmark of brownfield evaluation (a repeatable replay on 30 to 50 merged PRs, stratified by type, language and size).

Status: the harness, scoring and reports are built and tested offline with the mock engine. **No real-provider run has
been made and none is wired in by default**; see [Real runs](#real-runs).

## What a replay does

For each PR in a task list:

1. **Reconstruct.** `base` is the PR's parent (`<merge_sha>^1`, or an explicit `base_sha`). The task text is the PR
   title and body. The diff is withheld: no diff content enters the ticket; only the list of files the human touched is
   kept, for scoring and for the oracle contract. The PR's own test files are the hidden check, identified by an
   explicit `test_files` list or by naming conventions (`tests/`, `test_*.py`, `*_test.go`, `*.test.*`, `*.spec.*`, ...).
2. **Prepare.** A private repo holding history up to `base` only (a fresh `git init` plus a fetch of exactly `base`: no remote, tags, other refs, or the human change as objects), with `main` at `base`, which is what `local_ff` fast-forwards. Scoring uses separate scratch repos the worker never sees.
   The source repo is never modified.
3. **Run.** The frozen task contract (`owned_files`, `prohibited_files`, `required_tests`, commit and report rules) goes
   through the supervisor's normal stages with the chosen engine.
4. **Score** (below), always against a clean checkout of the result.

A task whose engine raises is recorded as `ERROR` with the traceback; it never aborts the run.

## Task list

JSON, schema `orchid.bench.tasks/v1`. Per-PR keys override `defaults`.

```json
{
  "schema_version": "orchid.bench.tasks/v1",
  "defaults": {
    "repo": "/path/to/local/clone",
    "test_command": ["python", "-m", "pytest", "-q", "-rA"],
    "full_test_command": [],
    "contract_mode": "oracle"
  },
  "prs": [
    {"pr": "123", "title": "Fix pagination off-by-one", "body": "Text of the PR or linked ticket.",
     "merge_sha": "<sha of the merge or squash commit>", "type": "bugfix"}
  ]
}
```

| Key | Meaning |
|---|---|
| `repo` | local path (or URL) to clone from; relative paths resolve against the task list |
| `pr`, `title`, `body` | label and the task text. Title is required |
| `merge_sha` (or `head_sha`) | the PR's tip; `base_sha` defaults to its first parent |
| `type` | `feature`, `bugfix`, `refactor`, `config`, `migration`, `cross-repo`, `unknown` (report grouping) |
| `language` | default: the dominant file extension of the PR |
| `test_files` | explicit hidden test files (default: naming conventions). Everything else is "source" |
| `test_command` | the contract's `required_tests` command, run by the worker and by Orchid's gates |
| `full_test_command` | the scoring suite for hidden-test and regression runs (default `test_command`) |
| `contract_mode` | `oracle` or `synthesize` (below) |
| `prohibited_files` | globs the task must not touch (default `LICENSE`, `.github/**`) |
| `mock_behavior` | mock engine only: `{"mode": "oracle"\|"sprawl"\|"writes"\|"noop", "writes": {path: text}}` |

`orchid bench fetch-prs owner/name --local-repo PATH` drafts a list from GitHub (needs a token in `$GITHUB_TOKEN`;
fetches title, body and merge commit only). Its `type` is a guess from title and labels; review the draft first.

**Contracts.** `oracle` sets `owned_files` to exactly the files the human changed (a best case: a contract written by
someone who knows the answer, which isolates the engine). `synthesize` widens each file to its directory (`dir/**`), a
stand-in until the ticket compiler writes contracts; the report then shows what a coarser contract lets through. Run
both and compare. The hidden test files' *paths* appear in the oracle `owned_files` (the worker may add its own tests);
their content never does, and they are overwritten by the PR's versions before scoring.

## Metrics

Per task (`results[]` in `results.json`), aggregated per type, language, size and run:

| Field | Meaning |
|---|---|
| `gates_passed` | state `DONE` and integrated (Orchid's own gates: scope, required tests, review) |
| `hidden_tests` / `hidden_pass` | the PR's test files overlaid on the result, then `full_test_command` run: `pass`, `fail`, `none` (PR has no identifiable tests), `not_integrated` (counts as a miss). The run covers the whole suite, so a regression also fails it |
| `unscoped_files` / `unscoped_integrated` | files in the result outside `owned_files` or inside `prohibited_files`. **Zero tolerance**: the report flags FAIL if any was integrated, and `orchid bench run` exits 3 |
| `amended_files`, `amendments_requested` / `_approved` / `_denied` | [Scope amendments](SCOPE_AMENDMENTS.md): integrated files outside the original `owned_files` that a recorded, approved amendment covers (not counted as unscoped), and the amendment outcomes. Zero unless the engine ran with a scope-amendment policy; the shipped `mock` engine does not |
| `diff_ratio`, `file_overlap` | changed lines of the result over the human's (non-test files), and the share of the human's files the result touched |
| `regressions`, `regression_rate` | tests passing at `base` that fail at the result, over tests passing at `base`. Parsed from unittest `-v`, `pytest -v` (`path::test PASSED`) or `pytest -rA` (`PASSED path::test`) output; otherwise suite-level (0 or 1, `suite_level: true`). A base-passing test that never reported because the run errored, timed out or failed to collect counts as a regression, and an incomplete run is never reported as 0 |
| `seconds`, `cost_usd`, `tokens_in/out`, `cache_hit_ratio` | engine wall clock and what the engine reports (the mock reports 0) |

Not yet measured: reviewer verdicts and fit score, refusal accuracy, owner effort. These need
real runs and later Orchid features.

## Commands

```sh
uv run --frozen orchid bench run tasks.json --out runs/mock-a            # mock engine, offline
uv run --frozen orchid bench run tasks.json --out runs/b --only 123      # one PR
uv run --frozen orchid bench report runs/a/results.json runs/b/results.json --out runs/compare
```

`run` writes `results.json` (`orchid.bench.results/v1`, includes the task specs, so a run is reproducible: commit,
contract, engine, provider, profile), `report.json` (`orchid.bench.report/v1`) and `report.md`. `report` takes one or
more results files; with several it adds a comparison of the first (baseline) against the rest. Labels must differ.
Reports are meant to be committed next to the results they summarise, as ContextOS commits its `validation/` reports.

Flags: `--engine` (`mock` or `package.module:callable`), `--provider` and `--profile` (recorded, and handed to the
engine), `--contextos on|off`, `--label`, `--workdir` (keep per-task clones and state; default a temp dir).

## Ablation and provider comparison

Run the same task list twice with different `--label`s and compare:

```sh
orchid bench run tasks.json --engine pkg.mod:real --provider P --contextos off --label P-ctx-off --out runs/off
orchid bench run tasks.json --engine pkg.mod:real --provider P --contextos on  --label P-ctx-on  --out runs/on
orchid bench report runs/off/results.json runs/on/results.json --out runs/ablation
```

The same applies to providers (`--provider A` vs `--provider B`) and to prompt or compaction changes. The flag only
records the arm and tells the engine; the engine must actually enable or disable the ContextOS provider
([CONTEXTOS_PROVIDER.md](CONTEXTOS_PROVIDER.md)) accordingly. The mock ignores it.

## Real runs

Needs the owner's decisions: which repos and which providers. Nothing here spends money until an engine is plugged in.

1. Pick repos whose test suites run in the worker environment (the Mac natively), ideally private ones or PRs merged
   after the models' training cutoffs, and note which. Public history may be in training data.
2. Clone each locally, write the task list (or `fetch-prs`, then review), give each PR a correct `type`, `test_command`
   and, if the suite is slow or flaky, `full_test_command` and `test_files`.
3. Write an engine: a callable `fn(EngineJob) -> EngineResult` (`bench.model`). `EngineJob` carries the ticket, the
   clone, the database and artifact paths, and the `contextos`, `provider` and `profile` options. It should build the
   supervisor for a control-plane profile that has the real provider and registers the project id in `ticket["project_id"]`
   (the shipped config allowlists only the mock project), run `TruthSliceSupervisor.run(ticket)` and return the state,
   the candidate and integrated shas, and cost and token usage. Real engines are refused on hosts without a sandbox.
4. `orchid bench run tasks.json --engine pkg.mod:fn --provider ... --out runs/...`, with `--only` first on one cheap PR.

Deferred: a built-in real-provider engine (`--profile` selecting a configured profile), per-test hidden-test
selection, reviewer verdicts in the report, and running the replay against `orchidctl serve` instead of in-process.

## Mock engine

`--engine mock` runs the deterministic mock provider, which writes what the task says it writes. Modes: `oracle` (the
human's source change, default), `sprawl` (adds an out-of-scope edit; Orchid must reject it), `writes` (an explicit,
possibly wrong change) and `noop`. It validates the pipeline, not Orchid's quality. Tests:
`tests/bench/` build a three-PR fixture repo and cover reconstruction, scoring, scope rejection, a wrong fix caught only
by the hidden test, a regression the worker's gate missed, reports, comparison and the optional GitHub listing.
