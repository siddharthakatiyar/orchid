from __future__ import annotations

import pytest

from execution.environment import (
    EnvironmentBuildError,
    ExplicitEnvironmentCredentialSource,
    build_child_environment,
)


AMBIENT = {
    "PATH": "/fake/bin",
    "LANG": "C.UTF-8",
    "SELECTED_PROVIDER_KEY": "selected-secret",
    "UNRELATED_OPENAI_KEY": "openai-secret",
    "UNRELATED_ANTHROPIC_KEY": "anthropic-secret",
    "UNRELATED_DEEPSEEK_KEY": "deepseek-secret",
    "AWS_SECRET_ACCESS_KEY": "aws-secret",
}


def test_child_environment_contains_only_allowlist_selected_credential_and_local_values():
    child = build_child_environment(
        ambient_environment=AMBIENT,
        inherit_allowlist=("PATH", "LANG"),
        credential_env_refs=("SELECTED_PROVIDER_KEY",),
        credential_source=ExplicitEnvironmentCredentialSource(),
        execution_local={"ORCHID_EXECUTION_ID": "exec-1"},
    )

    assert dict(child) == {
        "PATH": "/fake/bin",
        "LANG": "C.UTF-8",
        "SELECTED_PROVIDER_KEY": "selected-secret",
        "ORCHID_EXECUTION_ID": "exec-1",
    }
    assert not any(name.startswith("UNRELATED_") for name in child)
    assert "AWS_SECRET_ACCESS_KEY" not in child


def test_missing_selected_credential_fails_without_value_disclosure():
    with pytest.raises(EnvironmentBuildError) as error:
        build_child_environment(
            ambient_environment=AMBIENT,
            inherit_allowlist=(),
            credential_env_refs=("MISSING_SELECTED_KEY",),
            credential_source=ExplicitEnvironmentCredentialSource(),
        )

    assert "selected-secret" not in str(error.value)
    assert "openai-secret" not in str(error.value)
