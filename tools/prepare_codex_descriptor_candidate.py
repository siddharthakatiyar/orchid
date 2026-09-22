"""Prepare the exact local descriptor patch; never install or select a CLI.

Run with ``python tools/prepare_codex_descriptor_candidate.py SOURCE BUILD_ROOT``.
The default action inspects. ``--action apply`` adds the exact descriptor patch;
``--action reconcile`` permits only the reviewed Cargo workspace metadata update.
Fetch and frozen build/test commands require the validated corrected input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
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
CORRECTED_LOCK_SHA256 = "a2cb91dfb2e8112bc81d05158fa00b9698e2df8cc1ae0547b5dc5606a44904d3"
COMPARISON = PATCH.with_name("codex-0.153.4-workspace-lock-comparison.json")
COMPARISON_SHA256 = "391eebdb2c531de38126c05b79fde3d00900444b394e658a3e6c1a7dcf040ffb"


def local_identity_mapping(workspace: Path, original: dict, metadata: dict) -> list[dict]:
    """Use Cargo's local manifest identities, including implicit workspace members."""
    version = tomllib.loads((workspace / "Cargo.toml").read_text())["workspace"]["package"]["version"]
    paths = {Path(p["manifest_path"]).resolve().parent for p in metadata["packages"]
             if p.get("source") is None}
    mapping = []
    for package in metadata["packages"]:
        if package.get("source") is not None:
            continue
        path = Path(package["manifest_path"]).resolve()
        relative = str(path.relative_to(workspace.resolve()))
        manifest = tomllib.loads(path.read_text())["package"]
        declared = version if manifest["version"] == {"workspace": True} else manifest["version"]
        if (package["name"], package["version"]) != (manifest["name"], declared):
            raise ValueError("Cargo metadata differs from local manifest")
        for dependency in package.get("dependencies", []):
            if dependency.get("path") and Path(dependency["path"]).resolve() not in paths:
                raise ValueError("local path dependency missing from Cargo metadata")
        records = [p for p in original["package"]
                   if p["name"] == package["name"] and p.get("source") is None]
        if len(records) != 1:
            raise ValueError("local manifest has no unique original lock identity")
        old = records[0]["version"]
        if old == declared:
            continue
        if manifest["version"] != {"workspace": True} or old != "0.0.0" or declared != "0.153.4":
            raise ValueError("unreviewed local version change")
        mapping.append({"name": package["name"], "old_version": old,
                        "new_version": declared, "manifest": relative,
                        "manifest_sha256": sha256(path)})
    return sorted(mapping, key=lambda item: item["name"])


def compare_locks(original: dict, candidate: dict, mapping: list[dict]) -> dict:
    """Compare lock identities/edges, resolving Cargo's abbreviated references."""
    identity = lambda p: (p["name"], p["version"], p.get("source", ""))
    approved = {(m["name"], m["old_version"], ""): (m["name"], m["new_version"], "")
                for m in mapping}
    if len(approved) != len(mapping):
        raise ValueError("duplicate approved local identity")

    def normalized(lock, replacements):
        packages = {identity(p): p for p in lock["package"]}
        if len(packages) != len(lock["package"]):
            raise ValueError("duplicate lock package identity")
        def reference(value):
            match = re.fullmatch(r"([^ ]+)(?: ([^ ()]+))?(?: \((.+)\))?", value)
            if not match:
                raise ValueError(f"malformed dependency reference: {value}")
            name, version, source = match.groups()
            found = [key for key in packages if key[0] == name
                     and (version is None or key[1] == version)
                     and (source is None or key[2] == source)]
            if len(found) != 1:
                raise ValueError(f"ambiguous or missing dependency reference: {value}")
            return replacements.get(found[0], found[0])
        result = {}
        for key, package in packages.items():
            mapped = replacements.get(key, key)
            if mapped in result:
                raise ValueError("local mapping creates an identity collision")
            record = dict(package)
            record["version"] = mapped[1]
            if "dependencies" in record:
                record["dependencies"] = sorted(reference(d) for d in record["dependencies"])
            result[mapped] = record
        return result

    before = normalized(original, approved)
    after = normalized(candidate, {})
    errors = []
    if {k: v for k, v in original.items() if k != "package"} != {
            k: v for k, v in candidate.items() if k != "package"}:
        errors.append({"kind": "top_level_metadata_changed"})
    for key in sorted(before.keys() | after.keys()):
        if before.get(key) != after.get(key):
            errors.append({"identity": key, "expected": before.get(key), "actual": after.get(key)})
    for key in approved:
        if key not in {identity(p) for p in original["package"]}:
            errors.append({"kind": "mapping_missing_original", "identity": key})
    return {"accepted": not errors, "local_mapping": mapping,
            "package_count": len(after), "external_package_count": sum(bool(key[2]) for key in after),
            "dependency_edge_count": sum(len(p.get("dependencies", [])) for p in after.values()),
            "mapped_original_graph_sha256": hashlib.sha256(json.dumps(
                [before[k] for k in sorted(before)], sort_keys=True).encode()).hexdigest(),
            "candidate_graph_sha256": hashlib.sha256(json.dumps(
                [after[k] for k in sorted(after)], sort_keys=True).encode()).hexdigest(),
            "differences": errors}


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
    """Report explicit members only; corrected-input acceptance uses Cargo metadata."""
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
    original_bytes = git("show", "HEAD:codex-rs/Cargo.lock") + "\n"
    if hashlib.sha256(original_bytes.encode()).hexdigest() != LOCK_SHA256:
        raise ValueError("the original official lockfile has changed")
    current_lock = sha256(source / "codex-rs/Cargo.lock")
    if current_lock not in (LOCK_SHA256, CORRECTED_LOCK_SHA256):
        raise ValueError("the lockfile has changed outside the reviewed correction")
    if sha256(PATCH) != PATCH_SHA256:
        raise ValueError("the reviewed descriptor patch has changed")
    status = git("status", "--porcelain", "--untracked-files=all")
    changed = {line[3:] for line in status.splitlines()}
    corrected = current_lock == CORRECTED_LOCK_SHA256
    if corrected:
        changed.discard("codex-rs/Cargo.lock")
    patched = bool(changed & set(PATCHED_FILES))
    if changed != (set(PATCHED_FILES) if patched else set()) or (patched and any(
            sha256(source / name) != expected for name, expected in PATCHED_FILES.items())):
        raise ValueError("source changes differ from the exact descriptor patch")
    comparison = None
    if corrected:
        if not COMPARISON.is_file() or sha256(COMPARISON) != COMPARISON_SHA256:
            raise ValueError("reviewed lock comparison evidence missing or changed")
        expected = json.loads(COMPARISON.read_text())
        metadata = json.loads(subprocess.check_output(
            [str(Path(environment["PATH"].split(":")[0]) / "cargo"), "metadata",
             "--locked", "--offline", "--no-deps", "--format-version", "1"],
            cwd=source / "codex-rs", env=environment, text=True))
        original = tomllib.loads(original_bytes)
        mapping = local_identity_mapping(source / "codex-rs", original, metadata)
        comparison = compare_locks(original, tomllib.loads((source / "codex-rs/Cargo.lock").read_text()), mapping)
        if not comparison["accepted"] or any(expected.get(k) != v for k, v in comparison.items()):
            raise ValueError("corrected lock semantic comparison failed")
        if (expected["source_commit"], expected["original_lock_sha256"], expected["corrected_lock_sha256"],
            expected["descriptor_patch_sha256"]) != (SOURCE_COMMIT, LOCK_SHA256, CORRECTED_LOCK_SHA256, PATCH_SHA256):
            raise ValueError("comparison source/patch binding changed")
    return {"source_commit": SOURCE_COMMIT, "source_tree": git("rev-parse", "HEAD^{tree}"),
            "patch_sha256": PATCH_SHA256, "lockfile_sha256": current_lock,
            "patched": patched, "corrected": corrected, "comparison": comparison, "target": TARGET,
            "explicit_member_version_mismatches": lock_version_mismatches(source / "codex-rs")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("build_root", type=Path)
    parser.add_argument("--action", choices=("inspect", "apply", "reconcile", "fetch"), default="inspect")
    args = parser.parse_args()
    if (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (1000, 1000, 1000, 1000):
        raise ValueError("preparation requires ordinary Orchid UID/GID 1000")
    source = args.source.resolve(strict=True)
    root = args.build_root.resolve(strict=True)
    environment = build_environment(root)
    record = inspect_source(source, environment)
    if args.action == "reconcile" and not record["corrected"]:
        with (root / "workspace-reconcile.log").open("x") as output:
            subprocess.run([str(root / "toolchain/bin/cargo"), "update", "--workspace", "--offline"],
                           cwd=source / "codex-rs", env=environment, stdout=output,
                           stderr=subprocess.STDOUT, check=True)
        record = inspect_source(source, environment)
        if not record["corrected"]:
            raise ValueError("workspace correction was not produced")
    elif args.action == "apply" and not record["patched"]:
        for flags in (("--check",), ()):
            subprocess.run(["/usr/bin/git", "-C", str(source), "apply", *flags, str(PATCH)],
                           env=environment, check=True)
        record = inspect_source(source, environment)
    elif args.action == "fetch":
        if not record["patched"] or not record["corrected"]:
            raise ValueError("locked fetch requires the exact patch and reviewed corrected lock; no arbitrary metadata rewrite permitted")
        version = subprocess.check_output([str(root / "toolchain/bin/rustc"), "--version"],
                                          env=environment, text=True)
        if not version.startswith("rustc 1.95.0 "):
            raise ValueError("private toolchain is not Rust 1.95.0")
        command = [str(root / "toolchain/bin/cargo"), "fetch", "--locked", "--target", TARGET]
        with (root / "prepared-fetch.log").open("x") as output:
            result = subprocess.run(command, cwd=source / "codex-rs", env=environment,
                                    stdout=output, stderr=subprocess.STDOUT)
        record.update({"fetch_command": command, "exit_code": result.returncode})
        if sha256(source / "codex-rs/Cargo.lock") != CORRECTED_LOCK_SHA256:
            raise ValueError("lockfile changed during fetch")
    print(json.dumps(record, indent=2))


if __name__ == "__main__":
    main()
