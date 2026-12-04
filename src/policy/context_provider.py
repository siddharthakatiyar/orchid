"""Opt-in settings for the ContextOS context provider (a section of the per-project standing policy).

Off by default. A policy that does not mention ``context_provider`` (or sets ``enabled: false``) leaves the
ContextBuilder exactly as it was: no subprocess, no extra bytes in the packet.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# ContextOS bounds the pack request's token budget to this range (contracts/context-pack.v1.json).
MIN_TOKEN_BUDGET = 256
MAX_TOKEN_BUDGET = 32000
_KEYS = {"enabled", "binary", "timeout_seconds", "token_budget", "project", "remote_url", "max_content_bytes", "cli_verify"}


@dataclass(frozen=True)
class ContextProviderSettings:
    enabled: bool = False
    binary: str = "contextos"  # executable name on PATH, or an absolute path
    timeout_seconds: float = 30.0
    token_budget: int = 4000  # the ContextOS pack budget (exact o200k_base tokens)
    project: str | None = None  # a ContextOS project identity or selector, used verbatim when set
    remote_url: str | None = None  # otherwise the identity is derived from this (or from the task's repo_url)
    max_content_bytes: int = 32 * 1024  # Orchid-side cap on verified retrieved bytes put into the packet
    cli_verify: bool = False  # additionally run ``contextos pack verify`` (the Python checks always run)

    def to_document(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "enabled": self.enabled,
            "binary": self.binary,
            "timeout_seconds": self.timeout_seconds,
            "token_budget": self.token_budget,
            "max_content_bytes": self.max_content_bytes,
            "cli_verify": self.cli_verify,
        }
        if self.project is not None:
            document["project"] = self.project
        if self.remote_url is not None:
            document["remote_url"] = self.remote_url
        return document


def parse_context_provider(document: Any, errors: list[str]) -> ContextProviderSettings | None:
    """Validate the ``context_provider`` section, appending every problem to ``errors``."""

    if document is None:
        return None
    if not isinstance(document, Mapping):
        errors.append("context_provider must be an object")
        return None
    problems: list[str] = []
    for key in sorted(set(document) - _KEYS):
        problems.append(f"context_provider: unknown field {key!r}")
    enabled = document.get("enabled", False)
    if not isinstance(enabled, bool):
        problems.append("context_provider.enabled must be a boolean")
        enabled = False
    binary = document.get("binary", "contextos")
    if not isinstance(binary, str) or not binary.strip() or "\x00" in binary:
        problems.append("context_provider.binary must be a non-empty string")
        binary = "contextos"
    timeout = document.get("timeout_seconds", 30.0)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 600:
        problems.append("context_provider.timeout_seconds must be a number in (0, 600]")
        timeout = 30.0
    budget = document.get("token_budget", 4000)
    if isinstance(budget, bool) or not isinstance(budget, int) or not MIN_TOKEN_BUDGET <= budget <= MAX_TOKEN_BUDGET:
        problems.append(f"context_provider.token_budget must be an integer in [{MIN_TOKEN_BUDGET}, {MAX_TOKEN_BUDGET}]")
        budget = 4000
    max_bytes = document.get("max_content_bytes", 32 * 1024)
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1024 <= max_bytes <= 4 * 1024 * 1024:
        problems.append("context_provider.max_content_bytes must be an integer in [1024, 4194304]")
        max_bytes = 32 * 1024
    values: dict[str, str | None] = {}
    for name in ("project", "remote_url"):
        value = document.get(name)
        if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > 512):
            problems.append(f"context_provider.{name} must be a non-empty string of at most 512 characters")
            value = None
        values[name] = value
    cli_verify = document.get("cli_verify", False)
    if not isinstance(cli_verify, bool):
        problems.append("context_provider.cli_verify must be a boolean")
        cli_verify = False
    # Without project/remote_url the identity comes from the task's repo_url; the provider fails closed if absent.
    errors.extend(problems)
    if problems:
        return None
    return ContextProviderSettings(
        enabled, binary, float(timeout), budget, values["project"], values["remote_url"], max_bytes, cli_verify
    )
