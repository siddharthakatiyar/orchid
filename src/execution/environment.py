"""Pure construction of explicit provider-child environments."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Protocol


class EnvironmentBuildError(ValueError):
    """A selected child environment cannot be built without exposing values."""


class CredentialSource(Protocol):
    """Narrow source for only the credential names selected by routing."""

    def get_selected_credentials(
        self,
        credential_env_refs: Sequence[str],
        explicit_environment: Mapping[str, str],
    ) -> Mapping[str, str]: ...


class ExplicitEnvironmentCredentialSource:
    """Read exactly the requested names from an explicit mapping."""

    def get_selected_credentials(
        self,
        credential_env_refs: Sequence[str],
        explicit_environment: Mapping[str, str],
    ) -> Mapping[str, str]:
        selected: dict[str, str] = {}
        for name in credential_env_refs:
            if name not in explicit_environment:
                raise EnvironmentBuildError(
                    f"required selected credential {name!r} is unavailable"
                )
            value = explicit_environment[name]
            if not isinstance(value, str):
                raise EnvironmentBuildError(
                    f"required selected credential {name!r} is not text"
                )
            selected[name] = value
        return MappingProxyType(selected)


def get_selected_credentials(
    credential_env_refs: Sequence[str],
    explicit_environment: Mapping[str, str],
) -> Mapping[str, str]:
    """Compatibility function for the default narrow credential source."""

    return ExplicitEnvironmentCredentialSource().get_selected_credentials(
        credential_env_refs, explicit_environment
    )


def build_child_environment(
    *,
    ambient_environment: Mapping[str, str],
    inherit_allowlist: Sequence[str],
    credential_env_refs: Sequence[str],
    credential_source: CredentialSource,
    execution_local: Mapping[str, str] | None = None,
) -> Mapping[str, str]:
    """Return the complete provider-child environment without consulting ``os.environ``."""

    child: dict[str, str] = {}
    for name in inherit_allowlist:
        if name in ambient_environment:
            value = ambient_environment[name]
            if not isinstance(value, str):
                raise EnvironmentBuildError(f"allowlisted environment name {name!r} is not text")
            child[name] = value

    selected = credential_source.get_selected_credentials(
        tuple(credential_env_refs), ambient_environment
    )
    if set(selected) != set(credential_env_refs):
        raise EnvironmentBuildError("credential source did not return exactly the selected names")
    for name in credential_env_refs:
        value = selected[name]
        if not isinstance(value, str):
            raise EnvironmentBuildError(f"selected credential {name!r} is not text")
        if name in child and child[name] != value:
            raise EnvironmentBuildError(f"selected credential {name!r} conflicts with inheritance")
        child[name] = value

    for name, value in (execution_local or {}).items():
        if not isinstance(name, str) or not name or not isinstance(value, str):
            raise EnvironmentBuildError("execution-local environment requires text names and values")
        if name in child and child[name] != value:
            raise EnvironmentBuildError(f"execution-local environment name {name!r} conflicts")
        child[name] = value
    if any("\x00" in name or "\x00" in value for name, value in child.items()):
        raise EnvironmentBuildError("child environment cannot contain NUL bytes")
    return MappingProxyType(child)


__all__ = [
    "CredentialSource",
    "EnvironmentBuildError",
    "ExplicitEnvironmentCredentialSource",
    "build_child_environment",
    "get_selected_credentials",
]
