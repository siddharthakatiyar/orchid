"""Restartable deterministic autonomous control-plane supervisor."""

from .context import ContextBuildError, ContextBuilder
from .configured_execution import (
    ConfiguredExecutionError,
    ConfiguredExecutionService,
    ConfiguredInvocationResult,
    LIFECYCLE_LOGICAL_ROLE,
    PreparedInvocation,
    selected_target_from_snapshot,
)
from .supervisor import (
    SupervisorAlreadyRunning,
    SupervisorCrash,
    SupervisorOutcome,
    TruthSliceSupervisor,
)

__all__ = [
    "ContextBuildError",
    "ContextBuilder",
    "ConfiguredExecutionError",
    "ConfiguredExecutionService",
    "ConfiguredInvocationResult",
    "LIFECYCLE_LOGICAL_ROLE",
    "PreparedInvocation",
    "SupervisorAlreadyRunning",
    "SupervisorCrash",
    "SupervisorOutcome",
    "TruthSliceSupervisor",
    "selected_target_from_snapshot",
]
