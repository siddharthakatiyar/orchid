"""Diagnostic output is a closed category, never external native text."""
import json
import sys

import pytest

from tools.probe_native_diagnostics import capture, classify, OUTPUT_LIMIT


@pytest.mark.parametrize('message,expected', [
    (b'bwrap: execvp /private/staged/bin/codex: Permission denied', 'bubblewrap_exec_reviewed_native_eacces'),
    (b'bwrap: execvp /usr/bin/env: No such file or directory', 'bubblewrap_exec_env_enoent'),
    (b'bwrap: execvp /secret/path: private secret', 'bubblewrap_exec_other_other'),
    (b'bwrap: Creating new namespace failed', 'bubblewrap_namespace_failed'),
    (b'bwrap: Unable to mount source on destination', 'bubblewrap_mount_failed'),
    (b'Error loading configuration: secret', 'configuration_load_failed'),
    (b'unknown variant secret', 'configuration_unknown_variant'),
    (b'Traceback (most recent call last): secret', 'fixed_command_failed'),
    (b'opaque secret token', 'unclassified_native_failure'),
])
def test_closed_classification(message, expected):
    assert classify(message, 1, '/private/staged/bin/codex') == expected
    assert classify(message, 0) == 'native_completed'


def test_capture_never_emits_native_streams():
    secret = 'GENERATED_PRIVATE_SENTINEL'
    command = [sys.executable, '-I', '-S', '-c',
        'import sys;print("'+secret+'");print("Error loading configuration: '+secret+'",file=sys.stderr);sys.exit(1)']
    result = capture(command)
    assert result == {'category': 'configuration_load_failed', 'exit_code': 1, 'errno': None}
    assert secret not in json.dumps(result)


def test_success_has_no_external_payload():
    result = capture([sys.executable, '-I', '-S', '-c', 'print("GENERATED_PRIVATE_SENTINEL")'])
    assert result == {'category': 'native_completed', 'exit_code': 0, 'errno': None}


def test_output_bound_is_combined_across_streams():
    result = capture([sys.executable, '-I', '-S', '-c',
        f'import os;os.write(1,b"x"*{OUTPUT_LIMIT//2});os.write(2,b"y"*{OUTPUT_LIMIT//2+1})'])
    assert result == {'category': 'output_limit', 'exit_code': None, 'errno': None}


def test_timeout_is_bounded_and_not_a_success():
    result = capture([sys.executable, '-I', '-S', '-c', 'import time;time.sleep(5)'], seconds=.05)
    assert result == {'category': 'native_timeout', 'exit_code': None, 'errno': None}


def test_launch_error_does_not_disclose_path(tmp_path):
    result = capture([str(tmp_path/'GENERATED_PRIVATE_SENTINEL')])
    assert result == {'category': 'wrapper_os_error', 'exit_code': None, 'errno': 2}
    assert 'GENERATED_PRIVATE_SENTINEL' not in json.dumps(result)


def test_similarly_named_binary_is_not_the_selected_native():
    message = b'bwrap: execvp /other/staged/bin/codex: Permission denied'
    assert classify(message, 1, '/selected/staged/bin/codex') == 'bubblewrap_exec_other_eacces'
