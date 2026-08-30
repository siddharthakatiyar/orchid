"""Single in-process provider-neutral invocation boundary."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from contracts import (
    AdapterIdentity,
    AuditMetadata,
    CancellationToken,
    NormalizedOutcome,
    ProviderExecutionResult,
    ProviderRequest,
    validate_worker_output,
)
from .registry import ProviderRegistry


def _finished(audit: AuditMetadata) -> AuditMetadata:
    return replace(audit, finished_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))


class ProviderGateway:
    """Routes requests without exposing provider-specific behavior to callers.

    Cancellation is cooperative: on deadline expiry the gateway signals the adapter's token and
    returns TIMEOUT. Adapters must stop promptly and must not mutate after observing cancellation.
    This is intentionally a P0 contract, not process-group supervision.
    """

    def __init__(self, registry: ProviderRegistry) -> None:
        self._registry = registry

    def identity(self, provider_name: str) -> AdapterIdentity | None:
        """Return configured control-plane identity without invoking a provider."""

        adapter = self._registry.get(provider_name)
        return adapter.identity() if adapter is not None else None

    def invoke(self, request: ProviderRequest, cancellation: CancellationToken | None = None) -> ProviderExecutionResult:
        adapter = self._registry.get(request.provider_name)
        if adapter is None:
            audit = AuditMetadata(request.invocation_id, request.worker.execution_id, request.provider_name,
                                  "unconfigured", "unconfigured", request.model_class, "none")
            return ProviderExecutionResult(NormalizedOutcome.NEEDS_HUMAN, _finished(audit),
                                           failure_reason="provider_not_registered")
        identity = adapter.identity()
        audit = AuditMetadata.for_request(request, identity)
        if request.model_class not in identity.qualified_model_classes:
            return ProviderExecutionResult(NormalizedOutcome.NEEDS_HUMAN, _finished(audit),
                                           failure_reason="model_class_not_qualified")
        preflight = adapter.preflight()
        if preflight.status != "ready":
            return ProviderExecutionResult(NormalizedOutcome.NEEDS_HUMAN, _finished(audit),
                                           failure_reason=preflight.reason_code or preflight.status)
        token = cancellation or CancellationToken()
        if token.cancelled:
            return ProviderExecutionResult(NormalizedOutcome.CANCELLED, _finished(audit), failure_reason="cancelled")
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="orchid-provider")
        future = executor.submit(adapter.invoke, request, token)
        try:
            raw = future.result(timeout=request.worker.timeout_seconds)
        except FutureTimeout:
            token.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
            return ProviderExecutionResult(NormalizedOutcome.TIMEOUT, _finished(audit), failure_reason="timeout")
        except Exception as exc:  # Providers cannot leak native errors into task contracts.
            executor.shutdown(wait=True, cancel_futures=True)
            return ProviderExecutionResult(NormalizedOutcome.FAILED, _finished(audit), failure_reason=f"adapter_error:{type(exc).__name__}")
        executor.shutdown(wait=True, cancel_futures=True)
        if raw.outcome is not NormalizedOutcome.SUCCESS:
            return replace(raw, audit=_finished(raw.audit))
        try:
            output = raw.worker_output
            if output is None:
                import json
                output = validate_worker_output(json.loads(Path(request.output_path).read_text(encoding="utf-8")), request)
            else:
                output = validate_worker_output(output.to_dict(), request)
        except Exception as exc:
            return ProviderExecutionResult(NormalizedOutcome.INVALID_OUTPUT, _finished(audit),
                                           failure_reason=f"invalid_worker_output:{type(exc).__name__}", exit_code=raw.exit_code,
                                           stdout_path=raw.stdout_path, stderr_path=raw.stderr_path, usage=raw.usage)
        return replace(raw, audit=_finished(raw.audit), worker_output=output)
