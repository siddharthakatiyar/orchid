"""Narrow bridge from lifecycle intent to immutable configured provider execution."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any

from config import (
    AdapterCapabilityView,
    AvailabilityView,
    ContributorIdentity,
    ExecutionConfigurationSnapshot,
    ExecutionRoutingRequest,
    LifecycleRole,
    PriorFailure,
    ResolvedControlPlaneConfig,
    RetryContext,
    RouteExhaustedDecision,
    SelectedExecutionTarget,
    attach_execution_snapshot_to_metadata,
    build_execution_snapshot,
    contributor_identity_from_snapshot,
    load_persisted_execution_snapshot,
    persist_execution_snapshot,
    read_execution_snapshot_metadata,
    resolve_execution_target,
    snapshot_to_primitive,
    verify_execution_snapshot,
)
from config.schema import (
    BillingMode,
    CandidateEvaluation,
    CandidateEvaluationOutcome,
    CapacityShadowCost,
    Capability,
    EngineKind,
    LogicalRole,
    ProviderFamily,
    RoutingReasonCode,
    ShadowCostBasis,
    TaskRisk,
)
from contracts import (
    CancellationToken,
    ProviderExecutionResult,
    ProviderRequest,
    WorkerInput,
)
from execution.environment import CredentialSource, build_child_environment
from providers import (
    ConfiguredMockComposition,
    invoke_selected_target,
    provider_request_for_selected_target,
)
from state import StateStore


class ConfiguredExecutionError(RuntimeError):
    """Stable failure at the supervisor/configuration execution boundary."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


LIFECYCLE_LOGICAL_ROLE = MappingProxyType(
    {
        LifecycleRole.IMPLEMENT: LogicalRole.IMPLEMENTATION_WORKER,
        LifecycleRole.REVISE: LogicalRole.IMPLEMENTATION_WORKER,
        LifecycleRole.REVIEW: LogicalRole.STANDARD_REVIEWER,
    }
)


@dataclass(frozen=True)
class PreparedInvocation:
    routing_request: ExecutionRoutingRequest
    selected_target: SelectedExecutionTarget
    snapshot: ExecutionConfigurationSnapshot
    snapshot_artifact: Mapping[str, Any]
    invocation_bridge: ConfiguredMockComposition
    effective_timeout: float
    invocation_id: str
    child_environment: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "snapshot_artifact", MappingProxyType(dict(self.snapshot_artifact))
        )
        # Credential values are intentionally memory-only and omitted from repr/serialization.
        object.__setattr__(
            self, "child_environment", MappingProxyType(dict(self.child_environment))
        )

    def __repr__(self) -> str:
        return (
            "PreparedInvocation("
            f"execution_id={self.routing_request.execution_id!r}, "
            f"invocation_id={self.invocation_id!r}, "
            f"snapshot_id={self.snapshot.snapshot_id!r}, "
            f"candidate={self.selected_target.candidate_alias!r})"
        )


@dataclass(frozen=True)
class ConfiguredInvocationResult:
    provider_request: ProviderRequest
    provider_result: ProviderExecutionResult


PreparationResult = PreparedInvocation | RouteExhaustedDecision
_INVOCATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _created_at(clock: Callable[[], datetime | str]) -> str:
    value = clock()
    if isinstance(value, str):
        return value
    if value.tzinfo is None:
        raise ConfiguredExecutionError("EXECUTION_CLOCK_NAIVE", "clock must be timezone-aware")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def selected_target_from_snapshot(
    snapshot: ExecutionConfigurationSnapshot | Mapping[str, Any],
) -> SelectedExecutionTarget:
    """Rebuild selected facts only from a verified snapshot, never current catalogs."""

    verified = verify_execution_snapshot(snapshot)
    selection = verified.selection
    evaluations = tuple(
        CandidateEvaluation(
            candidate_alias=str(item["candidate_alias"]),
            candidate_index=int(item["candidate_index"]),
            outcome=CandidateEvaluationOutcome(str(item["outcome"])),
            reason_codes=tuple(
                RoutingReasonCode(str(reason)) for reason in item["reason_codes"]
            ),
            retry_at=tuple(str(value) for value in item.get("retry_at", ())),
        )
        for item in verified.candidate_evaluation
    )
    raw_shadow = selection["subscription_capacity_shadow_cost"]
    shadow = (
        None
        if raw_shadow is None
        else CapacityShadowCost(
            basis=ShadowCostBasis(str(raw_shadow["basis"])),
            amount_usd=float(raw_shadow["amount_usd"]),
        )
    )
    return SelectedExecutionTarget(
        logical_role=LogicalRole(verified.logical_role),
        candidate_alias=str(selection["candidate_alias"]),
        candidate_index=int(selection["candidate_index"]),
        engine_alias=str(selection["engine_alias"]),
        engine_kind=EngineKind(str(selection["engine_kind"])),
        adapter_alias=str(selection["adapter_alias"]),
        provider_alias=str(selection["provider_alias"]),
        provider_family=ProviderFamily(str(selection["provider_family"])),
        independence_group=str(selection["independence_group"]),
        model_alias=str(selection["model_alias"]),
        native_model_id=str(selection["native_model_id"]),
        billing_mode=BillingMode(str(selection["billing_mode"])),
        timeout_seconds=float(selection["timeout_seconds"]),
        credential_env_refs=tuple(str(value) for value in selection["credential_env_refs"]),
        subscription_capacity_shadow_cost=shadow,
        effective_required_capabilities=frozenset(
            Capability(str(value))
            for value in selection["effective_required_capabilities"]
        ),
        risk=TaskRisk(verified.risk),
        candidate_evaluation=evaluations,
    )


class ConfiguredExecutionService:
    """Resolve, durably prepare, invoke, and verify configured execution facts."""

    def __init__(
        self,
        *,
        resolved: ResolvedControlPlaneConfig,
        availability: AvailabilityView,
        adapter_capabilities: AdapterCapabilityView,
        composition: ConfiguredMockComposition,
        store: StateStore,
        clock: Callable[[], datetime | str],
        invocation_id_generator: Callable[[str], str],
        credential_source: CredentialSource,
        process_environment: Mapping[str, str],
    ) -> None:
        self.resolved = resolved
        self.availability = availability
        self.adapter_capabilities = adapter_capabilities
        self.composition = composition
        self.store = store
        self._clock = clock
        self._invocation_id_generator = invocation_id_generator
        self._credential_source = credential_source
        self._process_environment = MappingProxyType(dict(process_environment))
        # Optional live overlay (see supervisor.provider_wait); None keeps ``availability`` as is.
        self.availability_overlay: Callable[[AvailabilityView], AvailabilityView] | None = None

    @property
    def runtime_limits(self) -> Any:
        return self.resolved.config.runtime.limits

    def routing_request(
        self,
        *,
        execution_id: str,
        project_id: str,
        lifecycle_role: LifecycleRole | str,
        risk: TaskRisk | str,
        required_capabilities: Sequence[Capability] = (),
        contributors: Sequence[ContributorIdentity] = (),
        prior_failures: Sequence[PriorFailure] = (),
        escalation_authorized: bool = False,
        retry_context: RetryContext | None = None,
    ) -> ExecutionRoutingRequest:
        lifecycle = (
            lifecycle_role
            if isinstance(lifecycle_role, LifecycleRole)
            else LifecycleRole(lifecycle_role)
        )
        return ExecutionRoutingRequest(
            routing_request_version=1,
            execution_id=execution_id,
            project_id=project_id,
            logical_role=LIFECYCLE_LOGICAL_ROLE[lifecycle],
            lifecycle_role=lifecycle,
            risk=risk if isinstance(risk, TaskRisk) else TaskRisk(risk),
            required_capabilities=frozenset(required_capabilities),
            contributors=tuple(contributors),
            prior_failures=tuple(prior_failures),
            escalation_authorized=escalation_authorized,
            retry_context=retry_context or RetryContext({}, 0, 0),
        )

    def prepare_invocation(
        self,
        *,
        task_id: str,
        routing_request: ExecutionRoutingRequest,
        execution_local_environment: Mapping[str, str] | None = None,
    ) -> PreparationResult:
        availability = (
            self.availability_overlay(self.availability)
            if self.availability_overlay is not None
            else self.availability
        )
        selected = resolve_execution_target(
            self.resolved.config,
            routing_request,
            availability,
            self.adapter_capabilities,
        )
        if isinstance(selected, RouteExhaustedDecision):
            return selected
        invocation_id = self._invocation_id_generator(routing_request.execution_id)
        if _INVOCATION_ID.fullmatch(invocation_id) is None:
            raise ConfiguredExecutionError(
                "EXECUTION_INVOCATION_ID_INVALID",
                "invocation ID generator returned an unsafe identity",
            )
        engine = self.resolved.config.engines[selected.engine_alias]
        child_environment = build_child_environment(
            ambient_environment=self._process_environment,
            inherit_allowlist=engine.environment.inherit_allowlist,
            credential_env_refs=selected.credential_env_refs,
            credential_source=self._credential_source,
            execution_local=execution_local_environment,
        )
        snapshot = verify_execution_snapshot(
            build_execution_snapshot(
                self.resolved,
                routing_request,
                selected,
                availability,
                invocation_id=invocation_id,
                created_at=_created_at(self._clock),
            )
        )
        artifact = persist_execution_snapshot(
            self.store, task_id=task_id, snapshot=snapshot
        )
        # Re-read persisted bytes before exposing an invocable preparation.
        persisted = load_persisted_execution_snapshot(self.store, snapshot.snapshot_id)
        if snapshot_to_primitive(persisted) != snapshot_to_primitive(snapshot):
            raise ConfiguredExecutionError(
                "EXECUTION_SNAPSHOT_PERSISTENCE_MISMATCH",
                "persisted snapshot differs from prepared facts",
            )
        invocation_environment = {
            **child_environment,
            "ORCHID_SELECTED_SNAPSHOT_ID": persisted.snapshot_id,
        }
        return PreparedInvocation(
            routing_request=routing_request,
            selected_target=selected,
            snapshot=persisted,
            snapshot_artifact=artifact,
            invocation_bridge=self.composition,
            effective_timeout=selected.timeout_seconds,
            invocation_id=invocation_id,
            child_environment=invocation_environment,
        )

    def invoke_prepared(
        self,
        prepared: PreparedInvocation,
        worker_input: WorkerInput,
        *,
        output_path: str | Path | None = None,
        cancellation: CancellationToken | None = None,
    ) -> ConfiguredInvocationResult:
        persisted = self.load_verified_snapshot(prepared.snapshot.snapshot_id)
        if snapshot_to_primitive(persisted) != snapshot_to_primitive(prepared.snapshot):
            raise ConfiguredExecutionError(
                "EXECUTION_PREPARED_SNAPSHOT_CHANGED",
                "prepared snapshot is no longer the persisted invocation fact",
            )
        request = provider_request_for_selected_target(
            prepared.invocation_bridge,
            prepared.selected_target,
            worker_input,
            invocation_id=prepared.invocation_id,
            output_path=output_path,
        )
        result = invoke_selected_target(
            prepared.invocation_bridge,
            prepared.selected_target,
            worker_input,
            cancellation,
            invocation_id=prepared.invocation_id,
            output_path=output_path,
            child_environment=prepared.child_environment,
        )
        return ConfiguredInvocationResult(request, result)

    def prepare_and_invoke(
        self,
        *,
        task_id: str,
        routing_request: ExecutionRoutingRequest,
        worker_input: WorkerInput,
        output_path: str | Path | None = None,
        cancellation: CancellationToken | None = None,
        execution_local_environment: Mapping[str, str] | None = None,
    ) -> ConfiguredInvocationResult | RouteExhaustedDecision:
        prepared = self.prepare_invocation(
            task_id=task_id,
            routing_request=routing_request,
            execution_local_environment=execution_local_environment,
        )
        if isinstance(prepared, RouteExhaustedDecision):
            return prepared
        return self.invoke_prepared(
            prepared,
            worker_input,
            output_path=output_path,
            cancellation=cancellation,
        )

    def load_verified_snapshot(self, snapshot_id: str) -> ExecutionConfigurationSnapshot:
        return load_persisted_execution_snapshot(self.store, snapshot_id)

    def contributor_from_execution(
        self, execution: Mapping[str, Any]
    ) -> ContributorIdentity:
        read = read_execution_snapshot_metadata(execution.get("metadata"))
        if read.snapshot is None:
            raise ConfiguredExecutionError(
                "EXECUTION_LEGACY_UNRESOLVED",
                "execution has no authoritative configuration snapshot",
            )
        reference = execution["metadata"].get("configuration_snapshot_artifact")
        if not isinstance(reference, Mapping) or reference.get("id") != read.snapshot.snapshot_id:
            raise ConfiguredExecutionError(
                "EXECUTION_SNAPSHOT_REFERENCE_INVALID",
                "execution snapshot artifact reference is missing or inconsistent",
            )
        persisted = self.load_verified_snapshot(read.snapshot.snapshot_id)
        if snapshot_to_primitive(persisted) != snapshot_to_primitive(read.snapshot):
            raise ConfiguredExecutionError(
                "EXECUTION_SNAPSHOT_METADATA_MISMATCH",
                "execution metadata and persisted snapshot differ",
            )
        return contributor_identity_from_snapshot(persisted)

    def attach_prepared_snapshot(
        self, execution_record_id: str, prepared: PreparedInvocation
    ) -> dict[str, Any]:
        return self.attach_verified_snapshot(
            execution_record_id, prepared.snapshot, prepared.snapshot_artifact
        )

    def attach_verified_snapshot(
        self,
        execution_record_id: str,
        snapshot: ExecutionConfigurationSnapshot | Mapping[str, Any],
        artifact: Mapping[str, Any],
    ) -> dict[str, Any]:
        return attach_execution_snapshot_to_metadata(
            self.store,
            execution_record_id=execution_record_id,
            snapshot=snapshot,
            artifact=artifact,
        )

    @staticmethod
    def provider_request_from_snapshot(
        snapshot: ExecutionConfigurationSnapshot | Mapping[str, Any],
        worker_input: WorkerInput,
        *,
        output_path: str | Path | None = None,
    ) -> ProviderRequest:
        """Build recovery validation input from persisted facts without active composition."""

        verified = verify_execution_snapshot(snapshot)
        target = selected_target_from_snapshot(verified)
        if (
            verified.execution_id != worker_input.execution_id
            or verified.lifecycle_role != worker_input.role
            or (
                worker_input.task.get("project_id") is not None
                and verified.project_id != worker_input.task.get("project_id")
            )
        ):
            raise ConfiguredExecutionError(
                "EXECUTION_RECOVERY_IDENTITY_MISMATCH",
                "worker identity does not match the persisted invocation snapshot",
            )
        return ProviderRequest(
            invocation_id=verified.invocation_id,
            worker=replace(worker_input, timeout_seconds=target.timeout_seconds),
            provider_name=target.provider_alias,
            model_class="cheap",
            output_path=output_path,
        )


__all__ = [
    "ConfiguredExecutionError",
    "ConfiguredExecutionService",
    "ConfiguredInvocationResult",
    "LIFECYCLE_LOGICAL_ROLE",
    "PreparedInvocation",
    "PreparationResult",
    "selected_target_from_snapshot",
]
