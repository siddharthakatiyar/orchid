"""Opt-in standing-policy settings for per-project shared dependency caches in worktree test runs.

Off by default so existing policy hashes and test environments are unchanged unless a project opts in.
When enabled, worktree test runs receive lockfile-keyed, private (0700) cache directories under the durable root
via ``UV_CACHE_DIR``, ``PIP_CACHE_DIR`` and ``npm_config_cache``, bounded by ``max_bytes`` with LRU eviction.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

CACHE_ECOSYSTEMS = ("uv", "pip", "npm")
DEFAULT_CACHE_MAX_BYTES = 1024 * 1024 * 1024  # 1 GiB per project
MIN_CACHE_MAX_BYTES = 1024  # 1 KiB minimum (keeps small test budgets valid while refusing zero/negative)
MAX_CACHE_MAX_BYTES = 64 * 1024 * 1024 * 1024  # 64 GiB upper bound
_KEYS = {"enabled", "ecosystems", "max_bytes"}


@dataclass(frozen=True)
class DependencyCacheSettings:
    enabled: bool = False
    ecosystems: tuple[str, ...] = CACHE_ECOSYSTEMS
    max_bytes: int = DEFAULT_CACHE_MAX_BYTES

    def to_document(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "ecosystems": list(self.ecosystems),
            "max_bytes": self.max_bytes,
        }


def parse_dependency_cache(document: Any, errors: list[str]) -> DependencyCacheSettings | None:
    """Validate the ``dependency_cache`` section, appending every problem to ``errors``."""

    if document is None:
        return None
    if not isinstance(document, Mapping):
        errors.append("dependency_cache must be an object")
        return None
    problems: list[str] = []
    for key in sorted(set(document) - _KEYS):
        problems.append(f"dependency_cache: unknown field {key!r}")

    enabled = document.get("enabled", False)
    if not isinstance(enabled, bool):
        problems.append("dependency_cache.enabled must be a boolean")
        enabled = False

    raw_ecosystems = document.get("ecosystems")
    if raw_ecosystems is None:
        ecosystems = list(CACHE_ECOSYSTEMS)
    elif not isinstance(raw_ecosystems, list) or not raw_ecosystems or not all(
        isinstance(item, str) for item in raw_ecosystems
    ):
        problems.append(
            f"dependency_cache.ecosystems must be a non-empty list of {', '.join(CACHE_ECOSYSTEMS)}"
        )
        ecosystems = list(CACHE_ECOSYSTEMS)
    else:
        ecosystems = []
        for item in raw_ecosystems:
            if item not in CACHE_ECOSYSTEMS:
                problems.append(
                    f"dependency_cache.ecosystems: unknown ecosystem {item!r} "
                    f"(known: {', '.join(CACHE_ECOSYSTEMS)})"
                )
            elif item not in ecosystems:
                ecosystems.append(item)

    max_bytes = document.get("max_bytes", DEFAULT_CACHE_MAX_BYTES)
    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or not MIN_CACHE_MAX_BYTES <= max_bytes <= MAX_CACHE_MAX_BYTES
    ):
        problems.append(
            f"dependency_cache.max_bytes must be an integer in [{MIN_CACHE_MAX_BYTES}, {MAX_CACHE_MAX_BYTES}]"
        )
        max_bytes = DEFAULT_CACHE_MAX_BYTES

    errors.extend(problems)
    if problems:
        return None
    return DependencyCacheSettings(
        enabled=enabled,
        ecosystems=tuple(ecosystems),
        max_bytes=max_bytes,
    )
