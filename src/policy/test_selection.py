"""Opt-in standing-policy settings for ContextOS-driven affected-test selection in SELF_TEST.

Off by default. A policy that does not mention ``test_selection`` (or sets ``mode: "full"``) leaves verification
byte-identical to before: no ContextOS impact subprocess is started, no selectors are appended, and no extra
fields or events are recorded.

``INTEGRATION`` always runs the full required test suite regardless of this setting.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

TEST_SELECTION_MODES = ("full", "affected")
TEST_SELECTION_FALLBACKS = ("full",)
MIN_IMPACT_DEPTH = 1
MAX_IMPACT_DEPTH = 12
DEFAULT_IMPACT_DEPTH = 2
_KEYS = {"mode", "fallback", "always_run", "full_run_patterns", "depth"}
_SHELL_CHARS = frozenset(";&|`$<>\n\r\x00")


def _valid_selector_or_id(value: str) -> bool:
    if not value or not value.strip() or value != value.strip() or len(value) > 512:
        return False
    if any(ch in _SHELL_CHARS for ch in value):
        return False
    if value.startswith(("-", "@", "~", "/")) or "\\" in value:
        return False
    path_part = value.split("::", 1)[0]
    if path_part in {"", ".", ".."} or "//" in path_part:
        return False
    return not any(segment in {"", ".", ".."} for segment in path_part.split("/"))


def _valid_pattern(value: str) -> bool:
    if not value or not value.strip() or len(value) > 256:
        return False
    if any(ch in _SHELL_CHARS for ch in value):
        return False
    if value.startswith(("/", "~")) or "\\" in value:
        return False
    return ".." not in value.split("/")


@dataclass(frozen=True)
class TestSelectionSettings:
    mode: str = "full"  # "full" | "affected"
    fallback: str = "full"  # "full" (fail-closed)
    always_run: tuple[str, ...] = ()  # test_ids or safe worktree-relative pytest selectors always run
    full_run_patterns: tuple[str, ...] = ()  # additional glob patterns that force a full run
    depth: int = DEFAULT_IMPACT_DEPTH  # ContextOS impact traversal depth in [1, 12]

    @property
    def enabled(self) -> bool:
        return self.mode == "affected"

    def to_document(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "mode": self.mode,
            "fallback": self.fallback,
        }
        if self.always_run:
            document["always_run"] = list(self.always_run)
        if self.full_run_patterns:
            document["full_run_patterns"] = list(self.full_run_patterns)
        if self.depth != DEFAULT_IMPACT_DEPTH:
            document["depth"] = self.depth
        return document


def parse_test_selection(document: Any, errors: list[str]) -> TestSelectionSettings | None:
    """Validate the ``test_selection`` section, appending every problem to ``errors``."""

    if document is None:
        return None
    if not isinstance(document, Mapping):
        errors.append("test_selection must be an object")
        return None
    problems: list[str] = []
    for key in sorted(set(document) - _KEYS):
        problems.append(f"test_selection: unknown field {key!r}")
    mode = document.get("mode", "full")
    if not isinstance(mode, str) or mode not in TEST_SELECTION_MODES:
        problems.append(f"test_selection.mode must be one of {', '.join(TEST_SELECTION_MODES)}")
        mode = "full"
    fallback = document.get("fallback", "full")
    if not isinstance(fallback, str) or fallback not in TEST_SELECTION_FALLBACKS:
        problems.append(f"test_selection.fallback must be one of {', '.join(TEST_SELECTION_FALLBACKS)}")
        fallback = "full"

    always_run: list[str] = []
    raw_always = document.get("always_run")
    if raw_always is not None:
        if not isinstance(raw_always, list) or not all(isinstance(item, str) for item in raw_always):
            problems.append("test_selection.always_run must be a list of strings")
        else:
            for item in raw_always:
                if not _valid_selector_or_id(item):
                    problems.append(f"test_selection.always_run: {item!r} is not a safe test_id or relative selector")
                else:
                    always_run.append(item)

    full_run_patterns: list[str] = []
    raw_patterns = document.get("full_run_patterns")
    if raw_patterns is not None:
        if not isinstance(raw_patterns, list) or not all(isinstance(item, str) for item in raw_patterns):
            problems.append("test_selection.full_run_patterns must be a list of strings")
        else:
            for item in raw_patterns:
                if not _valid_pattern(item):
                    problems.append(f"test_selection.full_run_patterns: {item!r} is not a valid relative glob pattern")
                else:
                    full_run_patterns.append(item)

    depth = document.get("depth", DEFAULT_IMPACT_DEPTH)
    if isinstance(depth, bool) or not isinstance(depth, int) or not MIN_IMPACT_DEPTH <= depth <= MAX_IMPACT_DEPTH:
        problems.append(f"test_selection.depth must be an integer in [{MIN_IMPACT_DEPTH}, {MAX_IMPACT_DEPTH}]")
        depth = DEFAULT_IMPACT_DEPTH

    errors.extend(problems)
    if problems:
        return None
    return TestSelectionSettings(
        mode=mode,
        fallback=fallback,
        always_run=tuple(dict.fromkeys(always_run)),
        full_run_patterns=tuple(dict.fromkeys(full_run_patterns)),
        depth=depth,
    )
