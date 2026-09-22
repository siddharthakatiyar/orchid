"""Prepare the exact local descriptor patch; never install or select a CLI.

Run with ``python tools/prepare_codex_descriptor_candidate.py SOURCE BUILD_ROOT``.
The default action inspects. ``--action apply`` requires pristine official source;
``--action fetch`` requires the exact patch and a consistent unchanged lockfile.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tomllib

SOURCE_COMMIT = "3d2ee51ca2d5db578f328aa75e20aa22c0197c9a"
LOCK_SHA256 = "3494b8a78d0f643556a83a9cc184e912bcab9f4c5640288952f4223452ba5dc8"
PATCH = Path(__file__).with_name("patches") / "codex-0.153.4-owned-mask-descriptors.patch"
PATCH_SHA256 = "3cf353d076b5a8e55f44128947e4ec2b635dbc37404b2add57dc6c28859b3e35"
PATCHED_FILES = {
    "codex-rs/linux-sandbox/src/bwrap.rs": "c11b8d92f8890f1240014e52a05db2d7fd6188b10b37c82aa0bf506d6e98cacb",
    "codex-rs/linux-sandbox/src/bwrap_descriptor_tests.rs": "4f5ee6c57bc29dbc8bec32c888954a385867f35bef07ef3141f33477027c377a",
}
TARGET = "x86_64-unknown-linux-gnu"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_environment(root: Path) -> dict[str, str]:
    """Construct an explicit environment without inheriting account settings."""
    return {
        "PATH": f"{root / 'toolchain/bin'}:/usr/bin:/bin",
        "HOME": str(root / "build-home"),
        "CARGO_HOME": str(root / "cargo-home"),
        "CARGO_TARGET_DIR": str(root / "target"),
        "TMPDIR": str(root / "tmp"),
        "LC_ALL": "C.UTF-8",
        "CARGO_BUILD_JOBS": "2",
        "CARGO_INCREMENTAL": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }


def lock_version_mismatches(workspace: Path) -> list[dict[str, str]]:
    """Report local inherited versions; never normalize either input."""
    manifest = tomllib.loads((workspace / "Cargo.toml").read_text())
    lock = tomllib.loads((workspace / "Cargo.lock").read_text())
    version = manifest["workspace"]["package"]["version"]
    local = {p["name"]: p["version"] for p in lock["package"] if "source" not in p}
    differences = []
    for member in manifest["workspace"]["members"]:
        package = tomllib.loads((workspace / member / "Cargo.toml").read_text()).get("package")
        if not package or package.get("version") != {"workspace": True}:
            continue
        locked = local.get(package["name"])
        if locked != version:
            differences.append({"name": package["name"], "manifest": version,
                                "locked": locked or "absent"})
    return sorted(differences, key=lambda item: item["name"])


def inspect_source(source: Path, environment: dict[str, str]) -> dict:
    def git(*arguments):
        return subprocess.check_output(
            ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-C", str(source), *arguments],
            env=environment, text=True).rstrip("\n")

    if git("rev-parse", "HEAD") != SOURCE_COMMIT:
        raise ValueError("source is not the reviewed official release commit")
    if sha256(source / "codex-rs/Cargo.lock") != LOCK_SHA256:
        raise ValueError("the official lockfile has changed")
    if sha256(PATCH) != PATCH_SHA256:
        raise ValueError("the reviewed descriptor patch has changed")
    status = git("status", "--porcelain", "--untracked-files=all")
    changed = {line[3:] for line in status.splitlines()}
    patched = bool(status)
    if patched and (changed != set(PATCHED_FILES) or any(
            sha256(source / name) != expected for name, expected in PATCHED_FILES.items())):
        raise ValueError("source changes differ from the exact descriptor patch")
    return {"source_commit": SOURCE_COMMIT, "source_tree": git("rev-parse", "HEAD^{tree}"),
            "patch_sha256": PATCH_SHA256, "lockfile_sha256": LOCK_SHA256,
            "patched": patched, "target": TARGET,
            "lock_version_mismatches": lock_version_mismatches(source / "codex-rs")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("build_root", type=Path)
    parser.add_argument("--action", choices=("inspect", "apply", "fetch"), default="inspect")
    args = parser.parse_args()
    if (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (1000, 1000, 1000, 1000):
        raise ValueError("preparation requires ordinary Orchid UID/GID 1000")
    source = args.source.resolve(strict=True)
    root = args.build_root.resolve(strict=True)
    environment = build_environment(root)
    record = inspect_source(source, environment)
    if args.action == "apply":
        if record["patched"]:
            raise ValueError("patch is already applied")
        for flags in (("--check",), ()):
            subprocess.run(["/usr/bin/git", "-C", str(source), "apply", *flags, str(PATCH)],
                           env=environment, check=True)
        record = inspect_source(source, environment)
    elif args.action == "fetch":
        if not record["patched"] or record["lock_version_mismatches"]:
            raise ValueError("locked fetch requires the exact patch and consistent upstream lockfile; no metadata rewrite permitted")
        version = subprocess.check_output([str(root / "toolchain/bin/rustc"), "--version"],
                                          env=environment, text=True)
        if not version.startswith("rustc 1.95.0 "):
            raise ValueError("private toolchain is not Rust 1.95.0")
        command = [str(root / "toolchain/bin/cargo"), "fetch", "--locked", "--target", TARGET]
        with (root / "prepared-fetch.log").open("x") as output:
            result = subprocess.run(command, cwd=source / "codex-rs", env=environment,
                                    stdout=output, stderr=subprocess.STDOUT)
        record.update({"fetch_command": command, "exit_code": result.returncode})
        if sha256(source / "codex-rs/Cargo.lock") != LOCK_SHA256:
            raise ValueError("lockfile changed during fetch")
    print(json.dumps(record, indent=2))


if __name__ == "__main__":
    main()
