"""The T3 Code engine behind ``orchidctl serve --loop --t3-config`` (docs/T3_ENGINE.md).

Opt-in: without ``--t3-config`` nothing here is imported and the loop runs the engine it ran before. With it, every
supervisor the loop builds gets a provider gateway holding two ``T3ThreadAdapter`` instances, one per role, on the
instance and model the config binds to that role. The adapter keeps all of its own guards (restricted runtime mode,
the version pin, the auto-routing/auto-resume refusal, policy-gated approvals, decline on timeout); this module only
selects and constructs it, and refuses configurations that would switch one of those guards off.

The bearer token is resolved once at start-up (``token_file`` or ``$token_env``), held in a ``Secret`` and passed to
the adapters; the environment variable is then removed so no worker subprocess (git, tests) inherits it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from contracts import ContractValidationError
from policy import gate as policy_gate
from supervisor import remote_runs
from providers.gateway import ProviderGateway
from providers.registry import ProviderRegistry
from providers.t3_adapter import T3ThreadAdapter
from providers.t3_approvals import policy_authorizer_factory
from providers.t3_client import Secret
from providers.t3_config import DEFAULT_TOKEN_ENV, T3EngineConfig, T3RoleBinding, load_t3_config
from state.availability import AvailabilityStore

# The engine alias a project's standing policy names in ``allowed_engines``; each role's provider alias is
# ``t3-<instance_id>`` (``allowed_providers``).
ENGINE_ALIAS = "t3"


class T3EngineError(Exception):
    """The T3 engine configuration cannot be used. The message never contains the token."""


def provider_alias(instance_id: str) -> str:
    return f"t3-{instance_id}"


@dataclass(frozen=True)
class T3RoleTarget:
    """The selected target a ``T3ThreadAdapter`` is built for (the gateway compares these with its identity)."""

    provider_alias: str
    engine_alias: str
    independence_group: str
    native_model_id: str
    timeout_seconds: float
    billing_mode: str = "subscription"


class T3Engine:
    """A validated T3 engine selection plus its resolved token. ``options_for`` is the loop's ``OptionsFor``."""

    def __init__(self, config: T3EngineConfig, token: Secret) -> None:
        self.config = config
        self._token = token
        implementation, review = config.role("implementation"), config.role("review")
        if implementation is None or review is None:
            raise T3EngineError("t3 config needs [t3.roles.implementation] and [t3.roles.review]")
        if not config.require_server_config:
            # The pin and the auto-routing/auto-resume refusal are read from server.getConfig; a served engine never
            # runs without them.
            raise T3EngineError("require_server_config = false is not allowed for orchidctl serve")
        self.implementation: T3RoleBinding = implementation
        self.review: T3RoleBinding = review
        problems = [f"{binding.role}: {code}" for binding, code in self.preflight() if code]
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
                return None
            try:
                policy_gate.record_authorization(
                    ctx.store, task_id=str(request.worker.task_id),
                    artifact_id=f"policy-authorization-{request.invocation_id}", stage=request.worker.role, result=result,
                    subject={"kind": "provider_call", "role": request.worker.role, "engine": call.engine,
                             "provider": call.provider, "billing_mode": call.billing_mode,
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
            model=binding.model, token=self._token, **kwargs,
        )

    def preflight(self) -> list[tuple[T3RoleBinding, str | None]]:
        """Each role's adapter preflight (declared, enabled, model, restricted mode, family, token). No network."""

        results = []
        for binding in (self.implementation, self.review):
            result = self._adapter(binding, self.config).preflight()
            results.append((binding, None if result.status == "ready" else (result.reason_code or result.status)))
        return results

    def describe(self) -> str:
        return (
            f"t3 engine: implementation {provider_alias(self.implementation.instance_id)}/{self.implementation.model}, "
            f"review {provider_alias(self.review.instance_id)}/{self.review.model}"
        )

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
        for binding in (self.implementation, self.review):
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
            # The legacy supervisor path requires plans; T3 workers never read them (the prompt carries the ticket).
            "implementation_plan": {},
            "review_plan": {},
            "provider_timeout_seconds": config.provider_timeout_seconds,
            "remote_run_prober": self.remote_run_prober,
        }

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
        if record.get("engine") != "t3" or descriptor is None or model not in descriptor.models or not project:
            return False
        state_path = record.get("state_path")
        config = replace(
            self.config, project_id=str(project),
            state_dir=Path(state_path).parent if isinstance(state_path, str) else self.config.state_dir,
        )
        binding = T3RoleBinding("implementation", str(instance_id), str(model))
        return self._adapter(binding, config).confirm_stopped(record)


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


__all__ = ["ENGINE_ALIAS", "T3Engine", "T3EngineError", "T3RoleTarget", "load_engine", "provider_alias"]
