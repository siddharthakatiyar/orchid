"""Provider interface. Concrete adapters own all native SDK/CLI behavior."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from contracts import AdapterIdentity, CancellationToken, ProviderRequest
from .outcome import RawAdapterOutcome


@dataclass(frozen=True)
class PreflightResult:
    status: str
    reason_code: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {
            "ready",
            "disabled",
            "unavailable",
            "misconfigured",
            "capacity_exhausted",
        }:
            raise ValueError("invalid preflight status")


class ProviderAdapter(Protocol):
    """Future Claude Code/OpenCode/Codex adapters implement this exact interface."""

    def identity(self) -> AdapterIdentity: ...
    def preflight(self) -> PreflightResult: ...
    def invoke_raw(
        self, request: ProviderRequest, cancellation: CancellationToken
    ) -> RawAdapterOutcome: ...
