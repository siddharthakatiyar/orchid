"""Provider-neutral contracts shared by the gateway and future adapters."""

from .worker import (
    CONTRACT_VERSION,
    AdapterIdentity,
    AuditMetadata,
    CancellationToken,
    ContractValidationError,
    NormalizedOutcome,
    ProviderExecutionResult,
    ProviderRequest,
    ProviderUsage,
    WorkerInput,
    WorkerOutput,
    validate_worker_output,
)

__all__ = [
    "CONTRACT_VERSION",
    "AdapterIdentity",
    "AuditMetadata",
    "CancellationToken",
    "ContractValidationError",
    "NormalizedOutcome",
    "ProviderExecutionResult",
    "ProviderRequest",
    "ProviderUsage",
    "WorkerInput",
    "WorkerOutput",
    "validate_worker_output",
]
