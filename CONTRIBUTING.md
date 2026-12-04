# Contributing

Orchid is an early prototype and the maintainer is actively changing it.
Additions are welcome. Please leave existing behavior in place unless the
change you are making requires an edit, and do not rewrite unrelated modules
in the same pull request.

## Requirements

- Python 3.11 or newer
- git
- `ruamel.yaml==0.19.1`, pinned in `requirements.txt` and `pyproject.toml`

Create a virtual environment with the standard library or with `uv`:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip install pytest
```

```sh
uv sync --group dev
```

`uv sync` installs this checkout editable (hatchling, `package = true`) so the
`orchidctl` console script exists; the top-level packages under `src/` keep their
import names. `PYTHONPATH=src` still works without installing. Do not change the
build configuration so that `src` is installed under a different import layout.

## Tests

From the repository root:

```sh
PYTHONPATH=src:. python -m pytest
```

`pyproject.toml` already sets `pythonpath` to `src` and `.`, and `testpaths` to
`tests`. A compile check that does not need third-party packages:

```sh
python -m compileall -q src tools
```

Some tests are host-qualified. They expect the Ubuntu development host: a
systemd user manager, the reviewed Bubblewrap helper and AppArmor profile
documented in the Phase 2C2 reports, and pinned native fixtures. Those tests
carry `@pytest.mark.linux_only` (or a module-level `pytestmark`); `tests/conftest.py`
skips them, with a reason, on non-Linux platforms, and the Linux host still runs
every one. Mark a new test `linux_only` only when it genuinely needs that host.
Do not change assertions or fixtures to hide a Linux failure, and do not delete
host-qualified tests.

The last recorded full green run is on that Linux host. See
`docs/PHASE2D4_2_REVIEW_ONLY_CONTINUATION_REPORT.md`.

## Commits

Recent history uses [Conventional Commits](https://www.conventionalcommits.org/):

```text
type(scope): imperative summary
```

Types already used in this repository include `feat`, `fix`, `docs`, `test`,
`chore`, and `refactor`. The scope is short (`orchid`, `supervisor`,
`execution`, `codex`, `config`). Older commits use a bare imperative sentence
with no type prefix (`Implement deterministic control-plane truth slice`). New
work should use the conventional form.

Write the summary in the imperative. Keep host paths, account identifiers,
tokens, and session identifiers out of commit messages and out of new files.
Phase reports already in `docs/` are the place those evidence details were
recorded; do not copy them into new documents.

## Pull requests

The default branch is `main`. Open pull requests against
that branch. `main` exists and is not the line under active development.

Use the pull request template. Say what you verified. `CODEOWNERS` requests
review from `@siddharthakatiyar`.

There are no tagged releases. Do not bump a version or cut a changelog release
section unless a maintainer asks for one. Describe user-visible changes under
`[Unreleased]` in `CHANGELOG.md` when you add a feature or a fix that belongs
in the public history.

## Conduct and security

Behavior in issues, pull requests, and reviews is covered by
`CODE_OF_CONDUCT.md`. Vulnerability reports go through `SECURITY.md`, not
through a public issue.
