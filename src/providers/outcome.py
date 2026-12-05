"""Immutable provider-neutral adapter facts and deterministic classification."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from contracts import (
    AdapterIdentity,
    AuditMetadata,
    LimitSignal,
    NormalizedOutcome,
    ProviderExecutionResult,
    ProviderRequest,
    ProviderUsage,
)


ADAPTER_OUTCOME_VERSION = "1"
MAX_DIAGNOSTIC_ARTIFACT_BYTES = 16 * 1024
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,95}$")
# Values of ``safe_error_detail``: short identifier-like facts (a version, an id), never native text.
_SAFE_DETAIL_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$")
MAX_SAFE_ERROR_DETAILS = 4


class AdapterStatus(StrEnum):
    """Closed adapter facts observed before control-plane policy classification."""

    COMPLETED = "completed"
    PROCESS_FAILED = "process_failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    RATE_LIMITED = "rate_limited"
    CAPACITY_EXHAUSTED = "capacity_exhausted"
    AUTHENTICATION_FAILED = "authentication_failed"
    MISCONFIGURED = "misconfigured"
    INVALID_OUTPUT = "invalid_output"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class AdapterArtifact:
    """Reference to retained bytes; diagnostic bytes must already be redacted."""

    path: Path
    byte_count: int | None = None
    sha256: str | None = None
    redacted: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", Path(self.path))
        if self.byte_count is not None and self.byte_count < 0:
            raise ValueError("artifact byte_count cannot be negative")
        if self.sha256 is not None and (
            len(self.sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.sha256)
        ):
            raise ValueError("artifact sha256 must be lowercase hexadecimal")


def validate_safe_error_detail(detail: object) -> tuple[tuple[str, str], ...]:
    """``detail`` as a tuple of ``(safe key, safe value)`` pairs, or ``ValueError``."""

    if detail is None:
        return ()
    if not isinstance(detail, (tuple, list)) or len(detail) > MAX_SAFE_ERROR_DETAILS:
        raise ValueError("safe_error_detail must be a short sequence of (key, value) pairs")
    pairs: list[tuple[str, str]] = []
    for item in detail:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise ValueError("safe_error_detail entries must be (key, value) pairs")
        key, value = item
        if not isinstance(key, str) or _SAFE_CODE.fullmatch(key) is None:
            raise ValueError("safe_error_detail keys must be bounded identifiers")
        if not isinstance(value, str) or _SAFE_DETAIL_VALUE.fullmatch(value) is None:
            raise ValueError("safe_error_detail values must be bounded identifier-like strings")
        pairs.append((key, value))
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("safe_error_detail keys must be unique")
    return tuple(pairs)


@dataclass(frozen=True)
class RawAdapterOutcome:
    """Facts returned by an adapter before retry or task-state policy is applied.

    Native error text is intentionally absent. If a bounded diagnostic is retained, the adapter
    must redact it before constructing this value and mark the artifact accordingly.
    """

    adapter_status: AdapterStatus
    started_at: str
    completed_at: str
    adapter_outcome_version: str = ADAPTER_OUTCOME_VERSION
    exit_code: int | None = None
    termination_signal: int | None = None
    timed_out: bool = False
    cancelled: bool = False
    stdout_artifact: AdapterArtifact | None = None
    stderr_artifact: AdapterArtifact | None = None
    structured_output_artifact: AdapterArtifact | None = None
    diagnostic_artifact: AdapterArtifact | None = None
    native_session_id: str | None = None
    native_turn_id: str | None = None
    native_usage: ProviderUsage = field(default_factory=ProviderUsage)
    native_error_category: str | None = None
    safe_error_code: str | None = None
    # Bounded facts that explain ``safe_error_code`` (for example ``("server_version", "0.1.15")``): safe keys and
    # identifier-like values only, never native error text, tokens or paths.
    safe_error_detail: tuple[tuple[str, str], ...] = ()
    # The adapter vouches that ``safe_error_code`` and ``safe_error_detail`` explain the failure to the owner, so they are
    # surfaced in the execution result and the BLOCKED reason. Off by default: other adapters' records and reasons (and
    # results rebuilt from older records) keep their exact bytes.
    surface_safe_error: bool = False
    # Structured limit facts (kind and reset time only; never native text). See contracts.limits.
    limit_signal: LimitSignal | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.adapter_status, AdapterStatus):
            object.__setattr__(self, "adapter_status", AdapterStatus(self.adapter_status))
        if self.adapter_outcome_version != ADAPTER_OUTCOME_VERSION:
            raise ValueError("unsupported adapter outcome version")
        if not self.started_at or not self.completed_at:
            raise ValueError("raw outcome timestamps are required")
        if self.exit_code is not None and not isinstance(self.exit_code, int):
            raise ValueError("exit_code must be an integer when present")
        if self.termination_signal is not None and self.termination_signal <= 0:
            raise ValueError("termination_signal must be positive when present")
        if self.timed_out != (self.adapter_status is AdapterStatus.TIMED_OUT):
            raise ValueError("timed_out must agree with adapter_status")
        if self.cancelled != (self.adapter_status is AdapterStatus.CANCELLED):
            raise ValueError("cancelled must agree with adapter_status")
        if not isinstance(self.native_usage, ProviderUsage):
            raise ValueError("native_usage must be ProviderUsage")
        if self.native_usage.input_tokens < 0 or self.native_usage.output_tokens < 0:
            raise ValueError("native usage token counts cannot be negative")
        for name, value in (
            ("native_session_id", self.native_session_id),
            ("native_turn_id", self.native_turn_id),
        ):
            if value is not None and (
                not isinstance(value, str)
                or len(value) > 256
                or any(ord(character) < 32 for character in value)
            ):
                raise ValueError(f"{name} is not a bounded printable string")
        if (
            self.native_error_category is not None
            and _SAFE_CODE.fullmatch(self.native_error_category) is None
        ):
            raise ValueError("native_error_category must be a bounded category identifier")
        if self.safe_error_code is not None and _SAFE_CODE.fullmatch(self.safe_error_code) is None:
            raise ValueError("safe_error_code must be a bounded stable identifier")
        object.__setattr__(self, "safe_error_detail", validate_safe_error_detail(self.safe_error_detail))
        if self.diagnostic_artifact is not None:
            if not self.diagnostic_artifact.redacted:
                raise ValueError("diagnostic artifacts must be marked redacted")
            if (
                self.diagnostic_artifact.byte_count is None
                or self.diagnostic_artifact.byte_count > MAX_DIAGNOSTIC_ARTIFACT_BYTES
            ):
                raise ValueError("diagnostic artifacts must have a bounded byte count")


@dataclass(frozen=True)
class OutcomeClassificationContext:
    """Immutable invocation facts needed by the pure classifier."""

    request: ProviderRequest
    adapter_version: str

    def __post_init__(self) -> None:
        if not self.adapter_version:
            raise ValueError("adapter_version is required")


class _SelectedTarget(Protocol):
    provider_alias: str
    independence_group: str
    native_model_id: str


def _configured_identity(
    selected_target: _SelectedTarget | AdapterIdentity,
    context: OutcomeClassificationContext,
) -> AdapterIdentity:
    if isinstance(selected_target, AdapterIdentity):
        provider = selected_target.provider
        provider_org = selected_target.provider_org
        model = selected_target.model_by_class.get(context.request.model_class)
        if model is None:
            raise ValueError("configured adapter identity has no selected model")
    else:
        provider = selected_target.provider_alias
        provider_org = selected_target.independence_group
        model = selected_target.native_model_id
    return AdapterIdentity(
        provider=provider,
        provider_org=provider_org,
        adapter_version=context.adapter_version,
        qualified_model_classes=frozenset({context.request.model_class}),
        model_by_class={context.request.model_class: model},
    )


def classify_adapter_outcome(
    raw_outcome: RawAdapterOutcome,
    selected_target: _SelectedTarget | AdapterIdentity,
    invocation_context: OutcomeClassificationContext,
) -> ProviderExecutionResult:
    """Purely classify immutable adapter facts into the frozen normalized result.

    The function performs no I/O, environment inspection, clock read, retry decision, or task
    mutation. Configured identity is reconstructed exclusively from ``selected_target``.
    """

    if not isinstance(raw_outcome, RawAdapterOutcome):
        raise TypeError("raw_outcome must be RawAdapterOutcome")
    identity = _configured_identity(selected_target, invocation_context)
    audit = replace(
        # ``for_request`` performs only deterministic hashing and immutable construction.
        AuditMetadata.for_request(invocation_context.request, identity),
        started_at=raw_outcome.started_at,
        finished_at=raw_outcome.completed_at,
    )
    status_map: dict[AdapterStatus, tuple[NormalizedOutcome, str | None]] = {
        AdapterStatus.COMPLETED: (NormalizedOutcome.SUCCESS, None),
        AdapterStatus.PROCESS_FAILED: (
            NormalizedOutcome.FAILED,
            "provider_transient",
        ),
        AdapterStatus.TIMED_OUT: (NormalizedOutcome.TIMEOUT, "timeout"),
        AdapterStatus.CANCELLED: (NormalizedOutcome.CANCELLED, "cancelled"),
        AdapterStatus.RATE_LIMITED: (
            NormalizedOutcome.RATE_LIMITED,
            "provider_rate_limited",
        ),
        AdapterStatus.CAPACITY_EXHAUSTED: (
            NormalizedOutcome.SESSION_LIMIT,
            "provider_capacity_exhausted",
        ),
        AdapterStatus.AUTHENTICATION_FAILED: (
            NormalizedOutcome.NEEDS_HUMAN,
            "provider_authentication_failed",
        ),
        AdapterStatus.MISCONFIGURED: (
            NormalizedOutcome.NEEDS_HUMAN,
            "provider_misconfigured",
        ),
        AdapterStatus.INVALID_OUTPUT: (
            NormalizedOutcome.INVALID_OUTPUT,
            "invalid_provider_output",
        ),
        # There is no automatic retry signal for an uncertain process fact.
        AdapterStatus.UNCERTAIN: (
            NormalizedOutcome.NEEDS_HUMAN,
            "uncertain_process_outcome",
        ),
    }
    outcome, failure_reason = status_map[raw_outcome.adapter_status]
    failure_code: str | None = None
    failure_detail: tuple[tuple[str, str], ...] = ()
    if raw_outcome.adapter_status is AdapterStatus.COMPLETED and (
        raw_outcome.exit_code not in {None, 0}
        or raw_outcome.termination_signal is not None
    ):
        outcome = NormalizedOutcome.INVALID_OUTPUT
        failure_reason = "success_with_nonzero_exit"
    elif raw_outcome.safe_error_code is not None and outcome is not NormalizedOutcome.SUCCESS:
        # Safe adapter detail is an execution fact, never a provider-native exception string.
        failure_reason = raw_outcome.safe_error_code
        if raw_outcome.surface_safe_error:
            failure_code = raw_outcome.safe_error_code
            failure_detail = raw_outcome.safe_error_detail
    return ProviderExecutionResult(
        outcome=outcome,
        audit=audit,
        failure_reason=failure_reason,
        failure_code=failure_code,
        failure_detail=failure_detail,
        exit_code=raw_outcome.exit_code,
        stdout_path=(
            raw_outcome.stdout_artifact.path
            if raw_outcome.stdout_artifact is not None
            else None
        ),
        stderr_path=(
            raw_outcome.stderr_artifact.path
            if raw_outcome.stderr_artifact is not None
            else None
        ),
        usage=raw_outcome.native_usage,
        limit_signal=(
            raw_outcome.limit_signal
            if outcome in {NormalizedOutcome.RATE_LIMITED, NormalizedOutcome.SESSION_LIMIT}
            else None
        ),
    )


__all__ = [
    "ADAPTER_OUTCOME_VERSION",
    "MAX_DIAGNOSTIC_ARTIFACT_BYTES",
    "AdapterArtifact",
    "AdapterStatus",
    "OutcomeClassificationContext",
    "RawAdapterOutcome",
    "classify_adapter_outcome",
    "validate_safe_error_detail",
]
