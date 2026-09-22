# Exact-artifact administrator installation handoff

Reviewed 2026-09-22. Starting branch `integration/mvp-foundation`, HEAD
`a107ced2668fbb0071aced6659bb790fbfe159b4`; branch, HEAD, clean tree, last five
commits and diff check matched before work. This handoff implements the earlier
[deployment plan](PHASE2C2_PATCHED_BUBBLEWRAP_DEPLOYMENT_PLAN.md), superseding its
placeholder root commands and unconditional `--replace` with the fixed installer
below. The [build report](PHASE2C2_PATCHED_BUBBLEWRAP_BUILD_REPORT.md) remains the
build record. No installation, policy loading, helper execution or activation was
performed by the coding agent.

## Exact inputs and review result

Both sources were re-read as bounded regular non-symlink files and matched the
fixed review hashes supplied by the owner. The existing bounded JSON build
manifest independently agrees with the executable path, size and digest and says
`prepared_not_qualified`. It supplies no replacement approval hash.

| Artifact | Source | SHA-256 |
| --- | --- | --- |
| Executable, 97,568 bytes | `/home/<USER>/.orchid-bwrap-preparation-20260921/prepared-2/stage/bwrap` | `4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0` |
| Policy, 3,223 bytes | `/home/<USER>/orchid/docs/phase2c2_orchid_bwrap_012.apparmor` | `c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4` |

The policy was introduced in commit
`4a514412b2d858bf1a39103d78669a872db8221a` and is unchanged. Its complete rules and
actual diff against `/etc/apparmor.d/bwrap-userns-restrict` were reviewed:

- Attachment changes from `/usr/bin/bwrap` to exactly
  `/opt/orchid/bubblewrap/0.12.0/bin/bwrap`. There is no broad `/opt/**` attachment.
  The installer enforces root ownership and protected parent directories.
- The setup definition changes from `bwrap` to `orchid_bwrap_012`; the separate
  child definition changes from `unpriv_bwrap` to `orchid_unpriv_bwrap_012`.
  Both retain `flags=(attach_disconnected,mediate_deleted)`. Neither specifies
  `unconfined` or `complain`; both are expected in **enforce** mode.
- Setup permits capability operations, user namespaces, mount/unmount/pivot_root,
  broad file `rwlkm`, network, Unix sockets, ptrace, signals, message queues,
  io_uring and D-Bus. It is intentionally broadly permissive; enforce mode does
  not make these broad permissions into a restrictive filesystem sandbox.
- Setup's execution rule is
  `allow pix /** -> &orchid_bwrap_012//&orchid_unpriv_bwrap_012,`.
  The profile-transition/inherit fallback retains the explicit stacking target
  for the no-new-privileges design. The child's recursive rule is
  `allow pix /** -> &orchid_unpriv_bwrap_012,`.
- The child retains the same broad non-capability permissions, including userns
  and mounts, but has no `allow capability` and retains **`audit deny capability,`**.
  This denies capability-mediated operations under the child policy; it is not
  a general denial of file/network activity. The setup/child distinction and
  recursive restriction were preserved by the renaming.
- Optional includes change from `local/bwrap-userns-restrict` and
  `local/unpriv_bwrap` to `local/orchid-bwrap-012` and
  `local/orchid_unpriv_bwrap_012`. Both new optional paths are absent; the installer
  refuses either if present, including dangling symlinks.
- Other changes are the proposed-only header and corresponding names in comments.
  There are no permission-rule or flag changes. The package-managed system profile
  and executable remain untouched. Ordinary execution at `/usr/bin/bwrap` does
  not acquire this attachment. Executables launched through the new setup profile
  are subject to its reviewed child stacking behavior.

**Review result:** no substantive defect found in the dedicated transformation;
child capability denial is preserved. This is static policy review, not proof of
native runtime containment or kernel compatibility. The current user's read of
`/sys/kernel/security/apparmor/profiles` returned permission denied: loaded state
is **unknown**, not absent. The owner-run installer must inspect it before mutation
and verify both exact names/modes after addition. `/opt/orchid` and the new policy
destination were observed absent.

## Parser and include assumptions

Installed parser: `/usr/sbin/apparmor_parser`, version `5.0.0~beta1`. Supported
`--preprocess`, `--names`, full compilation with `--skip-kernel-load`, and
`--skip-cache` were used without policy loading or cache changes. Compilation
succeeded; name inspection returned exactly the two dedicated names.

All parser invocations in the installer use `/dev/null` as configuration,
`--base /etc/apparmor.d`, `--skip-cache`, one job/max-job, working directory `/`,
and an explicit credential-free command environment. They parse the verified
root-owned copy at `/etc/apparmor.d/orchid-bwrap-012`, initially 0600. The first
three invocations also use `--skip-kernel-load`; the fourth uses **`--add`**.
There is no `--replace`, service reload or helper execution.

The policy declares `abi <abi/5.0>` and includes `tunables/global`. Preprocessing
resolved global, home, home.d, multiarch, multiarch.d, proc, alias, kernelvars,
system, xdg-user-dirs, xdg-user-dirs.d, share, etc, run and coreutils beneath
`/etc/apparmor.d/tunables`. Optional proc.d, alias.d, kernelvars.d, system.d,
share.d, etc.d, run.d and global.d were absent. There were no active alias rules
in the resolved output and no additional policy definitions. The two optional
Orchid local includes were absent. Directory includes contribute their installed
files. These are the installed distribution tunables, not copied system local
Bubblewrap overrides.

The installer enforces root ownership, non-symlink types and no group/other write
permission throughout the tunables tree and relevant ancestors. It also pins:

- SHA-256 of the complete parser preprocessed bytes:
  `4bd8d990ec73b934b6240c943ae013b946533f05a1ed684ff7fc0807030710f0`.
- SHA-256 of `/etc/apparmor.d/abi/5.0`:
  `6939ba05dd5b8e4934fc8d912d22ad13f4f77710b097287a2d2d37be6cabe775`.

Changes to this expansion or ABI stop installation for review, including harmless
formatting/package changes. Do not update these pins merely to bypass a failure.
The installer trusts the installed system Python, parser, standard libraries and
kernel interfaces. Run during an exclusive administrator maintenance interval;
concurrent root policy/package/filesystem changes are outside its protection.
Kernel feature validation/load failure remains possible and leaves installation
incomplete. No global policy or sysctl relaxation is part of recovery.

## Owner command

Review [the standalone installer](../tools/install_bubblewrap_012.py) and this
handoff first. Installer SHA-256 (11,107 bytes):

```text
e7c96d1d21af279025e744d3607ce0375322ce2525d1dbd770c81c6776f008f1
```

Execute this **one command yourself in an ordinary SSH/login terminal**. The
coding agent must not execute it. `sudo` is the owner's normal administrator
authentication. The isolated system Python reads the installer as bounded data,
checks its fixed digest, and executes those same bytes in memory; it never imports
repository modules, follows a script-file symlink, or reopens the script to run it.
It stops before installer execution if verification fails. The digest printed
here and in the command is the review anchor, not one extracted from a manifest.

```sh
sudo /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C TZ=UTC /usr/bin/python3 -I -S - <<'PY'
import hashlib, os, stat, sys
p = '/home/<USER>/orchid/tools/install_bubblewrap_012.py'
fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
with os.fdopen(fd, 'rb') as f:
    s = os.fstat(f.fileno())
    if not stat.S_ISREG(s.st_mode) or s.st_size > 32768:
        raise SystemExit('STOP: installer is not a bounded regular file')
    code = f.read(32769)
if hashlib.sha256(code).hexdigest() != 'e7c96d1d21af279025e744d3607ce0375322ce2525d1dbd770c81c6776f008f1':
    raise SystemExit('STOP: installer SHA-256 mismatch')
print('Verified installer SHA-256: e7c96d1d21af279025e744d3607ce0375322ce2525d1dbd770c81c6776f008f1', flush=True)
sys.argv = [p]
exec(compile(code, p, 'exec'), {'__name__': '__main__'})
PY
```

The installer accepts no path/hash/config arguments and never reads the build
manifest as code. It asserts UID/EUID/GID/EGID 0 and creates only the new application
tree and the dedicated policy file. Source reads reject symlink components,
non-regular/multiple-link files, oversized/changed files, setid bits and file
capabilities. Copies are exclusive, root-owned and 0600, and are checked against
the fixed hashes before any parsing. Copied identities are retained through open
file descriptors. It does not strip, patch or relink the executable.

`/opt/orchid` remains 0700 while directories, executable and policy are staged,
parsed, loaded and checked. Both names must be absent immediately before addition.
After addition, both exact definitions must be present once in enforce mode;
missing, unexpected stacked/namespaced or incorrect-mode definitions fail. Final
hash/type/ownership/capability/permission checks and receipt writing precede the
last operation that opens traversal of `/opt/orchid` to 0755.

## Expected success

Exit status is 0. Output begins with the verification line above, then:

```text
INSTALLED: exact artifacts; both dedicated profiles enforce; Orchid remains blocked.
```

A JSON receipt follows with `status: installation_checks_passed`, both fixed
artifact hashes, the preprocessed hash, and these exact loaded observations:

```text
orchid_bwrap_012 (enforce)
orchid_unpriv_bwrap_012 (enforce)
```

The receipt records path, UID/GID, mode and device/inode observations; inode/device
numbers depend on the installation. Expected final identities:

| Path | Owner | Mode | Identity |
| --- | --- | --- | --- |
| `/opt/orchid`, `/opt/orchid/bubblewrap`, `/opt/orchid/bubblewrap/0.12.0`, `/opt/orchid/bubblewrap/0.12.0/bin` | 0:0 | 0755 | Newly created directories |
| `/opt/orchid/bubblewrap/0.12.0/bin/bwrap` | 0:0 | 0755 | 97,568 bytes; executable SHA-256 above; no setid/capabilities |
| `/etc/apparmor.d/orchid-bwrap-012` | 0:0 | 0644 | 3,223 bytes; policy SHA-256 above; no setid/capabilities |
| `/opt/orchid/bubblewrap/0.12.0/installation-receipt.json` | 0:0 | 0600 | Installation facts only |

The receipt is written before the last traversal change and explicitly records
that ordering. Its existence is not proof that publication completed or that
Orchid is qualified. The successful exit/output and actual final state matter.
No readiness record, active helper pin, active PATH, package, grant, allowance or
production route changes. Fresh qualification as the ordinary Orchid user is a
separate later operation; Orchid stays blocked after this installation.

## Partial failure and recovery

This is not an atomic transaction across files and kernel policy. On a caught
failure the installer stops, reseals its own open top-directory descriptor to
0700 and executable descriptor to 0600, and prints JSON containing every recorded
created path/device/inode and the two definitions that **may** have loaded if
addition was attempted. A parser error can follow partial kernel loading. It
never removes policy or broadly rolls back files. A repeated run refuses existing
paths or loaded names, regardless of receipt presence.

Preserve the terminal error report. Do not rerun, change pins, or activate Orchid.
An administrator must inspect these exact paths, their recorded identities, both
loaded names and the receipt if any. Keep `/opt/orchid` private and the binary
non-executable while investigating. Fatal power loss/SIGKILL cannot produce a
failure report or execute cleanup; before the final gate the top directory stays
private, but inspect actual state after any abrupt interruption.

If the owner explicitly chooses cleanup, first establish exclusive ownership of
this failed attempt from the reported created identities and the pre-add absence
check. Remove only the dedicated definitions proven added by this attempt; never
remove an uncertain or pre-existing definition. Removal using this policy targets
both names, so do not blindly run it if only one loaded or either name's ownership
is uncertain. Leave unknown state in place for administrator investigation.
After any proven-owned dedicated policy is unloaded, unlink only the reported
new files (`bwrap`, the dedicated policy and the receipt if created), verifying
their device/inode first; remove the four new directories with nonrecursive
`rmdir` from the bin directory upwards. Unexpected contents/identities stop
cleanup. No recursive deletion/chown, system-profile removal, service reload or
system-helper fallback is authorized. A fresh attempt requires confirmed absence
of the exact new paths and both names.

## Validation performed without installation

- New installer tests: **29 passed**; existing preparation tests: **28 passed**.
  Combined final run: **57 passed in 0.91s**, with temporary paths, simulated root
  ownership and fake parser/securityfs only. Covered wrong hashes, symlinks/FIFO,
  existing paths, unsafe ownership/modes, copied corruption/identity changes,
  existing/late profile collisions, parser validation/partial-load failures,
  incomplete/wrong-mode state, override drift, no early executable exposure,
  repeat-run refusal and unchanged environment/unrelated sentinel files.
- The initial development run was 39 passed / 13 failed because fixture directories
  inherited the user's group-writable umask. The fixtures now explicitly create
  private directories; production permission checks were retained. File stability
  checks also exclude access time, which a legitimate read can update.
- Python AST syntax check passed. Installed parser name inspection, preprocessing
  and full no-kernel/no-cache compilation passed for the exact policy.
- Original non-native truth slice: **one run, 11 passed in 6.19s**, using a fresh
  private `/dev/shm` TMPDIR. Log retained outside Git at
  `/home/<USER>/.orchid-bwrap-preparation-20260921/install-handoff-truth-20260922.log`.
  No retry. Earlier historical timing failure/retry remains distinct; this pass
  does not establish its resolution.
- `git diff --check` passed. Containment-dependent full suite was not rerun;
  historical **930 passed / 157 failed / 51 setup errors** remains unchanged.

The actual installer was never invoked against the host, even without sudo.
Only read-only parser inspection/compilation ran on the host. No privileged
installation, kernel policy loading, namespace workload, qualification, active
selection change, model/API generation or supervisor integration work occurred.
