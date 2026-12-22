"""The T3 Code engine behind ``orchidctl serve --loop --t3-config`` (docs/T3_ENGINE.md).

Opt-in: without ``--t3-config`` nothing here is imported and the loop runs the engine it ran before. With it, every
supervisor the loop builds gets a provider gateway holding one ``T3ThreadAdapter`` for the implementer and one for each
reviewer of the ranked review chain (``[t3.roles.review]``), plus a ``T3ReviewerSelector`` the supervisor uses to pick
the first ready reviewer and to fall over on a usage limit (``supervisor.review_fallback``). The chain's optional last
resort is the implementer's own instance and model, reviewing in a new thread: the owner's explicit, recorded override of
reviewer independence. With ranked implementers (``[t3.roles.implementation] candidates``) the gateway also holds one
adapter per implementer and the supervisor gets a ``T3ImplementerSelector`` (``supervisor.implementation_routing``): the
best ready implementer runs each attempt and, when the task may switch, a provider limit mid-attempt continues on the next
one from a checkpoint. The adapter keeps all of its own guards (restricted runtime mode,
the version pin, the auto-routing/auto-resume refusal, policy-gated approvals, decline on timeout); this module only
selects and constructs it, and refuses configurations that would switch one of those guards off.

The bearer token is resolved once at start-up (``token_file`` or ``$token_env``), held in a ``Secret`` and passed to
the adapters; the environment variable is then removed so no worker subprocess (git, tests) inherits it.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from contracts import ContractValidationError
from policy import gate as policy_gate
from supervisor import remote_runs
from providers.gateway import ProviderGateway
from providers.registry import ProviderRegistry
from providers.t3_adapter import T3ThreadAdapter
from providers.t3_approvals import policy_authorizer_factory, read_only_authorizer_factory
from providers.t3_client import Secret
from providers.t3_config import (
    DEFAULT_TOKEN_ENV,
    T3EngineConfig,
    T3ImplementerCandidate,
    T3RoleBinding,
    load_t3_config,
    t3_availability_key,
)
from state.availability import AvailabilityStore
from supervisor.implementation_routing import ImplementerCandidate
from supervisor.review_fallback import DIFFERENT_FAMILY, MAX_REVIEW_SLOTS, SAME_FAMILY_LAST_RESORT, ReviewerCandidate

# The engine alias a project's standing policy names in ``allowed_engines``; each role's provider alias is
# ``t3-<instance_id>`` (``allowed_providers``).
ENGINE_ALIAS = "t3"


class T3EngineError(Exception):
    """The T3 engine configuration cannot be used. The message never contains the token."""


def provider_alias(instance_id: str) -> str:
    return f"t3-{instance_id}"


def wire_alias(value: str) -> str:
    """A provider or model name as the execution API's ``alias`` writes it (``^[a-z][a-z0-9_]{0,63}$``)."""

    return re.sub(r"[^a-z0-9_]+", "_", value.lower()).strip("_")[:64]


@dataclass(frozen=True)
class T3RoleTarget:
    """The selected target a ``T3ThreadAdapter`` is built for (the gateway compares these with its identity)."""

    provider_alias: str
    engine_alias: str
    independence_group: str
    native_model_id: str
    timeout_seconds: float
    billing_mode: str = "subscription"
    estimated_usd: float | None = None
    allow_estimated_spend: bool = False


class T3Engine:
    """A validated T3 engine selection plus its resolved token. ``options_for`` is the loop's ``OptionsFor``."""

    def __init__(self, config: T3EngineConfig, token: Secret) -> None:
        self.config = config
        self._token = token
        implementation = config.role("implementation")
        if implementation is None or not config.review_declared:
            raise T3EngineError("t3 config needs [t3.roles.implementation] and [t3.roles.review]")
        if not config.require_server_config:
            # The pin and the auto-routing/auto-resume refusal are read from server.getConfig; a served engine never
            # runs without them.
            raise T3EngineError("require_server_config = false is not allowed for orchidctl serve")
        self.implementation: T3RoleBinding = implementation
        # Ranked implementers; empty = the single binding, which runs exactly as before (no selector, no routing).
        self.implementation_candidates: tuple[T3ImplementerCandidate, ...] = config.implementation_candidates
        # Ranked reviewers of another provider family, then (optionally) the implementer's model as the last resort.
        self.review_chain: tuple[T3RoleBinding, ...] = config.reviewer_chain()
        self.last_resort: T3RoleBinding | None = config.last_resort_reviewer()
        if not self.review_chain and self.last_resort is None:
            raise T3EngineError(
                "t3 engine has no reviewer: no enabled instance of another provider_family is declared and "
                "same_model_last_resort is false"
            )
        # One review step tries each reviewer at most once in at most MAX_REVIEW_SLOTS slots, and needs one slot more
        # than the chain to find that every reviewer is limited and block: refuse a longer chain at startup rather than
        # let a step run out of slots mid-review.
        size = len(self.review_chain) + (1 if self.last_resort is not None else 0)
        limit = MAX_REVIEW_SLOTS - 1
        if size > limit:
            raise T3EngineError(
                f"t3 engine review chain has {size} reviewers (last resort included); at most {limit} are supported"
            )
        # The first choice (kept for callers that name one reviewer).
        self.review: T3RoleBinding = self.review_chain[0] if self.review_chain else self.last_resort  # type: ignore[assignment]
        # The optional plan role (``[t3.roles.plan]``, docs/PLANNER.md): a read-only run in its own gateway.
        self.plan: T3RoleBinding | None = config.role("plan")
        if self.plan is not None:
            plan_descriptor = config.descriptor(self.plan.instance_id)
            if plan_descriptor is None or plan_descriptor.billing_mode != "subscription":
                raise T3EngineError("t3 plan role supports subscription billing only")
        problems = [f"{binding.role} {binding.instance_id}: {code}" for binding, code in self.preflight() if code]
        if problems:
            raise T3EngineError("t3 engine is not ready: " + ", ".join(problems))

    def _target(self, binding: T3RoleBinding) -> T3RoleTarget:
        descriptor = self.config.descriptor(binding.instance_id)
        assert descriptor is not None  # checked by T3EngineConfig
        return T3RoleTarget(
            provider_alias=provider_alias(binding.instance_id),
            engine_alias=ENGINE_ALIAS,
            independence_group=descriptor.provider_family,
            native_model_id=binding.model,
            timeout_seconds=self.config.provider_timeout_seconds,
            billing_mode=descriptor.billing_mode,
            estimated_usd=descriptor.estimated_usd,
            allow_estimated_spend=descriptor.allow_estimated_spend,
        )

    def _dispatch_guard(self, ctx: Any, project_id: str, binding: T3RoleBinding):
        """Before any T3 connection: the provider call must be inside the project's standing policy, as on the native
        path (engine, provider, runtime, billing). No per-call grants exist in this loop, so anything else is refused,
        and the refusal is recorded as a ``policy_authorization`` artifact on the task."""

        target = self._target(binding)

        def guard(request: Any) -> str | None:
            call = policy_gate.provider_call_request(target)
            result = policy_gate.authorize(ctx.store, project_id, call, per_call_grant=False)
            if result.source == policy_gate.STANDING_POLICY:
                if target.billing_mode == "api" and not any(
                    row["invocation_id"] == request.invocation_id and row["reported_usd"] is None
                    and row["estimated_usd"] == call.estimated_usd
                    for row in ctx.store.metered_attempts(str(request.worker.task_id))
                ):
                    return "metered_reservation_missing"
                return None
            try:
                policy_gate.record_authorization(
                    ctx.store, task_id=str(request.worker.task_id),
                    artifact_id=f"policy-authorization-{request.invocation_id}", stage=request.worker.role, result=result,
                    subject={"kind": "provider_call", "role": request.worker.role, "engine": call.engine,
                             "provider": call.provider, "billing_mode": call.billing_mode,
                             **({"estimated_usd": call.estimated_usd} if call.estimated_usd is not None else {}),
                             "invocation_id": request.invocation_id},
                )
            except Exception:
                pass  # the refusal stands whether or not the evidence could be written
            reasons = result.decision.reasons if result.decision is not None else ()
            return ",".join(reasons) or result.source

        return guard

    def _adapter(self, binding: T3RoleBinding, config: T3EngineConfig, **kwargs: Any) -> T3ThreadAdapter:
        return T3ThreadAdapter(
            selected_target=self._target(binding), config=config, instance_id=binding.instance_id,
            model=binding.model, token=self._token, model_options=binding.options, **kwargs,
        )

    def preflight(self) -> list[tuple[T3RoleBinding, str | None]]:
        """Each role's adapter preflight (declared, enabled, model, restricted mode, family, token). No network."""

        results = []
        for binding in (*self._bindings(), *((self.plan,) if self.plan is not None else ())):
            result = self._adapter(binding, self.config).preflight()
            results.append((binding, None if result.status == "ready" else (result.reason_code or result.status)))
        return results

    def _bindings(self) -> list[T3RoleBinding]:
        """Every binding an adapter is built for: the implementer(s), then the review chain; one per instance."""

        seen: dict[str, T3RoleBinding] = {}
        for binding in (self.implementation, *(item.binding for item in self.implementation_candidates), *self.review_chain):
            seen.setdefault(binding.instance_id, binding)
        return list(seen.values())

    def describe(self) -> str:
        chain = [f"{provider_alias(binding.instance_id)}/{binding.model}" for binding in self.review_chain]
        if self.last_resort is not None:
            chain.append(
                f"last resort {provider_alias(self.last_resort.instance_id)}/{self.last_resort.model} (same model, new thread)"
                if not self.implementation_candidates else "last resort the implementer's model (same model, new thread)"
            )
        if self.implementation_candidates:
            ranked = " -> ".join(f"{provider_alias(item.instance_id)}/{item.model}" for item in self.implementation_candidates)
            implementation = (
                f"implementation ranked {ranked} (switch on a limit: "
                f"{'yes' if self.config.implementation_allow_switch else 'no'}, unless the task says)"
            )
        else:
            implementation = f"implementation {provider_alias(self.implementation.instance_id)}/{self.implementation.model}"
        planning = f", plan {provider_alias(self.plan.instance_id)}/{self.plan.model}" if self.plan is not None else ""
        return f"t3 engine: {implementation}, review chain {' -> '.join(chain)}{planning}"

    def implementer_candidates(self) -> tuple[ImplementerCandidate, ...]:
        """The ranked implementers as the supervisor sees them (empty for a single binding)."""

        result = []
        for rank, item in enumerate(self.implementation_candidates):
            descriptor = self.config.descriptor(item.instance_id)
            assert descriptor is not None  # checked by T3EngineConfig
            result.append(ImplementerCandidate(
                provider=provider_alias(item.instance_id), instance_id=item.instance_id, model=item.model,
                independence_group=descriptor.provider_family,
                availability_key=t3_availability_key(item.instance_id, item.model),
                billing_mode=descriptor.billing_mode, prior=float(item.prior), risk=item.risk, size=item.size, rank=rank,
            ))
        return tuple(result)

    def reviewer_candidates(self, implementer_provider: str | None = None) -> tuple[ReviewerCandidate, ...]:
        """The chain as the supervisor sees it: provider alias, model, family, independence and availability key.

        With ranked implementers, the last resort is the implementer that produced the candidate (``implementer_provider``,
        its provider alias); a single binding's chain never depends on it."""

        def candidate(binding: T3RoleBinding, independence: str) -> ReviewerCandidate:
            descriptor = self.config.descriptor(binding.instance_id)
            assert descriptor is not None  # checked by T3EngineConfig
            return ReviewerCandidate(
                provider=provider_alias(binding.instance_id), instance_id=binding.instance_id, model=binding.model,
                independence_group=descriptor.provider_family, independence=independence,
                availability_key=t3_availability_key(binding.instance_id, binding.model),
            )

        chain = [candidate(binding, DIFFERENT_FAMILY) for binding in self.review_chain]
        last_resort = self.last_resort
        if last_resort is not None and self.implementation_candidates and implementer_provider is not None:
            producer = next(
                (item for item in self.implementation_candidates if provider_alias(item.instance_id) == implementer_provider),
                None,
            )
            if producer is not None:
                last_resort = T3RoleBinding("review", producer.instance_id, producer.model)
        if last_resort is not None:
            chain.append(candidate(last_resort, SAME_FAMILY_LAST_RESORT))
        return tuple(chain)

    def options_for(self, ctx: Any, project_id: str) -> dict[str, Any]:
        """Supervisor options for one Orchid project: a gateway with one T3 adapter per role, whose approvals are judged
        by that project's standing policy, on that project's T3 project id."""

        config = replace(
            self.config,
            project_id=self.config.project_for(project_id),
            state_dir=self.config.state_dir or Path(ctx.root) / "t3",
        )
        availability = AvailabilityStore(ctx.store)
        registry = ProviderRegistry()
        # One adapter per instance: the last resort reuses the implementer's (a review request is its own execution id,
        # so its own new thread), and so does an instance that both implements and reviews (one model per instance).
        for binding in self._bindings():
            alias = provider_alias(binding.instance_id)
            registry.register(alias, self._adapter(
                binding, config, availability=availability,
                authorizer=policy_authorizer_factory(ctx.store, project_id, engine_alias=ENGINE_ALIAS, provider_alias=alias),
                dispatch_guard=self._dispatch_guard(ctx, project_id, binding),
                on_remote_run=self._recorder(ctx, stopped=False),
                on_remote_stopped=self._recorder(ctx, stopped=True),
            ))
        return {
            "gateway": ProviderGateway(registry),
            "implementation_provider": provider_alias(self.implementation.instance_id),
            "review_provider": provider_alias(self.review.instance_id),
            "review_selector": T3ReviewerSelector(self, registry, ctx, project_id),
            **({"implementation_selector": T3ImplementerSelector(self, registry, ctx, project_id)}
               if self.implementation_candidates else {}),
            # The legacy supervisor path requires plans; T3 workers never read them (the prompt carries the ticket).
            "implementation_plan": {},
            "review_plan": {},
            "provider_timeout_seconds": config.provider_timeout_seconds,
            "remote_run_prober": self.remote_run_prober,
        }

    def planner_for(self, ctx: Any, project_id: str) -> Any:
        """The plan role for one project (docs/PLANNER.md), or ``None`` without ``[t3.roles.plan]``: a gateway with one
        T3 adapter for the plan binding behind the project's dispatch guard. Its approvals go to a read-only gate
        (``ReadOnlyApprovalGate``: file reads and read-only git only), and the planner refuses a run that changed its
        checkout or the mirror."""

        if self.plan is None:
            return None
        descriptor = self.config.descriptor(self.plan.instance_id)
        if descriptor is None or descriptor.billing_mode != "subscription":
            return None
        from planner.generate import GatewayPlanner

        config = replace(
            self.config,
            project_id=self.config.project_for(project_id),
            state_dir=self.config.state_dir or Path(ctx.root) / "t3",
        )
        alias = provider_alias(self.plan.instance_id)
        registry = ProviderRegistry()
        registry.register(alias, self._adapter(
            self.plan, config, availability=AvailabilityStore(ctx.store),
            # Read-only whatever the project's policy allows: file reads in the clone and read-only git, nothing else.
            authorizer=read_only_authorizer_factory(),
            dispatch_guard=self._dispatch_guard(ctx, project_id, self.plan),
        ))
        return GatewayPlanner(ProviderGateway(registry), alias, timeout_seconds=config.provider_timeout_seconds,
                              describe=f"{alias}/{self.plan.model}")

    @staticmethod
    def _recorder(ctx: Any, *, stopped: bool):
        """Durable remote-run facts on the task (supervisor.remote_runs): the thread exists / is finished or stopped."""

        def record(request: Any, payload: Any) -> None:
            task_id, role = str(request.worker.task_id), request.worker.role
            if stopped:
                remote_runs.record_remote_run_stopped(ctx.store, task_id=task_id, stage=role, payload=payload)
            else:
                remote_runs.record_remote_run(ctx.store, task_id=task_id, stage=role, payload=payload)

        return record

    def remote_run_prober(self, record: Any) -> bool:
        """For recovery and retry: is the recorded T3 thread finished, or interrupted here and confirmed stopped? Only
        threads this engine could have started are probed (its server, a declared instance and model)."""

        if not isinstance(record, dict) and not hasattr(record, "get"):
            return False
        instance_id, model = record.get("instance_id"), record.get("model")
        descriptor = self.config.descriptor(str(instance_id))
        project = record.get("project_id")
        if record.get("engine") != "t3" or descriptor is None or not isinstance(model, str) or not descriptor.accepts_model(model) or not project:
            return False
        state_path = record.get("state_path")
        config = replace(
            self.config, project_id=str(project),
            state_dir=Path(state_path).parent if isinstance(state_path, str) else self.config.state_dir,
        )
        binding = T3RoleBinding("implementation", str(instance_id), str(model))
        return self._adapter(binding, config).confirm_stopped(record)


class T3ReviewerSelector:
    """``supervisor.review_fallback.ReviewerSelector`` for one project: the engine's chain, refusing a candidate whose
    adapter preflight fails or whose provider call the project's standing policy does not allow (the same check the
    dispatch guard makes, without recording a refusal: a skipped candidate is evidence in the selection record)."""

    def __init__(self, engine: T3Engine, registry: ProviderRegistry, ctx: Any, project_id: str) -> None:
        self._engine = engine
        self._registry = registry
        self._ctx = ctx
        self._project_id = project_id

    def candidates(self) -> tuple[ReviewerCandidate, ...]:
        return self._engine.reviewer_candidates()

    def candidates_for(self, implementer_provider: str) -> tuple[ReviewerCandidate, ...]:
        """The chain for a candidate produced by ``implementer_provider`` (its last resort, with ranked implementers)."""

        return self._engine.reviewer_candidates(implementer_provider)

    def refusal(self, candidate: ReviewerCandidate) -> str | None:
        return _standing_refusal(self._engine, self._registry, self._ctx, self._project_id, "review", candidate)


def _standing_refusal(engine: T3Engine, registry: ProviderRegistry, ctx: Any, project_id: str, role: str,
                      candidate: Any) -> str | None:
    """Adapter preflight, then the project's standing policy for this provider call (the dispatch guard's check, without
    recording a refusal: a skipped candidate is evidence in the selection record)."""

    adapter = registry.get(candidate.provider)
    if adapter is None:
        return "provider_not_registered"
    preflight = adapter.preflight()
    if preflight.status != "ready":
        return f"preflight:{preflight.reason_code or preflight.status}"
    target = engine._target(T3RoleBinding(role, candidate.instance_id, candidate.model))
    result = policy_gate.authorize(
        ctx.store, project_id, policy_gate.provider_call_request(target), per_call_grant=False
    )
    if result.source == policy_gate.STANDING_POLICY:
        return None
    reasons = result.decision.reasons if result.decision is not None else ()
    return "policy_refused:" + (",".join(reasons) or result.source)


class T3ImplementerSelector:
    """``supervisor.implementation_routing.ImplementerSelector`` for one project: the engine's ranked implementers,
    refusing one whose adapter preflight fails, that the task's submitted provider constraints exclude
    (``allowed_providers``, ``allowed_models``, ``denied_models``), or whose provider call the project's standing policy
    does not allow (an API-billed one never passes without an established budget: owner decision 12)."""

    def __init__(self, engine: T3Engine, registry: ProviderRegistry, ctx: Any, project_id: str) -> None:
        self._engine = engine
        self._registry = registry
        self._ctx = ctx
        self._project_id = project_id

    def candidates(self) -> tuple[ImplementerCandidate, ...]:
        return self._engine.implementer_candidates()

    def _constraints(self, task: Any) -> dict[str, Any]:
        """``provider.constraints`` of the task's submission (an API-submitted task), else nothing."""

        try:
            contract = self._ctx.store.get_task(str(task["task_id"]))["contract"]
        except Exception:
            return {}
        submission = contract.get("execution_api") if isinstance(contract, dict) else None
        provider = submission.get("provider") if isinstance(submission, dict) else None
        constraints = provider.get("constraints") if isinstance(provider, dict) else None
        return dict(constraints) if isinstance(constraints, dict) else {}

    def allow_switch(self, task: Any) -> bool:
        """The submission's ``provider.constraints.allow_switch`` when it says; otherwise the engine's
        ``[t3.roles.implementation] allow_switch`` (default false)."""

        value = self._constraints(task).get("allow_switch")
        return value if isinstance(value, bool) else self._engine.config.implementation_allow_switch

    def refusal(self, candidate: ImplementerCandidate, task: Any) -> str | None:
        constraints = self._constraints(task)

        def named(value: str, names: Any) -> bool:
            # Wire aliases are lower-case ``[a-z0-9_]``: ``t3-claudeAgent`` is ``t3_claudeagent`` there.
            return isinstance(names, list) and (value in names or wire_alias(value) in names)

        if "allowed_providers" in constraints and not named(candidate.provider, constraints["allowed_providers"]):
            return "constraint:provider_not_allowed"
        if "allowed_models" in constraints and not named(candidate.model, constraints["allowed_models"]):
            return "constraint:model_not_allowed"
        if named(candidate.model, constraints.get("denied_models")):
            return "constraint:model_denied"
        return _standing_refusal(self._engine, self._registry, self._ctx, self._project_id, "implementation", candidate)


def load_engine(path: str | Path, environ: dict[str, str] | None = None) -> T3Engine:
    """Load, validate and arm the engine; then drop the token variable from ``environ`` (``os.environ`` by default)."""

    env = os.environ if environ is None else environ
    token_env = DEFAULT_TOKEN_ENV
    try:
        config = load_t3_config(path)
        token_env = config.token_env
        if config.token_file is None:
            value = env.get(token_env, "").strip()
            if not value:
                raise T3EngineError(f"no t3 token: set ${token_env} or token_file in {path}")
            token = Secret(value)
        else:
            token = config.resolve_token()
        engine = T3Engine(config, token)
    except ContractValidationError as error:
        raise T3EngineError(str(error)) from None
    finally:
        for name in {token_env, DEFAULT_TOKEN_ENV}:
            env.pop(name, None)
    return engine


__all__ = [
    "ENGINE_ALIAS",
    "T3Engine",
    "T3EngineError",
    "T3ImplementerSelector",
    "T3ReviewerSelector",
    "T3RoleTarget",
    "load_engine",
    "provider_alias",
]
