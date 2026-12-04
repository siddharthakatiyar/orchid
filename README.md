# Orchid

Orchid is a local-first control plane for one machine. It drives coding agents
through a fixed loop:

1. A human-authored task contract names the repository, the base revision, the
   paths the worker may change, and the tests that must pass.
2. The supervisor checks out an isolated git worktree.
3. A worker (today, Codex CLI on the qualified host, or a deterministic mock
   in the offline demo) edits only that worktree.
4. Deterministic checks run against the exact candidate commit. The worker's
   own claim that tests passed is not acceptance.
5. An independent reviewer (today, OpenCode with DeepSeek on the qualified
   host, or a second mock in the offline demo) reads that commit.
6. The supervisor fast-forwards the integration branch only after those checks
   and the review agree.

The implementation is Python. State is a SQLite database with one writer, the
supervisor. The only third-party runtime Python package is `ruamel.yaml==0.19.1`.
`src/` is about 28,000 lines. The design target is one Ubuntu host: a systemd
user manager, an unmodified upstream Bubblewrap 0.12.0 build installed under `/opt/orchid`, and AppArmor.

This repository is an early prototype. It is not a release, and it is not a
multi-tenant service.

## Status

Two layers of documents live under `docs/`. The design index is
[`docs/README.md`](docs/README.md). Phase reports (`docs/PHASE*.md`) record what
has actually been run. When they disagree, the phase report is the status of
the code and the design document is the intended system.

### Verified

These behaviors have been exercised and written up. They are not a promise that
every machine can repeat the native runs.

| What | Evidence |
| --- | --- |
| Mock worker and mock reviewer take a disposable greeting fixture from a frozen ticket to `DONE`, including an exact fast-forward. | [`docs/TRUTH_SLICE_REPORT.md`](docs/TRUTH_SLICE_REPORT.md) |
| The same slice runs from configuration profiles `mock_a` and `mock_b`. | [`docs/PHASE1D2_PROFILE_CUTOVER_REPORT.md`](docs/PHASE1D2_PROFILE_CUTOVER_REPORT.md) |
| Offline candidate lifecycle, contained checks, and a rebuilt (unmodified upstream) Bubblewrap 0.12.0 helper on the development Ubuntu host. The helper was built in Phase 2C2, then installed by the owner with a dedicated AppArmor profile and qualified (38/38) in Phase 2D2. | [`docs/PHASE2C2_PATCHED_BUBBLEWRAP_BUILD_REPORT.md`](docs/PHASE2C2_PATCHED_BUBBLEWRAP_BUILD_REPORT.md), [`docs/PHASE2C2_PATCHED_BUBBLEWRAP_INSTALL_HANDOFF.md`](docs/PHASE2C2_PATCHED_BUBBLEWRAP_INSTALL_HANDOFF.md), [`docs/PHASE2C2_SUPERVISOR_CANDIDATE_COMPLETION_REPORT.md`](docs/PHASE2C2_SUPERVISOR_CANDIDATE_COMPLETION_REPORT.md), [`docs/PHASE2D2_CURRENT_HOST_QUALIFICATION_AND_LIVE_READINESS_REPORT.md`](docs/PHASE2D2_CURRENT_HOST_QUALIFICATION_AND_LIVE_READINESS_REPORT.md) |
| A real Codex implementation was supervised. The following real OpenCode review returned output the read-only adapter rejected. That candidate stayed `BLOCKED`. | [`docs/PHASE2D3_3_CODE_MODE_HOST_AND_REAL_IMPLEMENTATION_REPORT.md`](docs/PHASE2D3_3_CODE_MODE_HOST_AND_REAL_IMPLEMENTATION_REPORT.md), [`docs/PHASE2D4_INDEPENDENT_REAL_REVIEW_AND_DONE_REPORT.md`](docs/PHASE2D4_INDEPENDENT_REAL_REVIEW_AND_DONE_REPORT.md) |
| Review-only continuation and a full offline suite (1,500 passed) on the qualified host's Python 3.14. | [`docs/PHASE2D4_2_REVIEW_ONLY_CONTINUATION_REPORT.md`](docs/PHASE2D4_2_REVIEW_ONLY_CONTINUATION_REPORT.md) |
| Durable supervisor lifecycle. Synthetic provider responses, on persistent storage, reached `DONE`. The latest status report is Phase 2D4.3. | [`docs/PHASE2D4_3_DURABLE_LIFECYCLE_READINESS_REPORT.md`](docs/PHASE2D4_3_DURABLE_LIFECYCLE_READINESS_REPORT.md) |

No real model-written change has reached `DONE`. Phase 2D4.3's `DONE` results
use synthetic provider output. A fresh live trial still needs its own task,
qualification, and one-use authorization.

### Designed

[`docs/architecture.md`](docs/architecture.md),
[`docs/security-model.md`](docs/security-model.md),
[`docs/process-model.md`](docs/process-model.md),
[`docs/task-state-machine.md`](docs/task-state-machine.md),
[`docs/repository-layout.md`](docs/repository-layout.md), and
[`docs/implementation-plan.md`](docs/implementation-plan.md) describe a larger
system: permission tiers, a secret broker, egress control, a phone dashboard,
systemd production units, and a package layout under `orchid/`. That layout is
not the tree in this checkout. [`docs/IMPLEMENTATION_CUTLINE.md`](docs/IMPLEMENTATION_CUTLINE.md)
and [`docs/CONTROL_PLANE_MVP.md`](docs/CONTROL_PLANE_MVP.md) say which parts of
that catalog are required before a real project should be trusted to the
supervisor. The P0 acceptance bar in those documents is one real model-authored
change integrated to `DONE`. That bar is still open.

How this repository is intended to sit next to a coordinator and a knowledge
layer is planned only. See [`docs/INTEGRATION.md`](docs/INTEGRATION.md).

## Requirements

- Python 3.11 or newer
- `ruamel.yaml==0.19.1` ([`requirements.txt`](requirements.txt))
- `git` on `PATH` for the demo and the tests
- pytest, if you run the suite

Native Codex, OpenCode, Bubblewrap, and AppArmor runs need the qualified Ubuntu
host. They are not part of the quick start.

## Quick start

From the repository root, with Python 3.11+ and git available:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
PYTHONPATH=src python -m supervisor.demo
```

`uv` works as well. This checkout is metadata only (`package = false` in
`pyproject.toml`); it is not installed as an importable distribution. Imports
use `PYTHONPATH=src` (`supervisor`, `state`, `config`, `providers`, and the
other top-level packages under `src/`).

```sh
uv sync --group dev --frozen
PYTHONPATH=src uv run python -m supervisor.demo
```

The demo entry point is `src/supervisor/demo.py` (`python -m supervisor.demo`).
It builds a temporary git repository, loads `config/control-plane.yaml` from
this checkout, and runs the supervisor with the deterministic mock profile
`mock_a`. `--profile mock_b` selects the other mock profile. Real provider
profiles are rejected by this entry point. `--keep <directory>` leaves the
fixture on disk.

The process prints one JSON object and exits 0 when `outcome.state` is `DONE`.
Any other terminal state exits 1. The demo needs no network, no API key, and no
Bubblewrap. It does need `ruamel.yaml` and `git`.

## Tests

```sh
PYTHONPATH=src:. python -m pytest
```

`pyproject.toml` sets the same `pythonpath` (`src` and `.`) and `testpaths`
(`tests`), so a plain `python -m pytest` from the root matches that command
once pytest is installed.

The qualified Ubuntu host has run the full suite to a green result (see
[`docs/PHASE2D4_2_REVIEW_ONLY_CONTINUATION_REPORT.md`](docs/PHASE2D4_2_REVIEW_ONLY_CONTINUATION_REPORT.md)).
Other machines, including macOS, can fail or skip tests that need that host's
systemd user manager, Bubblewrap, AppArmor, or pinned native fixtures. Those
failures are expected away from the qualified host. Do not weaken the tests to
make them pass locally. See [`CONTRIBUTING.md`](CONTRIBUTING.md).

A portable check that does not run the suite:

```sh
python -m compileall -q src tools
```

## Layout

| Path | What it is |
| --- | --- |
| `src/supervisor/` | Task loop, verification, review continuation, integration |
| `src/providers/` | Mock providers, Codex CLI adapter, OpenCode review adapter |
| `src/execution/` | Candidate layout, contained checks, managed processes |
| `src/state/` | SQLite state store |
| `src/config/` | YAML loader and resolved configuration |
| `src/git/`, `src/tmux/`, `src/contracts/` | Worktrees, session helpers, frozen task shapes |
| `config/` | Control-plane YAML and profiles |
| `migrations/` | Forward SQL migrations |
| `tests/` | Pytest suite |
| `tools/` | Host probes, Bubblewrap build/install helpers, Codex patches |
| `docs/` | Design spine and phase reports |

`docs/repository-layout.md` describes a future packaged tree. The table above
is the tree that exists.

## Links

- Design index: [`docs/README.md`](docs/README.md)
- Latest phase report: [`docs/PHASE2D4_3_DURABLE_LIFECYCLE_READINESS_REPORT.md`](docs/PHASE2D4_3_DURABLE_LIFECYCLE_READINESS_REPORT.md)
- Planned coordinator and knowledge-layer boundaries: [`docs/INTEGRATION.md`](docs/INTEGRATION.md)
- Contributing: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- Security: [`SECURITY.md`](SECURITY.md)
- Changelog: [`CHANGELOG.md`](CHANGELOG.md)
- Third-party notices: [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md)
- Source: <https://github.com/siddharthakatiyar/orchid>

## License

MIT. See [`LICENSE`](LICENSE). Files adapted from other projects keep their
upstream terms and are listed in [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md)
(notably the AppArmor profile, GPL-2.0-or-later).
