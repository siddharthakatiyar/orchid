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
from .task import path_matches, validate_task_contract, validate_task_repository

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
    "path_matches",
    "validate_task_contract",
    "validate_task_repository",
]
