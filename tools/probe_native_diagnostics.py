"""Bounded memory-only diagnostics for the fixed non-generating native probe.

Never returns native text, exception values, paths, hashes of output or account
contents. This module is not a generation transport or a qualification issuer.
"""
import os
import selectors
import subprocess
import time

OUTPUT_LIMIT = 65536


def classify(stderr, exit_code, native_binary=None):
    if exit_code == 0:
        return 'native_completed'
    # Labels describe only recognized diagnostics, never authenticate an account.
    if b'`sandbox_mode` and `default_permissions` overrides cannot both be set' in stderr:
        return 'conflicting_permission_overrides'
    if b'unknown variant' in stderr:
        return 'configuration_unknown_variant'
    if b'Error loading configuration:' in stderr or b'error loading config' in stderr.lower():
        return 'configuration_load_failed'
    if b'bwrap:' in stderr and b'execvp ' in stderr:
        # Match only reviewed command categories; never return the path itself.
        program = 'reviewed_native' if native_binary is not None and (b'bwrap: execvp ' + os.fsencode(native_binary) + b':') in stderr else 'other'
        for token, label in ((b'execvp /usr/bin/env:', 'env'),
                             (b'execvp /usr/bin/python3:', 'python'),
                             (b'/codex-execve-wrapper:', 'execve_wrapper'),
                             (b'/codex-linux-sandbox:', 'sandbox_helper'),
                             ):
            if token in stderr:
                if program == 'other':
                    program = label
                break
        reason = 'other'
        for token, label in ((b'Permission denied', 'eacces'),
                             (b'No such file or directory', 'enoent'),
                             (b'Operation not permitted', 'eperm')):
            if token in stderr:
                reason = label
                break
        return 'bubblewrap_exec_' + program + '_' + reason
    if b'bwrap:' in stderr:
        for marker, category in (
            (b'Creating new namespace failed', 'bubblewrap_namespace_failed'),
            (b'Creating dir', 'bubblewrap_directory_failed'),
            (b'create directory', 'bubblewrap_directory_failed'),
            (b"Can't mkdir", 'bubblewrap_directory_failed'),
            (b"Can't find source path", 'bubblewrap_source_missing'),
            (b'Unable to mount source on destination', 'bubblewrap_mount_failed'),
            (b'Unable to open destination O_PATH fd', 'bubblewrap_destination_failed'),
            (b"Can't chdir", 'bubblewrap_cwd_failed'),
            (b'execvp ', 'bubblewrap_exec_failed'),
        ):
            if marker in stderr:
                return category
        return 'bubblewrap_failed'
    if b'Traceback (most recent call last):' in stderr:
        return 'fixed_command_failed'
    if b'Permission denied' in stderr:
        return 'native_permission_denied'
    if b'No such file or directory' in stderr:
        return 'native_path_missing'
    return 'unclassified_native_failure'


def capture(command, *, seconds=30):
    process = None
    selector = selectors.DefaultSelector()
    stderr = bytearray()
    total = 0
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True)
        selector.register(process.stdout, selectors.EVENT_READ, False)
        selector.register(process.stderr, selectors.EVENT_READ, True)
        deadline = time.monotonic() + seconds
        while selector.get_map() or process.poll() is None:
            if time.monotonic() >= deadline:
                return {'category': 'native_timeout', 'exit_code': None, 'errno': None}
            for key, _ in selector.select(.02):
                data = os.read(key.fileobj.fileno(), min(4096, OUTPUT_LIMIT + 1 - total))
                total += len(data)
                if total > OUTPUT_LIMIT:
                    return {'category': 'output_limit', 'exit_code': None, 'errno': None}
                if not data:
                    selector.unregister(key.fileobj)
                elif key.data:
                    stderr.extend(data)
        return {'category': classify(stderr, process.returncode, command[0]),
                'exit_code': process.returncode, 'errno': None}
    except OSError as error:
        return {'category': 'wrapper_os_error', 'exit_code': None, 'errno': error.errno}
    except Exception:
        return {'category': 'wrapper_failed', 'exit_code': None, 'errno': None}
    finally:
        selector.close()
        if process is not None:
            if process.poll() is None:
                process.kill()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass  # The existing outer manager owns and terminates the cgroup.
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()
        stderr.clear()
