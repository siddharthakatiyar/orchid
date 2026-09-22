# Phase 2C2 — patched helper built, prepared_not_qualified

**Build succeeded as UID 1000 with the unchanged reviewed preparation utility.**
One local compilation produced a staged Bubblewrap v0.12.0 executable. Its status
is `prepared_not_qualified`; it was not installed, executed, qualified or activated.
No runtime implementation or utility correction was needed.

Starting branch: `integration/mvp-foundation`.
Starting HEAD: `4a514412b2d858bf1a39103d78669a872db8221a`.
The exact branch/HEAD, clean tree, five-entry log, diff check and ordinary-user UID
were verified before building. The blocked preparation report, deployment plan,
profile source and original evidence remain unchanged.

## Actual prerequisites and current advisory check

The required tools and development interfaces are now installed:

| Package/interface | Observed version |
| --- | --- |
| meson | package `1.10.1-1ubuntu2`; tool `1.10.1` |
| ninja-build | package `1.13.2-1`; tool `1.13.2` |
| libcap-dev | package `1:2.75-10ubuntu2`; pkg-config `2.75` |
| libselinux-dev | package `3.9-4build1`; pkg-config `3.9` |
| gcc | metapackage `4:15.2.0-5ubuntu1`; compiler `15.2.0-16ubuntu1` |
| binutils | package `2.46-3ubuntu2`; ld.bfd/readelf `2.46` |
| pkgconf | package `2.5.1-4`; pkg-config `2.5.1` |
| libc6-dev / libc6 | `2.43-2ubuntu2.4` |
| linux-libc-dev | `7.0.0-31.31` |

`libselinux1-dev` itself reports not installed, but the installed
`libselinux-dev 3.9-4build1` explicitly **Provides: libselinux1-dev (= 3.9-4build1)**.
The real package owns both `selinux/selinux.h` and `libselinux.pc`; Meson found the
required dependency. This satisfies the reviewed build requirement without
changing its SELinux feature selection. This coding session performed no package
operation or provisioning.

A separate current advisory check was made on **2026-09-22 UTC**, with retrieval
timestamps and snapshots retained in `build-review-20260922`. The
[upstream advisory list](https://github.com/containers/bubblewrap/security/advisories)
still lists the setup-resolution issue as affecting versions below 0.12.0 and
fixed by 0.12.0. The other published advisories cover earlier setuid versions.
No new relevant blocker was found for the exact selected source. The
[Ubuntu CVE record](https://ubuntu.com/security/CVE-2026-87766) still identifies
upstream 0.12.0 as fixed and Resolute's package as vulnerable; the current
[Ubuntu regression notice](https://ubuntu.com/security/notices/USN-8779-2) explains
the reverted distribution fix. No source version or patch was substituted.
This current check is separate from the retained provenance review.

## Source and exact build

The existing utility revalidated its pinned local inputs, the signed annotated
tag with the pinned maintainer key, and all **56 source archive members**:

- Tag `v0.12.0`, object `014a04330642e5c870418beb621532cb896e0002`.
- Full commit `2a76602a8c71f36c1527cf9fc3417d9149822e0c`.
- Archive `bubblewrap-0.12.0.tar.xz`, SHA-256
  `9760d007363e3abba7c747489910f9f82d9fca53ba3bd3282e396fa3c97a3314`.
- Signer fingerprint `252C6FEA78A69D3BC0AD458A616C5BDC0C29AB04`.

The prior report's documented GitHub identity-binding/Web-of-Trust limits still
apply; this was input-integrity revalidation, not a new provenance investigation.
The failed `prepared-1` and `prepared-final` manifests/logs still match their
original recorded hashes.

Exact invocation, exit code 0:

```text
/usr/bin/python3 tools/prepare_bubblewrap.py \
  /home/<USER>/.orchid-bwrap-preparation-20260921 \
  /home/<USER>/.orchid-bwrap-preparation-20260921/prepared-2
```

`prepared-2` was absent and exclusively created by the utility. Build/source,
HOME, TMPDIR, isolated GNUPGHOME and stage directories reside under that private
0700 output root, outside Orchid and worker source roots. Child environment was
exactly PATH `/usr/bin:/bin`, private HOME/TMPDIR/GNUPGHOME, `LC_ALL=C`, `TZ=UTC`,
`CC=/usr/bin/cc`, `SOURCE_DATE_EPOCH=1787738971`, `PYTHONNOUSERSITE=1`, with subprocess
umask 0077. Provider/cloud credentials, SSH-agent sockets and ambient compiler or
loader variables were not inherited. This filtering is not an OS isolation
boundary; the authorized verified build scripts and compiler probes ran as the
ordinary user. The rejected system helper was not used to isolate the build.

The actual Meson setup options were:

```text
--backend=ninja --buildtype=release --wrap-mode=nodownload
--prefix=/opt/orchid/bubblewrap/0.12.0
-Dtests=false -Dman=disabled
-Dbash_completion=disabled -Dzsh_completion=disabled
-Dselinux=enabled -Dassume_kernel=5.6.0
-Dbuild_rpath= -Dinstall_rpath= -Dpython=/usr/bin/python3
```

Compilation was `/usr/bin/ninja -C <prepared-2>/build -j2 bwrap` and completed all
seven compile/link steps. Meson generated one target and found libcap 2.75 and
libselinux 3.9. Generated `config.h` confirms `HAVE_ASSUMED_KERNEL=1`, kernel
5.6.0, SELinux support and `PACKAGE_STRING "bubblewrap 0.12.0"`. The reviewed
setup-resolution correction remains compiled in; the old-kernel fallback is
compiled out and fails with ENOSYS if reached. No compatibility flag or source
patch was introduced.

Complete effective options, compiler/dependency introspection, `config.h`,
`compile_commands.json`, `build.ninja` and Meson logs are retained and hash-bound
by the [build evidence index](phase2c2_patched_bubblewrap_build_evidence.json).
Defaults include optimization 3, debug false, assertions retained (`b_ndebug=false`),
LTO false, empty extra C/link arguments. Meson's `b_pie` option is false, but the
Ubuntu compiler's defaults produced the PIE observed below; no contrary build
option is claimed. The configured prefix is metadata only: no install target ran.

## Actual staged executable

Path:

```text
/home/<USER>/.orchid-bwrap-preparation-20260921/prepared-2/stage/bwrap
```

Executable SHA-256:

```text
4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0
```

| Static observation | Actual result |
| --- | --- |
| Size | 97,568 bytes |
| File | Regular file, not a symlink; unstripped ELF64 little-endian x86-64 |
| ELF type | DYN, position-independent executable |
| Owner/group | <USER>/<USER>, UID/GID 1000/1000 |
| Staged mode | 0700; no setuid/setgid |
| File capability xattr | Absent; `getcap` output empty |
| Interpreter | `/lib64/ld-linux-x86-64.so.2` |
| Declared NEEDED | `libselinux.so.1`, `libcap.so.2`, `libc.so.6` |
| RPATH/RUNPATH | Absent |
| ELF flags | BIND_NOW, NOW PIE; GNU_RELRO; non-executable GNU_STACK |
| Build ID | `6256c050903ca204a44403a5cc5ea6b978a04add` |
| Version requirements | Highest GLIBC requirement `GLIBC_2.38`; `LIBSELINUX_1.0` |

The matching runtime packages currently present are libc6 2.43-2ubuntu2.4,
libcap2 1:2.75-10ubuntu2 and libselinux1 3.9-4build1. These are static/direct-library
observations, not a sandbox runtime compatibility test or a complete transitive
loader audit. The binary assumes Linux >=5.6 and usable `openat2` under the intended
host policy; native compatibility remains unqualified.

Only trusted metadata/static tools inspected the new executable (`file`,
`readelf`, `getcap`, xattr/stat/hash reads). Neither `ldd` nor the staged helper's
`--version`/`--help` was run. Its identity follows from the verified source,
recorded build and exact executable bytes. No sandbox, child workload or upstream
namespace test ran. There was one local build; equality between build and stage
copies is not a claim of independently demonstrated reproducible-build equality.

## Exact later review inputs, not installation authority

| Review input | Value |
| --- | --- |
| Staged executable | Absolute path above |
| Executable SHA-256 | `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0` |
| Profile source | `/home/<USER>/orchid/docs/phase2c2_orchid_bwrap_012.apparmor` |
| Profile SHA-256 | `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4` |
| Commit introducing profile | `4a514412b2d858bf1a39103d78669a872db8221a` |
| Future executable destination | `/opt/orchid/bubblewrap/0.12.0/bin/bwrap` |
| Future profile destination | `/etc/apparmor.d/orchid-bwrap-012` |

The profile exists and its bytes are unchanged. No concrete build compatibility
issue required revising it or the proposed final path. `/opt/orchid` and the
proposed `/etc/apparmor.d` destination remain absent. No profile was loaded,
reloaded, recompiled or otherwise changed in this operation.

**Remaining deployment prerequisite:** independent owner review and explicit
approval of these exact executable/profile bytes and the existing bounded root
installation/profile-loading plan. No installer received an automatically extracted
hash as owner approval. Required build libraries are now available on this host;
loaded AppArmor state and actual namespace/path compatibility are still unverified.
Installation and subsequent qualification/active selection remain separate
operations. The existing plan's blocked-build statements remain historical; this
report supplies the new build facts without rewriting that checkpoint.

## Validation and stop state

- Existing preparation tests: **28 passed in 0.26 seconds**; generated inputs and
  fake command runners, not native qualification. No utility correction or new
  test was necessary.
- Original truth-slice module: **one run, 11 passed in 6.08 seconds**, using a
  fresh private `/dev/shm` TMPDIR from the outset. Its temporary fixtures were
  removed after completion; log, invocation and exit code 0 are retained.
- The previous checkpoint's initial 4-passed/1-failed interrupted timing run and
  later 11-passed retry remain distinct historical results. This single current
  pass does not establish that the previous filesystem/timing issue is resolved.
- `git diff --check`: passed. Full suite and containment-dependent tests: not run.
  The latest complete full-suite result remains **930 passed / 157 failed /
  51 setup errors**.

The successful manifest at `prepared-2/manifest.json` says
**`prepared_not_qualified`**, with `qualified=false`, `installed=false` and zero
namespace/model calls. It creates no normal-operation permission. No active
pin/PATH/qualification or runtime code changed. System `/usr/bin/bwrap` still has
SHA-256 `523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6`;
Orchid still selects historical SHA-256
`0abea81db798ebf6b4742ac0664802d97521547a353c2a0dbdc21d76cbbfd2c0` at the system
path with PATH `/usr/bin:/bin`, so containment remains unavailable.

No package, global host/security/authentication, historical-fixture, grant or
allowance change was made. Zero model/API generation occurred. No supervisor-to-DONE
work ran. The checkpoint commits only this report and evidence references, with
all executable/source/build artifacts retained privately outside Git. No push.
