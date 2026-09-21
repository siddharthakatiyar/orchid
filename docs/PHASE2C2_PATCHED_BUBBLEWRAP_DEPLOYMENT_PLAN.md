# Proposed Orchid-only Bubblewrap deployment — not executed

Status: **blocked before executable build**. This is one proposed route, not an
installation script or approval to run it. The current preparation contains no
replacement executable/hash. Build provisioning, root installation/profile loading,
and Orchid activation/qualification each require the later owner's authorization.

## 1. Resolve the concrete build prerequisite

An administrator using the existing Ubuntu sources would provision the direct
requirements for the reviewed configuration:

```text
apt-get install meson ninja-build libcap-dev libselinux1-dev
```

This command was not run. Review apt's proposed dependency changes through the
owner's normal package workflow. No new repository, foreign package, hold, global
compiler configuration or disabled security update is required. Alternatively,
the owner can provide an appropriately managed build host; its tool/library
identities and compatibility with this host must then be recorded anew.

After provisioning, run the retained preparation utility as UID 1000 with a new
output root, for example `prepared-2` beneath the private evidence root. Recheck
upstream/distribution advisories before retrying; do not blindly reuse a stale
security review. The utility requires the exact pinned local inputs and verifies
them; it never fetches dependencies. It uses Meson with `--wrap-mode=nodownload`,
then `ninja -j2 bwrap`, never `meson install` or upstream sandbox tests.

The successful manifest must say `prepared_not_qualified`, record the actual
ELF/dependencies, and provide the final staged executable's SHA-256. Review that
manifest and hash before approving any root action. Do not substitute the source
archive hash or the rejected system helper hash for the missing executable hash.

## 2. Proposed privileged installation, only after exact artifact approval

Final path: `/opt/orchid/bubblewrap/0.12.0/bin/bwrap`.
Proposed policy file: `/etc/apparmor.d/orchid-bwrap-012`.
The prepared policy is `docs/phase2c2_orchid_bwrap_012.apparmor` in this checkpoint.
The administrator must first verify its reviewed SHA-256 and inspect its diff
against `/etc/apparmor.d/bwrap-userns-restrict`. It retains both setup and child
rules with separate names; its attachment is only the exact new path. Current
loaded-policy state must be inspected with the appropriate existing administrative
access; it is unknown from this checkpoint's non-privileged inspection.

The commands below are **review material for that future root session**. Values
for `BUILD_OUTPUT`, `REVIEWED_BWRAP_SHA256`, `PROFILE_SOURCE`, and
`REVIEWED_PROFILE_SHA256` must come from the specific owner-reviewed build and
checkpoint. There is no executable digest to fill in today. Do not use a hash
read automatically from an unreviewed build manifest as approval.

```sh
set -eu
# Preconditions: owner approved exact artifact and profile; running as root.
# BUILD_OUTPUT is the successful private output directory, not its source tree.
# PROFILE_SOURCE is an absolute path to the reviewed proposed .apparmor file.
test "$(id -u)" = 0
: "${BUILD_OUTPUT:?approved build output required}"
: "${REVIEWED_BWRAP_SHA256:?owner-reviewed executable SHA-256 required}"
: "${PROFILE_SOURCE:?reviewed profile path required}"
: "${REVIEWED_PROFILE_SHA256:?owner-reviewed profile SHA-256 required}"

# This plan starts from the observed absent application prefix. Unexpected
# existing paths require inspection; do not overwrite or recursively chown them.
test ! -e /opt/orchid && test ! -L /opt/orchid
test ! -e /etc/apparmor.d/orchid-bwrap-012
test ! -L /etc/apparmor.d/orchid-bwrap-012
# Verify /opt and /etc/apparmor.d are root-owned, non-symlink, non-writable
# by non-root before proceeding. Stop on any failed precondition or command.
namei -l /opt /etc/apparmor.d

install -d -o root -g root -m 0700 /opt/orchid
install -d -o root -g root -m 0700 /opt/orchid/bubblewrap
install -d -o root -g root -m 0700 /opt/orchid/bubblewrap/0.12.0
install -d -o root -g root -m 0700 /opt/orchid/bubblewrap/0.12.0/bin
install -o root -g root -m 0600 "$BUILD_OUTPUT/stage/bwrap" \
  /opt/orchid/bubblewrap/0.12.0/bin/bwrap
# Verify root-owned copied bytes before exposing execution permissions.
printf '%s  %s\n' "$REVIEWED_BWRAP_SHA256" \
  /opt/orchid/bubblewrap/0.12.0/bin/bwrap | sha256sum --check --strict
getcap /opt/orchid/bubblewrap/0.12.0/bin/bwrap
# Required: empty capabilities output; regular x86-64 ELF and reviewed libs.
readelf -h -l -d /opt/orchid/bubblewrap/0.12.0/bin/bwrap

install -o root -g root -m 0600 "$PROFILE_SOURCE" \
  /etc/apparmor.d/orchid-bwrap-012
printf '%s  %s\n' "$REVIEWED_PROFILE_SHA256" \
  /etc/apparmor.d/orchid-bwrap-012 | sha256sum --check --strict
apparmor_parser --config-file /dev/null --skip-kernel-load --skip-cache \
  --jobs 1 --max-jobs 1 -I /etc/apparmor.d /etc/apparmor.d/orchid-bwrap-012
# Separate, explicitly approved host-policy activation step:
apparmor_parser --config-file /dev/null --skip-cache --replace \
  --jobs 1 --max-jobs 1 /etc/apparmor.d/orchid-bwrap-012
chmod 0644 /etc/apparmor.d/orchid-bwrap-012
chmod 0755 /opt/orchid /opt/orchid/bubblewrap \
  /opt/orchid/bubblewrap/0.12.0 /opt/orchid/bubblewrap/0.12.0/bin \
  /opt/orchid/bubblewrap/0.12.0/bin/bwrap
```

These steps must be run with stop-on-error handling; do not paste them into a
shell that continues after failure. In a failed partial installation, keep the
prefix private/non-executable and Orchid blocked pending owner inspection.
Do not run `ldd`. Confirm loaded `orchid_bwrap_012` and
`orchid_unpriv_bwrap_012` profiles separately; a successful syntax check or an
on-disk file does not prove their loaded state. Verify the optional new local
include files are absent or separately reviewed. No old global profile or sysctl
changes are part of this proposal.

## 3. Later Orchid selection and qualification

Installation alone does not activate Orchid. In the separately authorized
repository maintenance operation:

1. Add the narrow, typed reviewed-candidate qualification input using the actual
   observer. Bind only this root-owned path and the exact reviewed binary digest,
   source/build provenance and host/profile identities. Keep normal use blocked.
2. Review the exact parent PATH
   `/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin`. Update trusted composition and
   the observer together; do not expose task/environment-controlled helper paths.
   Keep root-owned search-directory checks and explicit expected path checks.
   A missing private helper must reject before a system/bundled fallback can run.
3. Check pinned Codex's `--help` capability selection and actual helper execution
   identity in ordinary sandbox, managed native shell and filesystem-helper paths.
   Retain exact environments, UMask 0077, required managed backend/lifetime settings
   and all existing authority/source/runtime/scratch separation.
4. Run the existing full non-generation qualification matrices, including the
   relevant setup path-resolution security regression. No startup failure counts
   as denial. Recheck helper identity before/after; no reduced compatibility flag.
5. Refresh native retirement/scaffold/managed and contained acceptance evidence,
   fresh C1 fixture, affected code-bound proofs, focused regressions and full suite.
   Select normal readiness only after the required fresh evidence passes with
   normal expiry. Historical evidence is not changed or reissued.

Do not resume the unfinished supervisor-to-DONE route as part of dependency
activation. No model/API route, grant or allowance reset is needed.

## Update and rollback behavior

Ordinary applications still use the package-managed `/usr/bin/bwrap`; root
installation under `/opt` does not replace it or alter anyone else's PATH.
Ubuntu package updates remain enabled. The private binary is not a dpkg version
and therefore cannot block an official security update by package version ordering.
Its explicit PATH precedence would, however, keep Orchid on that private version
until a deliberate reviewed migration.

The owner must monitor official upstream advisories/releases and Ubuntu's actual
patch disposition. An official compatible fix can replace this temporary route
after authenticated provenance and fresh qualification at `/usr/bin/bwrap`.
Remove the private path/profile only after stopping dependent operations and
reviewing loaded-state consequences; do not remove shared system profiles.

Rollback of Orchid activation first blocks the route and withdraws its current
qualification. It must not repin the historical hash, enable the rejected system
binary, silently remove the first PATH component and continue, or use the bundle.
The known-vulnerable installed helper remains unavailable to Orchid unless a
separate future reviewed fixed package and exact identity supersede it.
