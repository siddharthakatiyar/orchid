"""Single in-process provider-neutral invocation and classification boundary."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from contracts import (
    AdapterIdentity,
    AuditMetadata,
    CancellationToken,
    NormalizedOutcome,
    ProviderExecutionResult,
    ProviderRequest,
    validate_worker_output,
)

from .outcome import (
    AdapterStatus,
    OutcomeClassificationContext,
    RawAdapterOutcome,
    classify_adapter_outcome,
)
from .registry import ProviderRegistry


_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,95}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _finished(audit: AuditMetadata) -> AuditMetadata:
    return replace(audit, finished_at=_now())


def _selected_matches_identity(selected: Any, identity: AdapterIdentity) -> bool:
    return (
        getattr(selected, "provider_alias", None) == identity.provider
        and getattr(selected, "independence_group", None) == identity.provider_org
        and getattr(selected, "native_model_id", None)
        in identity.model_by_class.values()
    )


def _safe_preflight_reason(reason: str | None) -> str:
    return (
        reason
        if reason is not None and _SAFE_CODE.fullmatch(reason)
        else "provider_preflight_failed"
    )


def _timed_out_outcome(adapter: Any, future: Any, started_at: str) -> RawAdapterOutcome:
    """The outcome of an invocation the gateway gave up on.

    A process adapter's child is stopped by its own cancellation handling, so this is a plain timeout (unchanged). An
    adapter whose work runs remotely (it declares ``remote_stop_grace_seconds``, e.g. the T3 engine) is given that long
    after cancellation to interrupt the remote run and confirm it stopped; unless it reports a stopped outcome in time,
    the result is ``UNCERTAIN``, never a clean timeout a retry would run beside.
    """

    timed_out = RawAdapterOutcome(
        AdapterStatus.TIMED_OUT, started_at, _now(), timed_out=True, safe_error_code="timeout"
    )
    grace = getattr(adapter, "remote_stop_grace_seconds", None)
    if not isinstance(grace, (int, float)) or isinstance(grace, bool) or grace <= 0:
        return timed_out
    try:
        late = future.result(timeout=float(grace))
    except Exception:
        late = None
    if isinstance(late, RawAdapterOutcome) and late.adapter_status is not AdapterStatus.UNCERTAIN:
        return timed_out
    return RawAdapterOutcome(
        AdapterStatus.UNCERTAIN, started_at, _now(), safe_error_code="remote_stop_unconfirmed"
    )


class ProviderGateway:
    """Invoke raw adapter behavior and return the frozen normalized result.

    Configured selected identity is authoritative. Cancellation remains cooperative at this
    boundary; process-backed adapters additionally own process-group termination through the
    generic process runner.
    """

    def __init__(self, registry: ProviderRegistry) -> None:
        self._registry = registry

    def billing_mode(self, provider_name: str) -> str:
        """Read the registered adapter's route before launch. A missing report is never billing evidence."""
        from .mock import DeterministicMockProvider
        adapter = self._registry.get(provider_name)
        if isinstance(adapter, DeterministicMockProvider):
            return "offline"
        mode = getattr(getattr(adapter, "selected_target", None), "billing_mode", None)
        return str(getattr(mode, "value", mode) or "unknown")

    def approved_estimate(self, provider_name: str, store: Any, project_id: str) -> float | None:
        from policy import gate
        from .t3_adapter import T3ThreadAdapter

        adapter = self._registry.get(provider_name)
        if not isinstance(adapter, T3ThreadAdapter) or adapter._dispatch_guard is None:
            return None
        target = adapter.selected_target
        if target.billing_mode != "api" or not target.allow_estimated_spend or target.provider_alias != provider_name:
            return None
        call = gate.provider_call_request(target)
        result = gate.authorize(store, project_id, call, per_call_grant=False)
        return call.estimated_usd if result.source == gate.STANDING_POLICY else None

    def identity(self, provider_name: str) -> AdapterIdentity | None:
        """Return the registered identity without invoking or preflighting a provider."""

        adapter = self._registry.get(provider_name)
        return adapter.identity() if adapter is not None else None

    def qualify_proposal(self, request, profile, *, selected_target):
        """Read-only prepared-request decision: no reservation, executor or process."""
        from supervisor.configured_execution import selected_target_from_snapshot
        from .base import PreflightResult
        try:
            request.verify()
            expected = selected_target_from_snapshot(request.snapshot)
            adapter = self._registry.get(expected.provider_alias)
            if (selected_target != expected or adapter is None
                    or getattr(adapter, 'selected_target', None) != expected
                    or not _selected_matches_identity(expected, adapter.identity())):
                return PreflightResult('misconfigured', 'proposal_selected_identity_mismatch')
            base = adapter.preflight()
            return adapter.qualify_proposal(request, profile) if base.status == 'ready' else base
        except Exception:
            return PreflightResult('misconfigured', 'proposal_request_invalid')

    def invoke_proposal(self, request, cancellation=None, *, selected_target, child_environment):
        """Internal proposal result only; never normalize into completed WorkerOutput."""
        from supervisor.configured_execution import selected_target_from_snapshot
        from .proposal import ProposalExecutionResult
        def failure(status, code, diagnostics=None):
            return ProposalExecutionResult(RawAdapterOutcome(
                status, _now(), _now(), safe_error_code=code,
                timed_out=status is AdapterStatus.TIMED_OUT,
                cancelled=status is AdapterStatus.CANCELLED, **(diagnostics or {})))
        try:
            request.verify()
            expected = selected_target_from_snapshot(request.snapshot)
            adapter = self._registry.get(expected.provider_alias)
            if (selected_target != expected or adapter is None
                    or getattr(adapter, "selected_target", None) != expected
                    or not _selected_matches_identity(expected, adapter.identity())):
                return failure(AdapterStatus.MISCONFIGURED, "proposal_selected_identity_mismatch")
            invoke = getattr(adapter, "invoke_proposal", None)
            if invoke is None:
                return failure(AdapterStatus.MISCONFIGURED, "proposal_operation_unsupported")
        except Exception:
            return failure(AdapterStatus.MISCONFIGURED, "proposal_request_invalid")
        token = cancellation or CancellationToken()
        if token.cancelled:
            return failure(AdapterStatus.CANCELLED, "proposal_cancelled")
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="orchid-proposal")
        future = executor.submit(invoke, request, token, dict(child_environment))
        try:
            result = future.result(timeout=expected.timeout_seconds)
        except FutureTimeout:
            token.cancel()
            diagnostics = {}
            if getattr(getattr(adapter, 'process_runner', None), 'managed_required', False):
                # Reject durably before allowing a late adapter return. Give the
                # exact owned job its bounded teardown interval; no redispatch.
                request.inputs.persist(request.source.operation_id, 'proposal-rejection', {
                    'status': AdapterStatus.TIMED_OUT.value, 'reason': 'proposal_gateway_timeout',
                    'snapshot_id': request.snapshot.snapshot_id, 'source_sha256': request.source.sha256})
                try:
                    future.result(timeout=35)
                except FutureTimeout:
                    executor.shutdown(wait=False, cancel_futures=True)
                    return failure(AdapterStatus.UNCERTAIN, 'proposal_managed_cleanup_uncertain')
                except Exception:
                    pass
                # The future has stopped. Recover only independently bound
                # diagnostics, never a late proposal, usage claim or success.
                diagnostic_reader = getattr(adapter, 'proposal_failure_diagnostics', None)
                if diagnostic_reader is not None:
                    try:
                        observed = diagnostic_reader(request)
                        diagnostics = {key: observed[key] for key in
                            ('native_session_id', 'diagnostic_artifact') if key in observed}
                    except Exception:
                        pass
            executor.shutdown(wait=False, cancel_futures=True)
            return failure(AdapterStatus.TIMED_OUT, "proposal_gateway_timeout", diagnostics)
        except Exception:
            executor.shutdown(wait=True, cancel_futures=True)
            return failure(AdapterStatus.UNCERTAIN, "proposal_adapter_error")
        executor.shutdown(wait=True, cancel_futures=True)
        if not isinstance(result, ProposalExecutionResult):
            return failure(AdapterStatus.INVALID_OUTPUT, "proposal_adapter_result_invalid")
        return result

    def invoke(
        self,
        request: ProviderRequest,
        cancellation: CancellationToken | None = None,
        *,
        selected_target: Any | None = None,
        child_environment: Mapping[str, str] | None = None,
    ) -> ProviderExecutionResult:
        adapter = self._registry.get(request.provider_name)
        if adapter is None:
            audit = AuditMetadata(
                request.invocation_id,
                request.worker.execution_id,
                request.provider_name,
                "unconfigured",
                "unconfigured",
                request.model_class,
                "none",
            )
            return ProviderExecutionResult(
                NormalizedOutcome.NEEDS_HUMAN,
                _finished(audit),
                failure_reason="provider_not_registered",
            )
        try:
            identity = adapter.identity()
        except Exception:
            identity = None
        if not isinstance(identity, AdapterIdentity):
            audit = AuditMetadata(
                request.invocation_id,
                request.worker.execution_id,
                request.provider_name,
                "unconfigured",
                "unconfigured",
                request.model_class,
                "none",
            )
            return ProviderExecutionResult(
                NormalizedOutcome.NEEDS_HUMAN,
                _finished(audit),
                failure_reason="invalid_adapter_identity",
            )
        configured_target = selected_target or identity
        if selected_target is not None and (
            request.provider_name != getattr(selected_target, "provider_alias", None)
            or not _selected_matches_identity(selected_target, identity)
        ):
            context = OutcomeClassificationContext(request, identity.adapter_version)
            raw = RawAdapterOutcome(
                AdapterStatus.MISCONFIGURED,
                _now(),
                _now(),
                safe_error_code="configured_identity_mismatch",
            )
            return classify_adapter_outcome(raw, configured_target, context)
        if request.provider_name != identity.provider:
            audit = AuditMetadata.for_request(request, identity)
            return ProviderExecutionResult(
                NormalizedOutcome.NEEDS_HUMAN,
                _finished(audit),
                failure_reason="configured_identity_mismatch",
            )
        if request.model_class not in identity.qualified_model_classes:
            audit = AuditMetadata.for_request(request, identity)
            return ProviderExecutionResult(
                NormalizedOutcome.NEEDS_HUMAN,
                _finished(audit),
                failure_reason="model_class_not_qualified",
            )
        if request.model_class not in identity.model_by_class:
            audit = AuditMetadata.for_request(request, identity)
            return ProviderExecutionResult(
                NormalizedOutcome.NEEDS_HUMAN,
                _finished(audit),
                failure_reason="model_class_not_configured",
            )

        context = OutcomeClassificationContext(request, identity.adapter_version)
        try:
            request_preflight = getattr(adapter, "preflight_for_request", None)
            preflight = (
                request_preflight(request)
                if request_preflight is not None
                else adapter.preflight()
            )
        except Exception:
            raw = RawAdapterOutcome(
                AdapterStatus.MISCONFIGURED,
                _now(),
                _now(),
                safe_error_code="provider_preflight_error",
            )
            return classify_adapter_outcome(raw, configured_target, context)
        if preflight.status != "ready":
            raw_status = (
                AdapterStatus.CAPACITY_EXHAUSTED
                if preflight.status == "capacity_exhausted"
                else AdapterStatus.MISCONFIGURED
            )
            raw = RawAdapterOutcome(
                raw_status,
                _now(),
                _now(),
                safe_error_code=_safe_preflight_reason(
                    preflight.reason_code or preflight.status
                ),
            )
            return classify_adapter_outcome(raw, configured_target, context)

        token = cancellation or CancellationToken()
        if token.cancelled:
            raw = RawAdapterOutcome(
                AdapterStatus.CANCELLED,
                _now(),
                _now(),
                cancelled=True,
                safe_error_code="cancelled",
            )
            return classify_adapter_outcome(raw, configured_target, context)

        executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="orchid-provider"
        )
        invocation_started_at = _now()
        if child_environment is None:
            invoke_raw = getattr(adapter, "invoke_raw", None)
            if invoke_raw is None:
                executor.shutdown(wait=False, cancel_futures=True)
                raw = RawAdapterOutcome(
                    AdapterStatus.MISCONFIGURED,
                    invocation_started_at,
                    _now(),
                    safe_error_code="raw_invocation_unsupported",
                )
                return classify_adapter_outcome(raw, configured_target, context)
            future = executor.submit(invoke_raw, request, token)
        else:
            explicit_invoke = getattr(adapter, "invoke_raw_with_environment", None)
            if explicit_invoke is None:
                executor.shutdown(wait=False, cancel_futures=True)
                raw = RawAdapterOutcome(
                    AdapterStatus.MISCONFIGURED,
                    _now(),
                    _now(),
                    safe_error_code="explicit_environment_unsupported",
                )
                return classify_adapter_outcome(raw, configured_target, context)
            future = executor.submit(
                explicit_invoke, request, token, dict(child_environment)
            )
        try:
            raw = future.result(timeout=request.worker.timeout_seconds)
        except FutureTimeout:
            token.cancel()
            raw = _timed_out_outcome(adapter, future, invocation_started_at)
            executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            executor.shutdown(wait=True, cancel_futures=True)
            raw = RawAdapterOutcome(
                AdapterStatus.UNCERTAIN,
                _now(),
                _now(),
                safe_error_code="adapter_invocation_error",
            )
        else:
            executor.shutdown(wait=True, cancel_futures=True)
        if not isinstance(raw, RawAdapterOutcome):
            raw = RawAdapterOutcome(
                AdapterStatus.INVALID_OUTPUT,
                _now(),
                _now(),
                safe_error_code="invalid_adapter_result",
            )

        artifacts = (
            raw.stdout_artifact,
            raw.stderr_artifact,
            raw.structured_output_artifact,
            raw.diagnostic_artifact,
        )
        if any(
            artifact is not None and not artifact.path.is_file()
            for artifact in artifacts
        ):
            raw = RawAdapterOutcome(
                AdapterStatus.INVALID_OUTPUT,
                raw.started_at,
                raw.completed_at,
                exit_code=raw.exit_code,
                safe_error_code="invalid_provider_artifact_path",
            )
        result = classify_adapter_outcome(raw, configured_target, context)

        configured_provider = (
            configured_target.provider
            if isinstance(configured_target, AdapterIdentity)
            else configured_target.provider_alias
        )
        configured_org = (
            configured_target.provider_org
            if isinstance(configured_target, AdapterIdentity)
            else configured_target.independence_group
        )
        configured_model = (
            configured_target.model_by_class.get(request.model_class)
            if isinstance(configured_target, AdapterIdentity)
            else configured_target.native_model_id
        )
        if (
            result.audit.provider != configured_provider
            or result.audit.provider_org != configured_org
            or result.audit.model != configured_model
        ):
            configured_audit = replace(
                result.audit,
                provider=configured_provider,
                provider_org=configured_org,
                model=configured_model or request.model_class,
            )
            return ProviderExecutionResult(
                NormalizedOutcome.NEEDS_HUMAN,
                configured_audit,
                failure_reason="configured_identity_mismatch",
                exit_code=result.exit_code,
                stdout_path=result.stdout_path,
                stderr_path=result.stderr_path,
                usage=result.usage,
            )
        if result.outcome is not NormalizedOutcome.SUCCESS:
            return replace(result, worker_output=None)

        if (
            raw.structured_output_artifact is not None
            and raw.structured_output_artifact.path.resolve()
            != Path(request.output_path).resolve()
        ):
            return replace(
                result,
                outcome=NormalizedOutcome.INVALID_OUTPUT,
                failure_reason="structured_output_path_mismatch",
            )
        try:
            output = validate_worker_output(
                json.loads(Path(request.output_path).read_text(encoding="utf-8")),
                request,
            )
        except Exception:
            return replace(
                result,
                outcome=NormalizedOutcome.INVALID_OUTPUT,
                worker_output=None,
                failure_reason="invalid_worker_output",
            )
        if output.status != "completed":
            return replace(
                result,
                outcome=NormalizedOutcome.FAILED,
                worker_output=output,
                failure_reason=f"worker_{output.status}",
            )
        return replace(result, worker_output=output)
