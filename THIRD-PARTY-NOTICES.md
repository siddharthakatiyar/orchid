# Third-party notices

Orchid is MIT-licensed (see `LICENSE`). The items below are not covered by that
grant. Versions and terms were checked when this file was added. Re-check them
before you redistribute a binary or upgrade a pin.

This repository does not vendor third-party source trees. A search of the tree
found no `vendor/`, `third_party/`, Bubblewrap source, or Codex source
directories, and no `LICENSE` or `COPYING` files other than Orchid's own
`LICENSE`.

## ruamel.yaml 0.19.1

- Project: <https://pypi.org/project/ruamel.yaml/0.19.1/>
- Upstream: <https://sourceforge.net/projects/ruamel-yaml/>
- Copyright: Anthon van der Neut
- License: MIT
- How it is included: declared in `requirements.txt` and `pyproject.toml`.
  The package is installed by the user. Its source is not copied into this
  repository.
- Verification: the PyPI release 0.19.1 lists license `MIT` and the classifier
  `License :: OSI Approved :: MIT License`.

The control-plane loader imports `ruamel.yaml` directly. No other runtime Python
dependency is declared (`pytest` is a development dependency only).

## Codex CLI patches

- Upstream project: <https://github.com/openai/codex>
- Version the patches target: Codex CLI 0.153.4
- Upstream license file checked: <https://github.com/openai/codex/blob/rust-v0.153.4/LICENSE>
- License: Apache License 2.0
- Copyright notice in that license appendix: Copyright 2025 OpenAI

This repository contains patches and a lockfile comparison, not a copy of
Codex:

- `tools/patches/codex-0.153.4-owned-mask-descriptors.patch`
- `tools/patches/codex-0.153.4-workspace-lock.patch`
- `tools/patches/codex-0.153.4-workspace-lock-comparison.json`

The patches are diffs against the upstream tree. They are not a redistribution
of Codex source. Apache-2.0 terms apply to the upstream work and to modified
upstream files if you build and ship them. Building Codex requires the upstream
source and its own `NOTICE` and license files, which are not stored here.

## Bubblewrap 0.12.0

- Upstream project: <https://github.com/containers/bubblewrap>
- Tag checked: `v0.12.0`
- License: LGPL-2.0-or-later
- Copyright: Copyright (C) 2016 Alexander Larsson, and later contributors, as
  stated in the upstream sources
- Verification: `bubblewrap.c` at tag `v0.12.0` carries
  `SPDX-License-Identifier: LGPL-2.0-or-later` and states that the program may
  be used under the GNU Lesser General Public License version 2 or, at your
  option, any later version. The `COPYING` file at that tag is the GNU Lesser
  General Public License version 2.1 text.

What this repository contains is build and install tooling, plus an AppArmor
profile written for the Orchid install prefix:

- `tools/prepare_bubblewrap.py` checks an external release archive and can
  stage a build. The archive is an input on the build machine. It is not
  committed. The preparation code comments that the only symlinks in that
  exact release are local license aliases (`LICENSE` and `COPYING.LIB`
  pointing at `COPYING`). Those files stay in the external archive.
- `tools/install_bubblewrap_012.py` installs a previously reviewed binary.
  The binary is not in git.
- `docs/phase2c2_orchid_bwrap_012.apparmor` is adapted from the AppArmor
  project's `bwrap-userns-restrict` profile (see the next section). It is not
  first-party text.

No Bubblewrap `.c` sources, release tarball, or built `bwrap` binary are in
this repository. If you distribute a Bubblewrap binary you built with these
tools, LGPL-2.0-or-later obligations apply to that binary, including offering
the corresponding source of the version you shipped.

## AppArmor `bwrap-userns-restrict` profile

`docs/phase2c2_orchid_bwrap_012.apparmor` is a derivative of
`profiles/apparmor/profiles/extras/bwrap-userns-restrict` from the AppArmor
project (https://gitlab.com/apparmor/apparmor). The changes are the ABI
version, the profile and include names, the install path, and reworded
header comments. AppArmor is distributed under the GNU General Public License,
version 2 or later. The upstream copyright holders' notices apply to this file.
**The MIT grant in `LICENSE` does not cover this file**; it is provided under
the upstream terms (GPL-2.0-or-later). The file's first-line header predates
its installation; Phase 2D2 records it installed and enforced on the
development host.

## Included community text

`CODE_OF_CONDUCT.md` is the Contributor Covenant, version 2.1, with the
enforcement contact filled in. The file's attribution section identifies the
source. The covenant is published at
<https://www.contributor-covenant.org/version/2/1/code_of_conduct.html>.

## External programs that are not in this repository

The qualified Ubuntu host also uses Codex CLI, OpenCode, systemd, AppArmor,
and git. Those programs are installed on the host. They are not submodules,
patches (except the Codex diffs listed above), or vendored trees here. Their
licenses are whatever the copy on that host carries.
