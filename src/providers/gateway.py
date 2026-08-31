"""Single in-process provider-neutral invocation boundary."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from contracts import (
    AdapterIdentity,
    AuditMetadata,
    CancellationToken,
    NormalizedOutcome,
    ProviderExecutionResult,
    ProviderRequest,
    ProviderUsage,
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

    def invoke(
        self,
        request: ProviderRequest,
        cancellation: CancellationToken | None = None,
        *,
        child_environment: Mapping[str, str] | None = None,
    ) -> ProviderExecutionResult:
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
        if request.model_class not in identity.model_by_class:
            return ProviderExecutionResult(NormalizedOutcome.NEEDS_HUMAN, _finished(audit),
                                           failure_reason="model_class_not_configured")
        preflight = adapter.preflight()
        if preflight.status != "ready":
            return ProviderExecutionResult(NormalizedOutcome.NEEDS_HUMAN, _finished(audit),
                                           failure_reason=preflight.reason_code or preflight.status)
        token = cancellation or CancellationToken()
        if token.cancelled:
            return ProviderExecutionResult(NormalizedOutcome.CANCELLED, _finished(audit), failure_reason="cancelled")
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="orchid-provider")
        if child_environment is None:
            future = executor.submit(adapter.invoke, request, token)
        else:
            explicit_invoke = getattr(adapter, "invoke_with_environment", None)
            if explicit_invoke is None:
                executor.shutdown(wait=False, cancel_futures=True)
                return ProviderExecutionResult(
                    NormalizedOutcome.NEEDS_HUMAN,
                    _finished(audit),
                    failure_reason="explicit_environment_unsupported",
                )
            future = executor.submit(
                explicit_invoke, request, token, dict(child_environment)
            )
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
        if not isinstance(raw, ProviderExecutionResult) or not isinstance(raw.outcome, NormalizedOutcome):
            return ProviderExecutionResult(
                NormalizedOutcome.INVALID_OUTPUT,
                _finished(audit),
                failure_reason="invalid_provider_result",
            )
        if not isinstance(raw.usage, ProviderUsage):
            return ProviderExecutionResult(
                NormalizedOutcome.INVALID_OUTPUT,
                _finished(audit),
                failure_reason="invalid_provider_usage",
            )
        for output_path in (raw.stdout_path, raw.stderr_path):
            if output_path is not None and not Path(output_path).is_file():
                return ProviderExecutionResult(
                    NormalizedOutcome.INVALID_OUTPUT,
                    _finished(audit),
                    failure_reason="invalid_provider_artifact_path",
                )
        # Provider/model identity is control-plane configuration. Never accept
        # adapter-returned audit identity as authority: doing so lets a review
        # adapter forge organizational independence.
        raw = replace(raw, audit=_finished(audit))
        if raw.outcome is not NormalizedOutcome.SUCCESS:
            return replace(raw, worker_output=None)
        if raw.exit_code is not None and raw.exit_code != 0:
            return ProviderExecutionResult(
                NormalizedOutcome.INVALID_OUTPUT,
                raw.audit,
                failure_reason="success_with_nonzero_exit",
                exit_code=raw.exit_code,
                stdout_path=raw.stdout_path,
                stderr_path=raw.stderr_path,
                usage=raw.usage,
            )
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
        if output.status != "completed":
            return replace(
                raw,
                outcome=NormalizedOutcome.FAILED,
                worker_output=output,
                failure_reason=f"worker_{output.status}",
            )
        return replace(raw, worker_output=output)
