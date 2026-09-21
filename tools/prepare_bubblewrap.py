"""Offline preparation of the reviewed v0.12.0 source; never installs or runs bwrap.

Inputs are the retained release archive, maintainer key, signed tag and source
member manifest. This is trusted maintenance composition, not worker input.
Environment filtering is not an OS sandbox. See the preparation report for the
source review and the separate, still-pending deployment/qualification gates.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import tarfile

VERSION = "0.12.0"
COMMIT = "2a76602a8c71f36c1527cf9fc3417d9149822e0c"
TAG = "014a04330642e5c870418beb621532cb896e0002"
SIGNER = "252C6FEA78A69D3BC0AD458A616C5BDC0C29AB04"
INPUT_HASHES = {
    "bubblewrap-0.12.0.tar.xz": "9760d007363e3abba7c747489910f9f82d9fca53ba3bd3282e396fa3c97a3314",
    "maintainer.asc": "8477bf79b898f047667a5818b3c24223d83c1a3693b7bd585c20eed9d8077675",
    "tag.raw": "6f828c9b314bc267561ed0af9c4d3cce242fb8a9e6ccc6a2f91537956b0f631b",
    "source-files.json": "5bf454bcc0341f7a35c62dbecec3bcf5aba3bc03b30880fb4c2e52f04fe68fd0",
}
PREFIX = "/opt/orchid/bubblewrap/0.12.0"
MESON_OPTIONS = (
    "--backend=ninja", "--buildtype=release", "--wrap-mode=nodownload",
    "--prefix=" + PREFIX, "-Dtests=false", "-Dman=disabled",
    "-Dbash_completion=disabled", "-Dzsh_completion=disabled",
    "-Dselinux=enabled", "-Dassume_kernel=5.6.0",
    "-Dbuild_rpath=", "-Dinstall_rpath=", "-Dpython=/usr/bin/python3",
)
TOOLS = {"meson": "meson", "ninja": "ninja-build", "cc": "gcc",
         "pkg-config": "pkgconf", "readelf": "binutils"}
LIBRARIES = {"libcap": "libcap-dev", "libselinux": "libselinux1-dev"}


class PreparationError(ValueError):
    pass


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run_command(argv, *, cwd, env):
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True,
                          text=True, timeout=120, check=False, umask=0o077)


def private_directory(path):
    """Reject links and group/other access; retain identity across subprocesses."""
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise PreparationError("directory must be absolute and have no symlink ancestors")
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise PreparationError("directory must be user-owned mode 0700")
    return info.st_dev, info.st_ino


def checked_inputs(evidence):
    result = {}
    for name, expected in INPUT_HASHES.items():
        p = evidence / name
        if not p.is_file() or p.is_symlink():
            raise PreparationError("missing regular provenance input: " + name)
        data = p.read_bytes()
        if sha(data) != expected:
            raise PreparationError("input hash mismatch: " + name)
        result[name] = data
    return result


def archive_members(data, expected):
    """Verify every member against the reviewed signed-tree mapping before extraction."""
    contents = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as archive:
        for member in archive.getmembers():
            path = Path(member.name)
            if (path.is_absolute() or ".." in path.parts or not path.parts
                    or path.parts[0] != "bubblewrap-0.12.0"):
                raise PreparationError("unsafe archive member")
            if member.isdir():
                continue
            name = str(Path(*path.parts[1:]))
            if name not in expected or name in contents:
                raise PreparationError("unexpected or duplicate archive member")
            item = expected[name]
            if member.issym() and item["mode"] == "120000":
                # The only links in this exact release are local license aliases.
                if name not in {"LICENSE", "COPYING.LIB"} or member.linkname != "COPYING":
                    raise PreparationError("unreviewed source link")
                payload = member.linkname.encode()
            elif member.isfile() and item["mode"] in {"100644", "100755"}:
                payload = archive.extractfile(member).read()
            else:
                raise PreparationError("unsupported archive member type")
            git_hash = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()
            if sha(payload) != item["sha256"] or git_hash != item["git_blob"]:
                raise PreparationError("source member identity mismatch")
            contents[name] = (item["mode"], payload)
    if set(contents) != set(expected):
        raise PreparationError("source member missing")
    return contents


def inspect_elf(path, call):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o6022 or not info.st_mode & 0o100):
        raise PreparationError("unsafe built artifact")
    if "security.capability" in os.listxattr(path):
        raise PreparationError("file capabilities are forbidden")
    header = call(["/usr/bin/readelf", "-h", str(path)])
    program = call(["/usr/bin/readelf", "-l", str(path)])
    dynamic = call(["/usr/bin/readelf", "-d", str(path)])
    if "ELF64" not in header or "Advanced Micro Devices X86-64" not in header:
        raise PreparationError("wrong artifact architecture")
    if "/lib64/ld-linux-x86-64.so.2" not in program:
        raise PreparationError("unsupported ELF interpreter")
    needed = re.findall(r"\(NEEDED\).*?\[(.*?)\]", dynamic)
    if set(needed) != {"libcap.so.2", "libselinux.so.1", "libc.so.6"}:
        raise PreparationError("unsupported declared dynamic dependencies")
    if "(RPATH)" in dynamic or "(RUNPATH)" in dynamic:
        raise PreparationError("unreviewed loader path")
    return {"sha256": sha(path.read_bytes()), "bytes": info.st_size,
            "mode": oct(stat.S_IMODE(info.st_mode)), "uid": info.st_uid,
            "architecture": "x86_64", "interpreter": "/lib64/ld-linux-x86-64.so.2",
            "needed": needed, "elf_header": header, "elf_program": program,
            "elf_dynamic": dynamic}


def prepare(evidence: Path, output: Path, *, runner=run_command):
    repository = Path(__file__).resolve().parents[1]
    evidence_identity = private_directory(evidence)
    if evidence.is_relative_to(repository) or output.parent != evidence:
        raise PreparationError("output must be a fresh direct child of private external evidence")
    data = checked_inputs(evidence)
    output.mkdir(mode=0o700)  # no reuse, even if an old directory looks empty
    identities = {evidence: evidence_identity, output: private_directory(output)}
    for name in ("home", "tmp", "gnupg", "source", "build", "stage"):
        p = output / name
        p.mkdir(mode=0o700)
        identities[p] = private_directory(p)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(output / "home"),
           "TMPDIR": str(output / "tmp"), "GNUPGHOME": str(output / "gnupg"),
           "LC_ALL": "C", "TZ": "UTC", "CC": "/usr/bin/cc",
           "SOURCE_DATE_EPOCH": "1787738971", "PYTHONNOUSERSITE": "1"}
    record = {"version": VERSION, "source_commit": COMMIT, "tag": TAG,
              "signer": SIGNER, "inputs": INPUT_HASHES, "commands": [],
              "environment": env, "status": "preparing", "artifact": None,
              "qualified": False, "installed": False, "namespace_calls": 0,
              "model_calls": 0, "build_options": MESON_OPTIONS}

    def guard():
        for path, identity in identities.items():
            if private_directory(path) != identity:
                raise PreparationError("preparation directory substituted")

    def call(argv, *, optional=False):
        guard()
        result = runner(argv, cwd=output, env=dict(env))
        guard()
        record["commands"].append({"argv": argv, "returncode": result.returncode,
                                   "stdout": result.stdout, "stderr": result.stderr})
        if result.returncode and not optional:
            raise PreparationError("command failed: " + argv[0])
        return result if optional else result.stdout

    try:
        if os.getuid() == 0 or platform.machine() != "x86_64":
            raise PreparationError("requires non-root native x86_64 host")
        raw = data["tag.raw"]
        payload, signature = raw.split(b"-----BEGIN PGP SIGNATURE-----", 1)
        if (not payload.startswith(("object " + COMMIT + "\ntype commit\ntag v0.12.0\n").encode())
                or hashlib.sha1(b"tag " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != TAG):
            raise PreparationError("signed tag identity mismatch")
        for name, value in (("maintainer.asc", data["maintainer.asc"]),
                            ("tag-payload", payload),
                            ("tag-signature", b"-----BEGIN PGP SIGNATURE-----" + signature)):
            (output / name).write_bytes(value)
        call(["/usr/bin/gpg", "--batch", "--import", str(output / "maintainer.asc")])
        verified = call(["/usr/bin/gpg", "--batch", "--no-auto-key-retrieve", "--status-fd", "1",
                         "--verify", str(output / "tag-signature"), str(output / "tag-payload")])
        if "[GNUPG:] VALIDSIG " + SIGNER + " " not in verified:
            raise PreparationError("required maintainer signature missing")
        members = archive_members(data["bubblewrap-0.12.0.tar.xz"],
                                  json.loads(data["source-files.json"]))
        record["verified_source_members"] = len(members)
        record["provenance"] = "pinned maintainer signature plus reviewed complete archive/tree mapping"
        for name, (mode, value) in members.items():
            target = output / "source" / name
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if mode == "120000":
                target.symlink_to(value.decode())
            else:
                target.write_bytes(value)
                target.chmod(0o700 if mode == "100755" else 0o600)
        missing = [package for tool, package in TOOLS.items() if not Path("/usr/bin", tool).is_file()]
        for library, package in LIBRARIES.items():
            if "pkgconf" in missing:
                missing.append(package)
                continue
            result = call(["/usr/bin/pkg-config", "--modversion", library], optional=True)
            if result.returncode:
                missing.append(package)
            elif library == "libselinux" and tuple(map(int, result.stdout.strip().split("."))) < (2, 1, 9):
                raise PreparationError("libselinux >=2.1.9 required")
        if missing:
            record["missing_packages"] = sorted(set(missing))
            raise PreparationError("missing build prerequisites: " + ", ".join(sorted(set(missing))))
        for tool in TOOLS:
            call(["/usr/bin/" + tool, "--version"])
        call(["/usr/bin/meson", "setup", str(output / "build"), str(output / "source"), *MESON_OPTIONS])
        call(["/usr/bin/ninja", "-C", str(output / "build"), "-j2", "bwrap"])
        built = output / "build/bwrap"
        artifact = inspect_elf(built, call)
        guard()
        destination = output / "stage/bwrap"
        with destination.open("xb") as stream:
            stream.write(built.read_bytes())
        destination.chmod(0o700)
        if sha(destination.read_bytes()) != artifact["sha256"]:
            raise PreparationError("artifact changed during staging")
        artifact.update(path=str(destination), mode="0o700")
        record.update(status="prepared_not_qualified", artifact=artifact)
    except (PreparationError, OSError, subprocess.SubprocessError) as error:
        record.update(status="blocked", reason=str(error), artifact=None)
    guard()  # Never write a ready/blocked manifest through substituted directories.
    with (output / "manifest.json").open("x") as stream:
        json.dump(record, stream, indent=2)
        stream.write("\n")
    return record


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("output", type=Path)
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    result = prepare(args.evidence, args.output)
    print(json.dumps({k: result.get(k) for k in ("status", "reason", "artifact")}, indent=2))
    raise SystemExit(0 if result["status"] == "prepared_not_qualified" else 1)
