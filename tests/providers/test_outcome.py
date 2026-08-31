from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest

from contracts import (
    AdapterIdentity,
    CancellationToken,
    NormalizedOutcome,
    ProviderRequest,
    ProviderUsage,
    WorkerInput,
)
from providers import (
    AdapterArtifact,
    AdapterStatus,
    OutcomeClassificationContext,
    PreflightResult,
    ProviderGateway,
    ProviderRegistry,
    RawAdapterOutcome,
    classify_adapter_outcome,
)


STARTED = "2026-08-31T00:00:00Z"
COMPLETED = "2026-08-31T00:00:01Z"


def _request(tmp_path: Path) -> ProviderRequest:
    worker = WorkerInput(
        execution_id="exec-raw",
        task={"contract_version": "1", "task_id": "CP-RAW", "revision": 7},
        repository_path=tmp_path,
        worktree_path=tmp_path,
        context_packet={"manifest_id": "ctx-raw"},
        permitted_tools=(),
        timeout_seconds=1,
        maximum_attempts=2,
        input_sha="a" * 40,
    )
    return ProviderRequest("invoke-raw", worker, "configured-provider")


def _identity() -> AdapterIdentity:
    return AdapterIdentity(
        "configured-provider",
        "configured-independence",
        "adapter/v1",
        frozenset({"cheap"}),
        {"cheap": "configured-model"},
    )


def _classify(tmp_path: Path, status: AdapterStatus, **kwargs):
    request = _request(tmp_path)
    raw = RawAdapterOutcome(status, STARTED, COMPLETED, **kwargs)
    return classify_adapter_outcome(
        raw, _identity(), OutcomeClassificationContext(request, "adapter/v1")
    )


def test_raw_completed_outcome_is_immutable_and_normalizes_success(tmp_path):
    raw = RawAdapterOutcome(
        AdapterStatus.COMPLETED, STARTED, COMPLETED, exit_code=0
    )
    with pytest.raises(FrozenInstanceError):
        raw.exit_code = 9  # type: ignore[misc]
    result = classify_adapter_outcome(
        raw,
        _identity(),
        OutcomeClassificationContext(_request(tmp_path), "adapter/v1"),
    )
    assert result.outcome is NormalizedOutcome.SUCCESS
    assert result.failure_reason is None


@pytest.mark.parametrize(
    ("status", "extra", "outcome", "reason"),
    [
        (
            AdapterStatus.PROCESS_FAILED,
            {"exit_code": 7},
            NormalizedOutcome.FAILED,
            "provider_transient",
        ),
        (
            AdapterStatus.TIMED_OUT,
            {"timed_out": True},
            NormalizedOutcome.TIMEOUT,
            "timeout",
        ),
        (
            AdapterStatus.CANCELLED,
            {"cancelled": True},
            NormalizedOutcome.CANCELLED,
            "cancelled",
        ),
        (
            AdapterStatus.RATE_LIMITED,
            {},
            NormalizedOutcome.RATE_LIMITED,
            "provider_rate_limited",
        ),
        (
            AdapterStatus.CAPACITY_EXHAUSTED,
            {},
            NormalizedOutcome.SESSION_LIMIT,
            "provider_capacity_exhausted",
        ),
        (
            AdapterStatus.AUTHENTICATION_FAILED,
            {},
            NormalizedOutcome.NEEDS_HUMAN,
            "provider_authentication_failed",
        ),
        (
            AdapterStatus.MISCONFIGURED,
            {},
            NormalizedOutcome.NEEDS_HUMAN,
            "provider_misconfigured",
        ),
        (
            AdapterStatus.INVALID_OUTPUT,
            {},
            NormalizedOutcome.INVALID_OUTPUT,
            "invalid_provider_output",
        ),
        (
            AdapterStatus.UNCERTAIN,
            {},
            NormalizedOutcome.NEEDS_HUMAN,
            "uncertain_process_outcome",
        ),
    ],
)
def test_raw_statuses_have_closed_deterministic_normalization(
    tmp_path, status, extra, outcome, reason
):
    result = _classify(tmp_path, status, **extra)
    assert result.outcome is outcome
    assert result.failure_reason == reason


def test_completed_nonzero_exit_is_invalid_output(tmp_path):
    result = _classify(tmp_path, AdapterStatus.COMPLETED, exit_code=9)
    assert result.outcome is NormalizedOutcome.INVALID_OUTPUT
    assert result.failure_reason == "success_with_nonzero_exit"


def test_usage_is_preserved_only_as_execution_fact(tmp_path):
    usage = ProviderUsage(12, 5, 0.25, True)
    result = _classify(
        tmp_path, AdapterStatus.PROCESS_FAILED, exit_code=2, native_usage=usage
    )
    assert result.usage == usage
    assert not hasattr(result.usage, "route")
    assert not hasattr(result.usage, "retry")


def test_classifier_is_pure_deterministic_and_does_not_mutate_revision(
    tmp_path, monkeypatch
):
    request = _request(tmp_path)
    context = OutcomeClassificationContext(request, "adapter/v1")
    raw = RawAdapterOutcome(
        AdapterStatus.UNCERTAIN, STARTED, COMPLETED, native_session_id="thread-1"
    )
    original_task = dict(request.worker.task)

    def forbidden(*args, **kwargs):
        raise AssertionError("classifier attempted I/O")

    monkeypatch.setattr(Path, "read_text", forbidden)
    monkeypatch.setattr(Path, "write_text", forbidden)
    first = classify_adapter_outcome(raw, _identity(), context)
    second = classify_adapter_outcome(raw, _identity(), context)
    assert first == second
    assert dict(request.worker.task) == original_task
    assert request.worker.task["revision"] == 7
    assert not hasattr(first, "task_state")
    assert not hasattr(first, "retry_decision")


def test_native_error_text_is_not_a_policy_code_and_diagnostics_require_redaction(
    tmp_path
):
    diagnostic = tmp_path / "diagnostic.log"
    diagnostic.write_text("[REDACTED]", encoding="utf-8")
    with pytest.raises(ValueError, match="marked redacted"):
        RawAdapterOutcome(
            AdapterStatus.PROCESS_FAILED,
            STARTED,
            COMPLETED,
            diagnostic_artifact=AdapterArtifact(
                diagnostic, byte_count=10, redacted=False
            ),
        )
    with pytest.raises(ValueError, match="category identifier"):
        RawAdapterOutcome(
            AdapterStatus.PROCESS_FAILED,
            STARTED,
            COMPLETED,
            native_error_category="Bearer a-real-native-error-string",
        )
    raw = RawAdapterOutcome(
        AdapterStatus.PROCESS_FAILED,
        STARTED,
        COMPLETED,
        diagnostic_artifact=AdapterArtifact(
            diagnostic, byte_count=10, redacted=True
        ),
        native_error_category="transport_error",
    )
    result = classify_adapter_outcome(
        raw,
        _identity(),
        OutcomeClassificationContext(_request(tmp_path), "adapter/v1"),
    )
    assert result.failure_reason == "provider_transient"
    assert "native" not in result.failure_reason


def test_raw_outcome_repr_contains_no_credential_artifact_bytes(tmp_path):
    diagnostic = tmp_path / "diagnostic.log"
    diagnostic.write_text("[REDACTED]", encoding="utf-8")
    raw = RawAdapterOutcome(
        AdapterStatus.AUTHENTICATION_FAILED,
        STARTED,
        COMPLETED,
        diagnostic_artifact=AdapterArtifact(
            diagnostic, byte_count=10, redacted=True
        ),
    )
    assert "FAKE_SELECTED_CODEX_KEY" not in repr(raw)
    assert not hasattr(raw, "credential")
    assert not hasattr(raw, "native_error_text")


def test_gateway_rejects_selected_identity_mismatch_before_invocation(tmp_path):
    class Adapter:
        calls = 0

        def identity(self):
            return _identity()

        def preflight(self):
            return PreflightResult("ready")

        def invoke_raw(self, request, cancellation: CancellationToken):
            self.calls += 1
            raise AssertionError("identity mismatch must fail before invocation")

    adapter = Adapter()
    registry = ProviderRegistry()
    registry.register("configured-provider", adapter)
    selected = SimpleNamespace(
        provider_alias="configured-provider",
        independence_group="different-independence",
        native_model_id="configured-model",
    )
    result = ProviderGateway(registry).invoke(
        _request(tmp_path), selected_target=selected
    )
    assert result.outcome is NormalizedOutcome.NEEDS_HUMAN
    assert result.failure_reason == "configured_identity_mismatch"
    assert result.audit.provider_org == "different-independence"
    assert adapter.calls == 0


def test_timeout_and_cancel_flags_cannot_disagree_with_closed_status():
    with pytest.raises(ValueError, match="timed_out"):
        RawAdapterOutcome(
            AdapterStatus.PROCESS_FAILED, STARTED, COMPLETED, timed_out=True
        )
    with pytest.raises(ValueError, match="cancelled"):
        RawAdapterOutcome(
            AdapterStatus.CANCELLED, STARTED, COMPLETED, cancelled=False
        )
