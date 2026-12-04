"""``t3_thread_v1`` configuration and per-instance capability descriptors.

A descriptor states, for one T3 provider instance, its provider family, the models it may run and
which approval behaviour it supports. Routing reads descriptors, never T3's own state, and keeps
reviewer independence: an implementer and its reviewer must come from different provider
families. The family is the Orchid ``independence_group`` of the candidate.

Configuration is a ``[t3]`` table (TOML) or ``"t3"`` object (JSON)::

    [t3]
    url = "ws://127.0.0.1:3773/ws"
    token_env = "ORCHID_T3_TOKEN"        # the bearer session, scoped; never the owner's
    project_id = "<T3 project id>"
    state_dir = "~/.orchid/t3"           # optional; durable replay cursors live here

    [[t3.instances]]
    instance_id = "claudeAgent"
    provider_family = "anthropic"
    models = ["claude-sonnet-5-5"]
    approval_support = ["approval-required"]
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from contracts import ContractValidationError

from .t3_client import Secret
from .t3_protocol import RESTRICTED_RUNTIME_MODE

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
DEFAULT_TOKEN_ENV = "ORCHID_T3_TOKEN"
KNOWN_APPROVAL_MODES = ("approval-required", "auto-accept-edits", "auto", "full-access")


@dataclass(frozen=True)
class T3InstanceDescriptor:
    instance_id: str
    provider_family: str
    models: tuple[str, ...]
    approval_support: tuple[str, ...] = (RESTRICTED_RUNTIME_MODE,)
    enabled: bool = True
    options: tuple[Mapping[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.instance_id or ""):
            raise ContractValidationError("t3 instance_id is not a valid name")
        if not _NAME.fullmatch(self.provider_family or ""):
            raise ContractValidationError("t3 provider_family is not a valid name")
        if not self.models or not all(_MODEL.fullmatch(model) for model in self.models):
            raise ContractValidationError(f"t3 instance {self.instance_id} needs at least one valid model")
        unknown = set(self.approval_support) - set(KNOWN_APPROVAL_MODES)
        if unknown:
            raise ContractValidationError(f"t3 instance {self.instance_id}: unknown approval modes {sorted(unknown)}")

    @property
    def supports_restricted_mode(self) -> bool:
        return RESTRICTED_RUNTIME_MODE in self.approval_support

    @property
    def independence_group(self) -> str:
        return self.provider_family

    def availability_key(self, model: str) -> tuple[str, str]:
        """``(provider, account)`` for the tracker; joined with ``/`` it is ``t3/<instance>/<model>``."""

        return t3_availability_key(self.instance_id, model)

    def to_dict(self) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "provider_family": self.provider_family,
            "models": list(self.models),
            "approval_support": list(self.approval_support),
            "enabled": self.enabled,
        }


def t3_availability_key(instance_id: str, model: str) -> tuple[str, str]:
    return "t3", f"{instance_id}/{model}"


@dataclass(frozen=True)
class T3EngineConfig:
    url: str
    project_id: str
    token_env: str = DEFAULT_TOKEN_ENV
    state_dir: Path | None = None
    approval_timeout_seconds: float = 120.0
    require_server_config: bool = True
    instances: tuple[T3InstanceDescriptor, ...] = ()
    # Held only when a caller passes it explicitly (tests, a secret manager); otherwise read from
    # ``token_env`` at use time so the token never sits in a config object or file.
    _token: Secret | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not (self.url.startswith("ws://") or self.url.startswith("wss://")):
            raise ContractValidationError("t3 url must be a ws:// or wss:// URL")
        if "@" in self.url.split("/", 3)[2]:
            raise ContractValidationError("t3 url must not embed credentials")
        if not self.project_id:
            raise ContractValidationError("t3 project_id is required")
        if self.approval_timeout_seconds <= 0:
            raise ContractValidationError("t3 approval_timeout_seconds must be positive")
        names = [item.instance_id for item in self.instances]
        if len(names) != len(set(names)):
            raise ContractValidationError("duplicate t3 instance_id")

    def token(self) -> Secret | None:
        if self._token is not None:
            return self._token
        value = os.environ.get(self.token_env, "").strip()
        return Secret(value) if value else None

    def with_token(self, token: str) -> "T3EngineConfig":
        from dataclasses import replace

        return replace(self, _token=Secret(token))

    def descriptor(self, instance_id: str) -> T3InstanceDescriptor | None:
        return next((item for item in self.instances if item.instance_id == instance_id), None)


def parse_t3_config(data: Mapping[str, Any]) -> T3EngineConfig:
    table = data.get("t3", data)
    if not isinstance(table, Mapping):
        raise ContractValidationError("t3 configuration must be an object")
    descriptors = []
    for raw in table.get("instances", []):
        if not isinstance(raw, Mapping):
            raise ContractValidationError("each t3 instance must be an object")
        descriptors.append(
            T3InstanceDescriptor(
                instance_id=str(raw.get("instance_id", "")),
                provider_family=str(raw.get("provider_family", "")),
                models=tuple(raw.get("models", ())),
                approval_support=tuple(raw.get("approval_support", (RESTRICTED_RUNTIME_MODE,))),
                enabled=bool(raw.get("enabled", True)),
                options=tuple(dict(item) for item in raw.get("options", ())),
            )
        )
    if "token" in table:
        raise ContractValidationError("t3 token must come from the environment (token_env), not the config file")
    state_dir = table.get("state_dir")
    return T3EngineConfig(
        url=str(table.get("url", "")),
        project_id=str(table.get("project_id", "")),
        token_env=str(table.get("token_env", DEFAULT_TOKEN_ENV)),
        state_dir=Path(str(state_dir)).expanduser() if state_dir else None,
        approval_timeout_seconds=float(table.get("approval_timeout_seconds", 120.0)),
        require_server_config=bool(table.get("require_server_config", True)),
        instances=tuple(descriptors),
    )


def load_t3_config(path: str | Path) -> T3EngineConfig:
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
        data = tomllib.loads(text) if source.suffix == ".toml" else json.loads(text)
    except (OSError, ValueError) as exc:
        raise ContractValidationError(f"cannot read t3 configuration: {source}") from exc
    return parse_t3_config(data)


# -- routing ----------------------------------------------------------------------------------


def eligible_instances(
    descriptors: Iterable[T3InstanceDescriptor],
    *,
    model: str | None = None,
    exclude_families: Iterable[str] = (),
    require_restricted_mode: bool = True,
) -> list[T3InstanceDescriptor]:
    """Deterministic candidate filter: enabled, supports the restricted runtime mode, runs ``model``
    when given, and is not from an excluded provider family. Sorted by instance id."""

    excluded = set(exclude_families)
    return sorted(
        (
            item
            for item in descriptors
            if item.enabled
            and (item.supports_restricted_mode or not require_restricted_mode)
            and (model is None or model in item.models)
            and item.provider_family not in excluded
        ),
        key=lambda item: item.instance_id,
    )


def reviewer_candidates(
    descriptors: Sequence[T3InstanceDescriptor], implementer_instance: str
) -> list[T3InstanceDescriptor]:
    """Instances allowed to review work implemented on ``implementer_instance``: a different
    provider family, never merely a different instance of the same family."""

    implementer = next((item for item in descriptors if item.instance_id == implementer_instance), None)
    if implementer is None:
        raise ContractValidationError("implementer instance has no descriptor")
    return eligible_instances(descriptors, exclude_families={implementer.provider_family})


def check_independence(
    descriptors: Sequence[T3InstanceDescriptor], implementer_instance: str, reviewer_instance: str
) -> bool:
    by_id = {item.instance_id: item for item in descriptors}
    implementer, reviewer = by_id.get(implementer_instance), by_id.get(reviewer_instance)
    return (
        implementer is not None
        and reviewer is not None
        and implementer.provider_family != reviewer.provider_family
    )


__all__ = [
    "DEFAULT_TOKEN_ENV",
    "T3EngineConfig",
    "T3InstanceDescriptor",
    "check_independence",
    "eligible_instances",
    "load_t3_config",
    "parse_t3_config",
    "reviewer_candidates",
    "t3_availability_key",
]
