"""Provider configuration loading, isolated from task/supervisor contracts."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from contracts import ContractValidationError


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    kind: str
    provider_org: str
    qualified_model_classes: frozenset[str] = frozenset({"cheap"})
    options: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.name or not self.kind or not self.provider_org:
            raise ContractValidationError("provider configuration requires name, kind, and provider_org")
        unsupported = set(self.qualified_model_classes) - {"cheap", "strong"}
        if unsupported:
            raise ContractValidationError(f"unknown model classes: {sorted(unsupported)}")


def _from_mapping(data: Mapping[str, Any]) -> tuple[ProviderConfig, ...]:
    providers = data.get("providers")
    if not isinstance(providers, list):
        raise ContractValidationError("provider configuration requires a providers array")
    result = []
    names: set[str] = set()
    for raw in providers:
        if not isinstance(raw, Mapping):
            raise ContractValidationError("each provider configuration must be an object")
        config = ProviderConfig(raw.get("name", ""), raw.get("kind", ""), raw.get("provider_org", ""),
                                frozenset(raw.get("qualified_model_classes", ["cheap"])), raw.get("options", {}))
        if config.name in names:
            raise ContractValidationError(f"duplicate provider configuration: {config.name}")
        names.add(config.name)
        result.append(config)
    return tuple(result)


def load_provider_config(path: str | Path) -> tuple[ProviderConfig, ...]:
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise ContractValidationError(f"cannot read provider configuration: {source}") from exc
    try:
        data = tomllib.loads(text) if source.suffix == ".toml" else json.loads(text)
    except (json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ContractValidationError(f"invalid provider configuration: {source}") from exc
    return _from_mapping(data)
