"""Real endpoint controls for the non-generating account-runtime probe."""
import socket

import pytest

from tools.probe_account_runtime import socket_positive_control


def test_socket_control_is_reachable_and_removed(tmp_path):
    path = tmp_path / 's'
    with socket_positive_control(path):
        assert path.is_socket()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1)
            client.connect(str(path))
    assert not path.exists()


def test_socket_control_removes_endpoint_on_probe_failure(tmp_path):
    path = tmp_path / 's'
    with pytest.raises(RuntimeError, match='probe failed'):
        with socket_positive_control(path):
            raise RuntimeError('probe failed')
    assert not path.exists()


def test_socket_control_rejects_unusable_address_before_binding(tmp_path):
    path = tmp_path / ('s' * 108)
    with pytest.raises(ValueError, match='account_probe_socket_path_too_long'):
        with socket_positive_control(path):
            pytest.fail('unusable endpoint accepted')
    assert not path.exists()
