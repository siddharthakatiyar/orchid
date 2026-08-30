"""Explicit adapter registration; unknown providers never silently fall back."""

from __future__ import annotations

from contracts import ContractValidationError
from .base import ProviderAdapter


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, ProviderAdapter] = {}

    def register(self, name: str, adapter: ProviderAdapter) -> None:
        if not name:
            raise ContractValidationError("provider registration name is required")
        if name in self._providers:
            raise ContractValidationError(f"provider already registered: {name}")
        self._providers[name] = adapter

    def get(self, name: str) -> ProviderAdapter | None:
        return self._providers.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._providers))
