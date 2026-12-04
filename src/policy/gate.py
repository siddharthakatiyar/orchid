"""Where the standing policy meets the per-call grant: policy first, grant as the fallback.

``authorize`` is the one function the supervisor calls. It never *adds* authority a grant would not
have: no policy means "defer", and the existing per-call mechanism applies untouched.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from state.store import StateStore

from .model import ActionRequest, Decision, evaluate  # noqa: F401 (ActionRequest re-exported)
from .store import PolicyStore

NO_POLICY = "no_policy"
STANDING_POLICY = "standing_policy"
PER_CALL_GRANT = "per_call_grant"
BLOCKED = "grant_required"


@dataclass(frozen=True)
class Authorization:
    source: str  # no_policy | standing_policy | per_call_grant | grant_required
    decision: Decision | None = None
    policy_version: int | None = None
    policy_sha256: str | None = None

    @property
    def permitted(self) -> bool:
        return self.source != BLOCKED

    @property
    def needs_artifact(self) -> bool:
        return self.source != NO_POLICY

    def to_json(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "decision": self.decision.to_json() if self.decision else None,
            "policy_version": self.policy_version,
            "policy_sha256": self.policy_sha256,
        }


def authorize(
    store: StateStore, project_id: str, request: ActionRequest, *, per_call_grant: bool = False
) -> Authorization:
    """Consult the project's standing policy; fall back to the per-call grant for anything outside it.

    * no policy for the project  -> ``no_policy``: behaviour is exactly what it was before policies existed;
    * request inside the policy  -> ``standing_policy``: no grant needed;
    * outside, grant presented   -> ``per_call_grant``;
    * outside, no grant          -> ``grant_required`` (the caller must stop).
    """

    record = PolicyStore(store).get(project_id)
    if record is None:
        return Authorization(NO_POLICY)
    decision = evaluate(record.policy, request)
    if decision.allowed:
        source = STANDING_POLICY
    elif per_call_grant:
        source = PER_CALL_GRANT
    else:
        source = BLOCKED
    return Authorization(source, decision, record.version, record.sha256)


def allows_escalation(store: StateStore, project_id: str) -> bool:
    """True only if a policy exists and its owner removed ``escalation`` from ``human_grant_required``."""

    record = PolicyStore(store).get(project_id)
    return record is not None and "escalation" not in record.policy.human_grant_required


def provider_call_request(target: Any, *, escalation: bool = False) -> ActionRequest:
    """The facts of a routed provider call that a policy speaks about."""

    billing = getattr(target.billing_mode, "value", target.billing_mode)
    return ActionRequest(
        kind="provider_call",
        engine=target.engine_alias,
        provider=target.provider_alias,
        billing_mode=str(billing),
        runtime_seconds=float(target.timeout_seconds),
        escalation=escalation,
    )


def record_authorization(
    store: StateStore, *, task_id: str, artifact_id: str, stage: str, subject: Mapping[str, Any], result: Authorization
) -> dict[str, Any]:
    """Persist the decision as a ``policy_authorization`` artifact so a run shows which authority covered it."""

    import hashlib

    payload = {"subject": dict(subject), **result.to_json()}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return store.record_artifact(
        artifact_id=artifact_id, task_id=task_id, kind="policy_authorization", stage=stage, sha256=digest, payload=payload
    )
