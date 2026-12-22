"""The standing execution policy record: shape, validation and the pure decision function.

A standing policy is the owner's durable answer to "what may Orchid do in this project without asking
again". It replaces a per-call grant for routine work; anything it does not cover still needs a grant.
Nothing here touches I/O, so the same inputs always give the same decision; the one exception is a command request
that names its worktree, whose path arguments are resolved (symlinks included) against it.

Fail closed: every list defaults to empty, which allows nothing. A field the policy does not mention
never widens what is allowed.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config.schema import IntegrationMode

from .arguments import argument_violations
from .context_provider import ContextProviderSettings, parse_context_provider
from .dependency_cache import DependencyCacheSettings, parse_dependency_cache
from .scope_amendment import ScopeAmendmentPolicy, parse_scope_amendment
from .test_selection import TestSelectionSettings, parse_test_selection

POLICY_VERSION = 1
ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")

# Actions that always need a human grant unless the policy removes them from ``human_grant_required``.
GRANT_ACTIONS = ("paid_api_spend", "escalation", "deploy", "merge", "credential_use")
DEFAULT_HUMAN_GRANT = ("paid_api_spend", "escalation", "deploy", "merge")
NETWORK_MODES = ("none", "allowlist", "unrestricted")

_TOP_LEVEL = {
    "policy_version", "allowed_engines", "allowed_providers", "allowed_commands", "test_commands",
    "network", "max_runtime_seconds", "budget", "human_grant_required", "context_provider", "flaky_reruns",
    "scope_amendment",
    "integration_mode", "test_selection", "dependency_cache",
}


class PolicyError(ValueError):
    """The policy document is invalid. ``errors`` lists every problem found."""

    def __init__(self, errors: Sequence[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = list(errors)


@dataclass(frozen=True)
class Budget:
    max_usd_per_task: float = 0.0
    max_usd_per_day: float = 0.0


@dataclass(frozen=True)
class NetworkPolicy:
    mode: str = "none"
    allowlist: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectPolicy:
    allowed_engines: tuple[str, ...]
    allowed_providers: tuple[str, ...]
    allowed_commands: tuple[tuple[str, ...], ...]
    test_commands: tuple[tuple[str, ...], ...]
    network: NetworkPolicy
    max_runtime_seconds: int
    budget: Budget
    human_grant_required: frozenset[str]
    context_provider: ContextProviderSettings | None = None  # opt-in ContextOS retrieval; None = off
    flaky_reruns: int = 0  # reruns of a failing required test before the gate fails; 0 = off (the default)
    scope_amendment: ScopeAmendmentPolicy | None = None  # opt-in owned_files amendments (docs/SCOPE_AMENDMENTS.md); None = off

    integration_mode: IntegrationMode | None = None
    test_selection: TestSelectionSettings | None = None  # opt-in affected-test selection in SELF_TEST; None = off
    dependency_cache: DependencyCacheSettings | None = None  # opt-in per-project shared dep caches; None = off

    def to_document(self) -> dict[str, Any]:
        document = {
            "policy_version": POLICY_VERSION,
            "allowed_engines": list(self.allowed_engines),
            "allowed_providers": list(self.allowed_providers),
            "allowed_commands": [shlex.join(item) for item in self.allowed_commands],
            "test_commands": [shlex.join(item) for item in self.test_commands],
            "network": {"mode": self.network.mode, "allowlist": list(self.network.allowlist)},
            "max_runtime_seconds": self.max_runtime_seconds,
            "budget": {"max_usd_per_task": self.budget.max_usd_per_task, "max_usd_per_day": self.budget.max_usd_per_day},
            "human_grant_required": sorted(self.human_grant_required),
        }
        if self.context_provider is not None:  # absent when unset, so existing policy hashes do not change
            document["context_provider"] = self.context_provider.to_document()
        if self.flaky_reruns:  # absent when off, so existing policy hashes do not change
            document["flaky_reruns"] = self.flaky_reruns
        if self.scope_amendment is not None:  # absent when unset, so existing policy hashes do not change
            document["scope_amendment"] = self.scope_amendment.to_document()
        if self.integration_mode is not None:
            document["integration_mode"] = self.integration_mode.value
        if self.test_selection is not None:  # absent when unset, so existing policy hashes do not change
            document["test_selection"] = self.test_selection.to_document()
        if self.dependency_cache is not None:  # absent when unset, so existing policy hashes do not change
            document["dependency_cache"] = self.dependency_cache.to_document()
        return document

MAX_FLAKY_RERUNS = 5  # a hard bound: a failing test is never retried without limit


def canonical_bytes(document: Mapping[str, Any]) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def policy_sha256(document: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(document)).hexdigest()


def _strings(name: str, value: Any, errors: list[str], *, pattern: re.Pattern[str] | None = None) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        errors.append(f"{name} must be a list of non-empty strings")
        return []
    if pattern is not None:
        for item in value:
            if not pattern.fullmatch(item):
                errors.append(f"{name}: {item!r} is not a valid name")
    return list(dict.fromkeys(value))


def _commands(name: str, value: Any, errors: list[str]) -> tuple[tuple[str, ...], ...]:
    parsed: list[tuple[str, ...]] = []
    for text in _strings(name, value, errors):
        try:
            argv = tuple(shlex.split(text))
        except ValueError as error:
            errors.append(f"{name}: {text!r} cannot be split into arguments ({error})")
            continue
        if not argv:
            errors.append(f"{name}: empty command")
        elif any(character in text for character in ";&|`$<>\n"):
            errors.append(f"{name}: {text!r} contains shell syntax; list a plain argv prefix such as 'pytest -q'")
        else:
            parsed.append(argv)
    return tuple(dict.fromkeys(parsed))


def _non_negative(name: str, value: Any, errors: list[str]) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            if math.isfinite(value) and value >= 0:
                return float(value)
        except OverflowError:
            pass  # an integer can exceed the range of the float used for USD
    errors.append(f"{name} must be a number >= 0 and finite")
    return 0.0


def parse_policy(document: Any) -> ProjectPolicy:
    """Validate a policy document and return it; raise ``PolicyError`` listing every problem."""

    errors: list[str] = []
    if not isinstance(document, Mapping):
        raise PolicyError(["policy must be a JSON object"])
    for key in sorted(set(document) - _TOP_LEVEL):
        errors.append(f"unknown field {key!r}")
    if document.get("policy_version", POLICY_VERSION) != POLICY_VERSION:
        errors.append(f"policy_version must be {POLICY_VERSION}")
    engines = _strings("allowed_engines", document.get("allowed_engines"), errors, pattern=ALIAS_RE)
    providers = _strings("allowed_providers", document.get("allowed_providers"), errors, pattern=ALIAS_RE)
    commands = _commands("allowed_commands", document.get("allowed_commands"), errors)
    tests = _commands("test_commands", document.get("test_commands"), errors)

    network_doc = document.get("network", {})
    mode, allowlist = "none", []
    if not isinstance(network_doc, Mapping):
        errors.append("network must be an object")
    else:
        for key in sorted(set(network_doc) - {"mode", "allowlist"}):
            errors.append(f"network: unknown field {key!r}")
        mode = network_doc.get("mode", "none")
        if mode not in NETWORK_MODES:
            errors.append(f"network.mode must be one of {', '.join(NETWORK_MODES)}")
            mode = "none"
        allowlist = _strings("network.allowlist", network_doc.get("allowlist"), errors, pattern=HOST_RE)
        if mode == "allowlist" and not allowlist:
            errors.append("network.mode 'allowlist' needs a non-empty network.allowlist")
        if mode != "allowlist" and allowlist:
            errors.append("network.allowlist is only meaningful with mode 'allowlist'")

    runtime = document.get("max_runtime_seconds")
    if isinstance(runtime, bool) or not isinstance(runtime, int) or runtime <= 0:
        errors.append("max_runtime_seconds is required and must be a positive integer")
        runtime = 1

    budget_doc = document.get("budget", {})
    budget = Budget()
    if not isinstance(budget_doc, Mapping):
        errors.append("budget must be an object")
    else:
        for key in sorted(set(budget_doc) - {"max_usd_per_task", "max_usd_per_day"}):
            errors.append(f"budget: unknown field {key!r}")
        budget = Budget(
            _non_negative("budget.max_usd_per_task", budget_doc.get("max_usd_per_task"), errors),
            _non_negative("budget.max_usd_per_day", budget_doc.get("max_usd_per_day"), errors),
        )
        if budget.max_usd_per_day and budget.max_usd_per_task > budget.max_usd_per_day:
            errors.append("budget.max_usd_per_task cannot exceed budget.max_usd_per_day")

    raw_grants = document.get("human_grant_required")
    grants = list(DEFAULT_HUMAN_GRANT) if raw_grants is None else _strings("human_grant_required", raw_grants, errors)
    for action in grants:
        if action not in GRANT_ACTIONS:
            errors.append(f"human_grant_required: unknown action {action!r} (known: {', '.join(GRANT_ACTIONS)})")
    context_provider = parse_context_provider(document.get("context_provider"), errors)
    reruns = document.get("flaky_reruns", 0)
    if isinstance(reruns, bool) or not isinstance(reruns, int) or not 0 <= reruns <= MAX_FLAKY_RERUNS:
        errors.append(f"flaky_reruns must be an integer in [0, {MAX_FLAKY_RERUNS}]")
        reruns = 0
    scope_amendment = parse_scope_amendment(document.get("scope_amendment"), errors)
    integration_mode = None
    if "integration_mode" in document:
        try:
            integration_mode = IntegrationMode(document["integration_mode"])
        except (TypeError, ValueError):
            errors.append("integration_mode must be local_ff or pull_request")
    test_selection = parse_test_selection(document.get("test_selection"), errors)
    dependency_cache = parse_dependency_cache(document.get("dependency_cache"), errors)
    if errors:
        raise PolicyError(errors)
    return ProjectPolicy(
        tuple(engines), tuple(providers), commands, tests,
        NetworkPolicy(mode, tuple(allowlist)), int(runtime), budget, frozenset(grants), context_provider, reruns,
        scope_amendment,
        integration_mode,
        test_selection,
        dependency_cache,
    )


def normalize_policy(document: Any) -> dict[str, Any]:
    """The canonical stored form of a valid policy document."""

    return parse_policy(document).to_document()


# --- decisions ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ActionRequest:
    """One thing Orchid is about to do, described by the facts the policy speaks about."""

    kind: str  # "provider_call" | "test_command" | "command"
    engine: str | None = None
    provider: str | None = None
    billing_mode: str | None = None  # "api" spends money; "subscription" does not
    command: tuple[str, ...] | None = None
    runtime_seconds: float | None = None
    estimated_usd: float | None = None
    network_hosts: tuple[str, ...] = ()
    escalation: bool = False
    actions: tuple[str, ...] = field(default=())  # extra named actions, e.g. ("deploy",)
    # The directory a command runs in (an attempt worktree). Path arguments of commands with built-in argument rules
    # must stay inside it; without one, those paths are judged lexically (no absolute path, no ``~``, no ``..`` escape).
    worktree: str | None = None
    approved_t3_estimate: bool = False


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reasons: tuple[str, ...]

    @property
    def outcome(self) -> str:
        return "allow" if self.allowed else "needs_grant"

    def to_json(self) -> dict[str, Any]:
        return {"outcome": self.outcome, "reasons": list(self.reasons)}


def _prefix_match(argv: Sequence[str], allowed: Sequence[tuple[str, ...]]) -> list[tuple[str, ...]]:
    return [item for item in allowed if len(argv) >= len(item) and tuple(argv[: len(item)]) == item]


def _command_reason(argv: Sequence[str], allowed: Sequence[tuple[str, ...]], worktree: str | None) -> str | None:
    """``None`` when some allowed entry is a prefix of ``argv`` and nothing after that prefix is risky; else the reason.

    Risky options and paths are found by ``policy.arguments`` for the commands it knows (git, pytest, file readers).
    A violation inside the matched entry itself is the owner's explicit choice (``git diff --output`` as written) and
    does not count; the longest matching entry gives the reason when every match is refused."""

    matches = _prefix_match(argv, allowed)
    if not matches:
        return "not_allowed"
    violations = argument_violations(argv, Path(worktree).resolve() if worktree else None)
    reason = None
    for entry in sorted(matches, key=len, reverse=True):
        remaining = [v for v in violations if v.index >= len(entry)]
        if not remaining:
            return None
        reason = reason or remaining[0].reason
    return reason


def evaluate(policy: ProjectPolicy, request: ActionRequest) -> Decision:
    """Is ``request`` inside the standing policy? ``needs_grant`` means: fall back to a per-call grant."""

    reasons: list[str] = []
    if request.engine is not None and request.engine not in policy.allowed_engines:
        reasons.append("engine_not_allowed")
    if request.provider is not None and request.provider not in policy.allowed_providers:
        reasons.append("provider_not_allowed")
    if request.runtime_seconds is not None and request.runtime_seconds > policy.max_runtime_seconds:
        reasons.append("runtime_exceeds_policy")
    if request.command is not None:
        pool = policy.test_commands if request.kind == "test_command" else policy.allowed_commands + policy.test_commands
        reason = _command_reason(request.command, pool, request.worktree)
        if reason == "not_allowed":
            reasons.append("test_command_not_allowed" if request.kind == "test_command" else "command_not_allowed")
        elif reason is not None:
            reasons.append(reason)
    if request.network_hosts:
        mode = policy.network.mode
        if mode == "none" or (mode == "allowlist" and not set(request.network_hosts) <= set(policy.network.allowlist)):
            reasons.append("network_not_allowed")
    if request.billing_mode == "api":
        if "paid_api_spend" in policy.human_grant_required:
            reasons.append("paid_api_spend_needs_grant")
        elif request.estimated_usd is None or (
            not policy.budget.max_usd_per_task and not (request.engine == "t3" and request.approved_t3_estimate)
        ):
            reasons.append("budget_not_established")
        elif policy.budget.max_usd_per_task and request.estimated_usd > policy.budget.max_usd_per_task:
            reasons.append("budget_exceeded")
    if request.escalation and "escalation" in policy.human_grant_required:
        reasons.append("escalation_needs_grant")
    for action in request.actions:
        if action in policy.human_grant_required or action not in GRANT_ACTIONS:
            reasons.append(f"{action}_needs_grant")
    reasons = list(dict.fromkeys(reasons))
    return Decision(not reasons, tuple(reasons))
