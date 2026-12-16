"""Provider-neutral contracts shared by the gateway and future adapters."""

from .limits import LimitKind, LimitSignal, parse_limit_message, signal_from_fields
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
from .task import (
    path_matches,
    stored_task_branch,
    submission_branch,
    validate_task_contract,
    validate_task_repository,
)

__all__ = [
    "LimitKind",
    "LimitSignal",
    "parse_limit_message",
    "signal_from_fields",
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
    "stored_task_branch",
    "submission_branch",
    "validate_task_contract",
    "validate_task_repository",
]
