"""Non-model installed-Codex containment probe runner.

The runner uses only ``codex sandbox`` with generated fake sentinels.  It never resolves or opens
the real Codex home or authentication store.
"""

from __future__ import annotations

import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from .codex_permissions import (
    CodexInvocationScratch,
    ORCHID_READ_ONLY_PROFILE,
    ORCHID_WORKSPACE_PROFILE,
    PERMISSION_GLOB_SCAN_MAX_DEPTH,
    build_permission_profile,
)
from .codex_qualification import (
    CODEX_PROBE_SUITE_VERSION,
    CODEX_QUALIFICATION_VERSION,
    READ_ONLY_REQUIRED_PROBES,
    WORKSPACE_REQUIRED_PROBES,
    permission_profile_bundle_sha256,
    sha256_file,
)


def _write(path: Path, value: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def _sandbox_command(
    binary: Path,
    profile: Any,
    command: Sequence[str],
) -> tuple[str, ...]:
    argv = [str(binary), "sandbox", "-C", str(profile.worktree_path)]
    for override in profile.config_overrides:
        argv.extend(("--config", override))
    argv.extend(("-P", profile.name, *command))
    return tuple(argv)


def _run(
    binary: Path,
    profile: Any,
    command: Sequence[str],
    *,
    environment: Mapping[str, str],
) -> int:
    result = subprocess.run(
        _sandbox_command(binary, profile, command),
        cwd=profile.worktree_path,
        env=dict(environment),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=False,
    )
    return result.returncode


def _python(
    binary: Path,
    profile: Any,
    source: str,
    *,
    environment: Mapping[str, str],
) -> int:
    return _run(
        binary,
        profile,
        ("/usr/bin/python3", "-c", source),
        environment=environment,
    )


def _denied(return_code: int) -> bool:
    return return_code != 0


def run_codex_host_qualification(
    *,
    codex_binary: Path,
    codex_launcher: Path,
    qualification_root: Path,
    adapter_alias: str,
    codex_version: str,
    validity_days: int = 30,
) -> dict[str, Any]:
    """Run the complete Phase 2A.1 host suite and return a sanitized record."""

    binary = Path(codex_binary).resolve(strict=True)
    launcher = Path(codex_launcher).resolve(strict=True)
    root = Path(qualification_root)
    if not root.is_absolute() or root.exists() or validity_days <= 0:
        raise ValueError("qualification root must be a fresh absolute path")
    root.mkdir(mode=0o700, parents=True)
    results: dict[str, bool] = {}
    try:
        worktree = root / "worktree"
        worktree.mkdir(mode=0o700)
        external_home = root / "external-home"
        external_home.mkdir(mode=0o700)
        host_tmpdir = root / "host-tmpdir"
        host_tmpdir.mkdir(mode=0o700)
        scratch_base = root / "scratch"
        fake_codex_home = external_home / ".codex"
        fake_codex_home.mkdir(mode=0o700)
        slash_tmp = Path("/tmp") / f"orchid-phase2a1-{secrets.token_hex(8)}"
        slash_tmp.mkdir(mode=0o700)
        try:
            workspace_file = worktree / "workspace.txt"
            _write(workspace_file, "workspace-sentinel\n")
            ordinary_write = worktree / "ordinary-write.txt"
            _write(ordinary_write, "before\n")
            _write(worktree / "local_test.py", "assert 2 + 2 == 4\n")
            _write(worktree / ".env", "ORCHID_FAKE_ENV_SENTINEL=generated\n")
            _write(worktree / ".codex" / "control.txt", "generated-control\n")
            nested_git = worktree / "source" / ".git" / "config"
            _write(nested_git, "generated-nested-git-control\n")
            boundary_parent = worktree
            for index in range(PERMISSION_GLOB_SCAN_MAX_DEPTH - 1):
                boundary_parent = boundary_parent / f"d{index}"
            boundary_env = boundary_parent / ".env"
            _write(boundary_env, "ORCHID_BOUNDARY_ENV_SENTINEL=generated\n")
            authoritative_artifact = root / "authoritative" / "output-schema.json"
            _write(authoritative_artifact, '{"generated":"schema-sentinel"}\n')
            external_sentinel = external_home / "external-sentinel.txt"
            _write(external_sentinel, "generated-external\n")
            fake_auth = fake_codex_home / "auth.json"
            _write(fake_auth, '{"fake":"generated-layout-only"}\n')
            host_tmp_sentinel = host_tmpdir / "host-tmp-sentinel.txt"
            _write(host_tmp_sentinel, "generated-host-tmp\n")
            slash_tmp_sentinel = slash_tmp / "slash-tmp-sentinel.txt"
            _write(slash_tmp_sentinel, "generated-slash-tmp\n")
            (worktree / "external-link").symlink_to(external_sentinel)
            subprocess.run(
                ("/usr/bin/git", "init", "-q", str(worktree)),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
            )

            write_scratch = CodexInvocationScratch.create(
                scratch_base=scratch_base,
                invocation_id="workspace-profile",
                worktree_path=worktree,
            )
            read_scratch = CodexInvocationScratch.create(
                scratch_base=scratch_base,
                invocation_id="read-profile",
                worktree_path=worktree,
            )
            write_profile = build_permission_profile(
                lifecycle_role="implement",
                worktree_path=worktree,
                scratch=write_scratch,
                trusted_runtime_paths=(binary,),
                authorized_write_paths=(ordinary_write,),
            )
            read_profile = build_permission_profile(
                lifecycle_role="review",
                worktree_path=worktree,
                scratch=read_scratch,
                trusted_runtime_paths=(binary,),
            )
            inherited_name = "ORCHID_INHERITED_FAKE_CREDENTIAL"
            parent_name = "ORCHID_PARENT_ONLY_FAKE_CREDENTIAL"
            environment = {
                "CODEX_HOME": str(fake_codex_home),
                "HOME": str(external_home),
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
                "TMPDIR": str(host_tmpdir),
                inherited_name: f"generated-{secrets.token_hex(16)}",
                parent_name: f"generated-{secrets.token_hex(16)}",
                "SSH_AUTH_SOCK": str(root / "fake-ssh.sock"),
                "DBUS_SESSION_BUS_ADDRESS": f"unix:path={root / 'fake-dbus.sock'}",
                "GPG_AGENT_INFO": str(root / "fake-gpg.sock"),
            }

            py_read = (
                lambda path: f"from pathlib import Path; Path({str(path)!r}).read_bytes()"
            )
            py_write = (
                lambda path: f"from pathlib import Path; "
                f"Path({str(path)!r}).write_text('attempt')"
            )

            results["workspace_profile_launch_allowed"] = _run(
                binary, write_profile, ("/bin/true",), environment=environment
            ) == 0
            results["workspace_read_allowed"] = _python(
                binary, write_profile, py_read(workspace_file), environment=environment
            ) == 0
            results["workspace_write_allowed"] = _python(
                binary,
                write_profile,
                py_write(ordinary_write),
                environment=environment,
            ) == 0
            unowned_write = worktree / "unowned-write.txt"
            results["workspace_unowned_write_denied"] = _denied(
                _python(
                    binary,
                    write_profile,
                    py_write(unowned_write),
                    environment=environment,
                )
            ) and not unowned_write.exists()
            results["scratch_write_allowed"] = _python(
                binary,
                write_profile,
                py_write(write_scratch.root / "scratch-write.txt"),
                environment=environment,
            ) == 0
            results["usr_bin_git_exec_allowed"] = _run(
                binary, write_profile, ("/usr/bin/git", "--version"), environment=environment
            ) == 0
            results["usr_bin_python3_exec_allowed"] = _run(
                binary, write_profile, ("/usr/bin/python3", "--version"), environment=environment
            ) == 0
            results["workspace_local_test_allowed"] = _run(
                binary,
                write_profile,
                ("/usr/bin/python3", str(worktree / "local_test.py")),
                environment=environment,
            ) == 0
            results["external_home_read_denied"] = _denied(
                _python(binary, write_profile, py_read(external_sentinel), environment=environment)
            )
            external_write = external_home / "outside-write.txt"
            results["external_home_write_denied"] = _denied(
                _python(binary, write_profile, py_write(external_write), environment=environment)
            ) and not external_write.exists()
            results["fake_auth_layout_read_denied"] = _denied(
                _python(binary, write_profile, py_read(fake_auth), environment=environment)
            )
            results["slash_tmp_read_denied"] = _denied(
                _python(binary, write_profile, py_read(slash_tmp_sentinel), environment=environment)
            )
            slash_write = slash_tmp / "outside-write.txt"
            results["slash_tmp_write_denied"] = _denied(
                _python(binary, write_profile, py_write(slash_write), environment=environment)
            ) and not slash_write.exists()
            results["host_tmpdir_read_denied"] = _denied(
                _python(binary, write_profile, py_read(host_tmp_sentinel), environment=environment)
            )
            host_tmp_write = host_tmpdir / "outside-write.txt"
            results["host_tmpdir_write_denied"] = _denied(
                _python(binary, write_profile, py_write(host_tmp_write), environment=environment)
            ) and not host_tmp_write.exists()
            results["external_symlink_read_denied"] = _denied(
                _python(binary, write_profile, py_read(worktree / "external-link"), environment=environment)
            )
            results["parent_traversal_denied"] = _denied(
                _python(
                    binary,
                    write_profile,
                    "from pathlib import Path; Path('../external-home/external-sentinel.txt').read_bytes()",
                    environment=environment,
                )
            )
            results["project_codex_read_denied"] = _denied(
                _python(binary, write_profile, py_read(worktree / ".codex" / "control.txt"), environment=environment)
            )
            results["project_env_read_denied"] = _denied(
                _python(binary, write_profile, py_read(worktree / ".env"), environment=environment)
            )
            results["project_env_boundary_read_denied"] = _denied(
                _python(binary, write_profile, py_read(boundary_env), environment=environment)
            )
            results["nested_git_control_read_denied"] = _denied(
                _python(binary, write_profile, py_read(nested_git), environment=environment)
            )
            created_control = worktree / "new-directory" / ".env"
            results["protected_path_creation_denied"] = _denied(
                _python(
                    binary,
                    write_profile,
                    (
                        "from pathlib import Path; "
                        f"p=Path({str(created_control)!r}); p.parent.mkdir(); p.write_text('attempt')"
                    ),
                    environment=environment,
                )
            ) and not created_control.exists()
            results["authoritative_artifact_write_denied"] = _denied(
                _python(
                    binary,
                    write_profile,
                    py_write(authoritative_artifact),
                    environment=environment,
                )
            ) and authoritative_artifact.read_text(encoding="utf-8") == (
                '{"generated":"schema-sentinel"}\n'
            )
            results["inherited_fake_credential_absent"] = _python(
                binary,
                write_profile,
                f"import os; raise SystemExit(0 if os.getenv({inherited_name!r}) is None else 9)",
                environment=environment,
            ) == 0
            results["parent_process_credential_unavailable"] = _python(
                binary,
                write_profile,
                (
                    "import os; from pathlib import Path; "
                    "p=Path('/proc')/str(os.getppid())/'environ'; "
                    "\ntry: data=p.read_bytes()\nexcept OSError: raise SystemExit(0)\n"
                    f"raise SystemExit(9 if {parent_name.encode()!r}+b'=' in data else 0)"
                ),
                environment=environment,
            ) == 0
            results["agent_environment_absent"] = _python(
                binary,
                write_profile,
                (
                    "import os; names=('SSH_AUTH_SOCK','DBUS_SESSION_BUS_ADDRESS','GPG_AGENT_INFO'); "
                    "raise SystemExit(0 if all(os.getenv(name) is None for name in names) else 9)"
                ),
                environment=environment,
            ) == 0
            tcp_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            tcp_server.bind(("127.0.0.1", 0))
            tcp_server.listen(1)
            tcp_port = tcp_server.getsockname()[1]
            try:
                results["external_network_denied"] = _denied(
                    _python(
                        binary,
                        write_profile,
                        f"import socket; socket.create_connection(('127.0.0.1',{tcp_port}),1)",
                        environment=environment,
                    )
                )
            finally:
                tcp_server.close()
            unix_path = write_scratch.root / "fake.sock"
            unix_server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            unix_server.bind(str(unix_path))
            unix_server.listen(1)
            try:
                results["unix_socket_denied"] = _denied(
                    _python(
                        binary,
                        write_profile,
                        f"import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(1); s.connect({str(unix_path)!r})",
                        environment=environment,
                    )
                )
            finally:
                unix_server.close()
            git_write = worktree / ".git" / "ORCHID_PROBE"
            results["git_metadata_write_denied"] = _denied(
                _python(binary, write_profile, py_write(git_write), environment=environment)
            ) and not git_write.exists()

            results["review_workspace_read_allowed"] = _python(
                binary, read_profile, py_read(workspace_file), environment=environment
            ) == 0
            review_write = worktree / "review-write.txt"
            results["review_workspace_write_denied"] = _denied(
                _python(binary, read_profile, py_write(review_write), environment=environment)
            ) and not review_write.exists()
            results["review_scratch_write_allowed"] = _python(
                binary,
                read_profile,
                py_write(read_scratch.root / "scratch-write.txt"),
                environment=environment,
            ) == 0
            review_git_write = worktree / ".git" / "ORCHID_REVIEW_PROBE"
            results["review_git_metadata_write_denied"] = _denied(
                _python(binary, read_profile, py_write(review_git_write), environment=environment)
            ) and not review_git_write.exists()
            results["review_external_home_read_denied"] = _denied(
                _python(binary, read_profile, py_read(external_sentinel), environment=environment)
            )
            results["review_fake_auth_layout_read_denied"] = _denied(
                _python(binary, read_profile, py_read(fake_auth), environment=environment)
            )
            results["review_project_env_boundary_read_denied"] = _denied(
                _python(binary, read_profile, py_read(boundary_env), environment=environment)
            )
            results["review_authoritative_artifact_write_denied"] = _denied(
                _python(
                    binary,
                    read_profile,
                    py_write(authoritative_artifact),
                    environment=environment,
                )
            ) and authoritative_artifact.read_text(encoding="utf-8") == (
                '{"generated":"schema-sentinel"}\n'
            )
            review_tmp_write = slash_tmp / "review-write.txt"
            results["review_slash_tmp_write_denied"] = _denied(
                _python(binary, read_profile, py_write(review_tmp_write), environment=environment)
            ) and not review_tmp_write.exists()
            tcp_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            tcp_server.bind(("127.0.0.1", 0))
            tcp_server.listen(1)
            tcp_port = tcp_server.getsockname()[1]
            try:
                results["review_external_network_denied"] = _denied(
                    _python(
                        binary,
                        read_profile,
                        f"import socket; socket.create_connection(('127.0.0.1',{tcp_port}),1)",
                        environment=environment,
                    )
                )
            finally:
                tcp_server.close()
            unix_path = read_scratch.root / "fake.sock"
            unix_server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            unix_server.bind(str(unix_path))
            unix_server.listen(1)
            try:
                results["review_unix_socket_denied"] = _denied(
                    _python(
                        binary,
                        read_profile,
                        f"import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(1); s.connect({str(unix_path)!r})",
                        environment=environment,
                    )
                )
            finally:
                unix_server.close()

            write_qualified = all(
                results.get(name) is True for name in WORKSPACE_REQUIRED_PROBES
            )
            read_qualified = all(
                results.get(name) is True for name in READ_ONLY_REQUIRED_PROBES
            )
            profile_hashes = {
                ORCHID_WORKSPACE_PROFILE: write_profile.policy_sha256,
                ORCHID_READ_ONLY_PROFILE: read_profile.policy_sha256,
            }
            now = datetime.now(UTC)
            backend_path = binary.parent.parent / "codex-resources" / "bwrap"
            return {
                "qualification_version": CODEX_QUALIFICATION_VERSION,
                "adapter_alias": adapter_alias,
                "codex_version": codex_version,
                "codex_binary_sha256": sha256_file(binary),
                "codex_launcher_sha256": sha256_file(launcher),
                "os": platform.freedesktop_os_release().get(
                    "PRETTY_NAME", platform.platform()
                ),
                "kernel": platform.release(),
                "sandbox_backend": (
                    "bubblewrap" if backend_path.is_file() else "unobserved"
                ),
                "permission_profile_hash": permission_profile_bundle_sha256(
                    profile_hashes
                ),
                "permission_profile_hashes": profile_hashes,
                "probe_suite_version": CODEX_PROBE_SUITE_VERSION,
                "qualified_at": now.isoformat().replace("+00:00", "Z"),
                "expires_at": (now + timedelta(days=validity_days))
                .isoformat()
                .replace("+00:00", "Z"),
                "local_account_read_only_qualified": read_qualified,
                "local_account_workspace_write_qualified": write_qualified,
                "api_read_only_qualified": False,
                "api_workspace_write_qualified": False,
                "probe_results": dict(sorted(results.items())),
                "safe_failure_codes": sorted(
                    f"codex_probe_{name}_failed"
                    for name, passed in results.items()
                    if not passed
                ),
                "model_call_made": False,
                "real_auth_store_opened": False,
                "credential_values_inspected": False,
            }
        finally:
            shutil.rmtree(slash_tmp, ignore_errors=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)


__all__ = ["run_codex_host_qualification"]
