"""The planner's Execution API operations (``/v1/plans``, ``orchidctl plan``; docs/PLANNER.md).

Like the task operations in :mod:`orchidctl.service`, these write intake and leave the work to the supervisor loop: a
plan without a hand-written draft is stored ``GENERATING`` and the loop runs the ``plan`` role; an approval creates the
plan's tasks held in ``DRAFT`` and the loop releases each one when its dependencies are DONE. Every document validates
against ``contracts/plan.v1.json``.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from typing import Any

from contracts import submission_branch
from git.mirror import (
    BaseRefMissingError,
    BaseShaMissingError,
    BaseShaNotReachableError,
    InvalidRepoUrlError,
    MirrorError,
    MirrorFetchError,
    normalize_repo_url,
)
from planner.model import STATUSES, DraftCheck, check_draft, derive_plan_id, node_order, plain, sha256_json
from planner.store import PlanNotFound, PlanStore, rollup
from state import IdempotencyConflictError, NotFoundError

from . import schema, service
from .service import EXIT_INVALID, EXIT_NOT_FOUND, EXIT_REFUSED, EXIT_REPOSITORY, CliError, Context

_PLAN_ID_RE = re.compile(r"^plan-[A-Za-z0-9][A-Za-z0-9._-]{0,90}$")
_PROBE_NODE = {"id": "probe", "title": "probe", "description": "probe", "acceptance": ["probe"],
               "scope": ["probe"], "depends_on": [], "size": "xs"}


def _schema_errors(document: Any, definition: str, contract: str) -> list[str]:
    return schema.validate(document, definition, contract=contract)


def _submission_errors(document: Mapping[str, Any]) -> list[str]:
    errors = schema.validate(document, "task_submission")
    return errors or service._semantic_errors(document)


def validate_draft(plan_id: str, submission: Mapping[str, Any], draft: Any, revision: int) -> DraftCheck:
    """Every check a draft must pass (schema, DAG, scopes, each node a valid task_submission)."""

    return check_draft(draft, submission, plan_id=plan_id, revision=revision,
                       schema_errors=_schema_errors, submission_errors=_submission_errors)


def executor_validate(plan: Mapping[str, Any], draft: Any, revision: int) -> DraftCheck:
    """The executor's validator for a plan-role draft (``planner.executor.PlanExecutor``)."""

    return validate_draft(plan["plan_id"], plan["submission"], draft, revision)


def _invalid(message: str, errors: list[str], code: str = "invalid_plan") -> CliError:
    """``invalid_plan`` (HTTP 422): a draft breaks a plan rule. ``invalid_plan_submission`` (400): the request itself."""

    return CliError(code, message, EXIT_INVALID, errors[:100])


# --- create ---------------------------------------------------------------------------------------


def create(ctx: Context, document: Any) -> tuple[dict[str, Any], bool]:
    """Accept a ``plan_submission``. Returns ``(plan document, created)``.

    As for a task, the mirror is fetched and the base verified before anything is stored, and the same
    ``correlation_id`` with an identical document replays the existing plan (a different one is refused)."""

    errors = (schema.validate(document, "plan_submission", contract="plan") if isinstance(document, dict)
              else ["$: must be an object"])
    if not errors and service.has_unpaired_surrogate(document):
        errors = ["$: contains an unpaired UTF-16 surrogate (not valid Unicode text)"]
    if not errors:
        errors = service._branch_errors(document["repo"])  # the plan's tasks inherit its branch
    if errors:
        raise _invalid("plan submission does not satisfy plan.v1", errors, "invalid_plan_submission")
    try:
        normalized = normalize_repo_url(document["repo"]["url"])
    except InvalidRepoUrlError as error:
        raise CliError("invalid_repo_url", str(error), EXIT_INVALID) from None
    stored = plain(document)
    stored["repo"]["url"] = normalized.canonical
    draft = stored.pop("draft", None)
    plan_id = derive_plan_id(document["correlation_id"])
    # The defaults every task shares must make a valid task on their own, before any draft is written.
    probe = validate_draft(plan_id, stored, {"schema": "orchid.plan/v1", "nodes": [_PROBE_NODE]}, 1)
    # (the probe's own scope may be prohibited by the defaults; that is a node's business, not the defaults')
    problems = [error.removeprefix("node probe: ") for error in probe.errors if "'probe'" not in error]
    if problems:
        raise _invalid("task_defaults, provider or budget do not make a valid task_submission", problems,
                       "invalid_plan_submission")
    digest = sha256_json({"submission": stored, "draft": draft})
    plans = PlanStore(ctx.store)
    existing = plans.find(plan_id)
    if existing is not None:
        if existing["submission_sha256"] != digest:
            raise _conflict(plan_id)
        return plan_document(ctx, plan_id), False
    check = None
    if draft is not None:
        check = validate_draft(plan_id, stored, draft, 1)
        if not check.ok:
            raise _invalid("the plan draft is invalid", check.errors)
    repo = stored["repo"]
    try:
        base = ctx.mirrors.prepare_base(repo["url"], repo["base_ref"], repo.get("base_sha"))
    except BaseRefMissingError as error:
        raise CliError("base_ref_missing", str(error), EXIT_REPOSITORY) from None
    except BaseShaMissingError as error:
        raise CliError("base_sha_missing", str(error), EXIT_REPOSITORY) from None
    except BaseShaNotReachableError as error:
        raise CliError("base_sha_not_reachable", str(error), EXIT_REPOSITORY) from None
    except MirrorFetchError as error:
        raise CliError("fetch_failed", str(error), EXIT_REPOSITORY) from None
    except MirrorError as error:
        raise CliError("mirror_failed", str(error), EXIT_REPOSITORY) from None
    project_id = service._project_id(normalized.slug)
    try:
        ctx.store.get_project(project_id)
    except NotFoundError:
        try:
            ctx.store.create_project(
                project_id, str(base.mirror_path), submission_branch(repo),
                metadata={"repo_url": base.repo_url, "mirror": True},
            )
        except sqlite3.IntegrityError:  # another submit registered the project first
            pass
    try:
        _, created = plans.create(
            plan_id=plan_id, project_id=project_id, correlation_id=document["correlation_id"], submission=stored,
            submission_sha256=digest, base_sha=base.base_sha, check=check, owner_notes=None,
        )
    except IdempotencyConflictError:
        raise _conflict(plan_id) from None
    return plan_document(ctx, plan_id), created


def _conflict(plan_id: str) -> CliError:
    return CliError(
        "idempotency_conflict",
        f"plan {plan_id} already exists for this correlation_id with a different document; use another correlation_id "
        "or revise the plan",
        EXIT_REFUSED,
    )


# --- documents ------------------------------------------------------------------------------------


def _require(ctx: Context, plan_id: Any) -> dict[str, Any]:
    if not isinstance(plan_id, str) or not _PLAN_ID_RE.fullmatch(plan_id):
        raise CliError("invalid_plan_id", f"invalid plan id {str(plan_id)[:100]!r}", EXIT_INVALID)
    try:
        return PlanStore(ctx.store).get(plan_id)
    except PlanNotFound:
        raise CliError("not_found", f"plan {plan_id} not found", EXIT_NOT_FOUND) from None


def _document(plan: Mapping[str, Any]) -> dict[str, Any]:
    current = next(item for item in plan["revisions"] if item["revision"] == plan["revision"])
    draft = current["draft"]
    tasks = {task["node_id"]: task for task in plan["tasks"]}
    by_task = {task["task_id"]: task for task in plan["tasks"]}
    nodes = []
    for node in node_order(draft) if draft else []:
        view = {key: node[key] for key in ("id", "title", "description", "acceptance", "requirements", "scope",
                                           "depends_on", "size") if key in node}
        task = tasks.get(node["id"]) if plan["approved_revision"] == plan["revision"] else None
        if task is not None:
            view["task_id"] = task["task_id"]
            view["state"] = task["state"]
            view["state_reason"] = task["state_reason"]
            view["held"] = task["state"] == "DRAFT" and task["released_at"] is None
            if view["held"] and task["hold_reason"]:
                view["hold_reason"] = task["hold_reason"]
            view["waiting_on"] = [by_task[dep]["node_id"] for dep in task["depends_on"]
                                  if dep in by_task and by_task[dep]["state"] != "DONE"]
        nodes.append(view)
    document: dict[str, Any] = {
        "schema_version": schema.SCHEMA_VERSION,
        "kind": "plan",
        "plan_id": plan["plan_id"],
        "project_id": plan["project_id"],
        "correlation_id": plan["correlation_id"],
        "objective": plan["submission"]["objective"],
        "status": plan["status"],
        "status_reason": plan["status_reason"],
        "revision": plan["revision"],
        "approved_revision": plan["approved_revision"],
        "base_sha": plan["base_sha"],
        "summary": draft.get("summary") if draft else None,
        "nodes": nodes,
        "warnings": list(current["warnings"]),
        "revisions": [
            {"revision": item["revision"], "status": item["status"], "source": item["source"],
             "created_at": item["created_at"], "decided_at": item["decided_at"], "reason": item["reason"],
             "generation_attempts": item["generation_attempts"], "has_owner_notes": bool(item["owner_notes"])}
            for item in plan["revisions"]
        ],
        "created_at": plan["created_at"],
        "updated_at": plan["updated_at"],
    }
    if plan["tasks"]:
        document["counts"] = rollup(plan["tasks"])[1]
    return document


def plan_document(ctx: Context, plan_id: str) -> dict[str, Any]:
    """The ``plan`` document (GET /v1/plans/{id})."""

    return _document(_require(ctx, plan_id))


def plan_list(ctx: Context, *, status: str | None = None) -> dict[str, Any]:
    """The ``plan_list`` document (GET /v1/plans), oldest first."""

    if status is not None:
        status = status.upper()
        if status not in STATUSES:
            raise CliError("invalid_status", f"unknown plan status {status!r}", EXIT_INVALID)
    plans = PlanStore(ctx.store).list(status=status)
    return {"schema_version": schema.SCHEMA_VERSION, "kind": "plan_list", "plans": [_document(plan) for plan in plans]}


# --- actions --------------------------------------------------------------------------------------


def apply_action(ctx: Context, plan_id: str, request: Any) -> dict[str, Any]:
    """``POST /v1/plans/{id}/actions``: the owner's ``approve`` / ``reject`` / ``revise`` of the current revision.

    Returns a ``plan_action_result``: ``accepted: false`` (HTTP 409) when the plan is not in a state for it or the
    request names another revision than the current one. A replay of the same key and body returns the recorded result
    and writes nothing; the same key with another body is ``idempotency_conflict``."""

    errors = (schema.validate(request, "plan_action_request", contract="plan") if isinstance(request, dict)
              else ["$: must be an object"])
    if not errors and service.has_unpaired_surrogate(request):
        errors = ["$: contains an unpaired UTF-16 surrogate (not valid Unicode text)"]
    if errors:
        raise CliError("invalid_action", "plan action request does not satisfy plan.v1", EXIT_INVALID, errors)
    plan = _require(ctx, plan_id)
    action, revision = request["action"], request["revision"]
    check = None
    if action == "revise" and "draft" in request and request["revision"] == plan["revision"]:
        check = validate_draft(plan_id, plan["submission"], request["draft"], plan["revision"] + 1)
        if not check.ok:
            raise _invalid("the plan draft is invalid", check.errors)
    digest = sha256_json({key: value for key, value in request.items() if key != "idempotency_key"})
    try:
        outcome = PlanStore(ctx.store).decide(
            plan_id, action=action, revision=revision, idempotency_key=request["idempotency_key"],
            request_sha256=digest, notes=request.get("notes"), check=check,
            approve_refusal=_approve_refusal(ctx, plan) if action == "approve" else None,
        )
    except IdempotencyConflictError as error:
        raise CliError("idempotency_conflict", str(error), EXIT_REFUSED) from None
    # The plan's status and revision as the decision left them (a replay returns the recorded receipt).
    result: dict[str, Any] = {
        "schema_version": schema.SCHEMA_VERSION, "kind": "plan_action_result", "action": action, "plan_id": plan_id,
        "accepted": bool(outcome["accepted"]), "status": outcome["status"], "revision": outcome["revision"],
    }
    if outcome.get("reason"):
        result["reason"] = str(outcome["reason"])[:2000]
    return result


def _approve_refusal(ctx: Context, plan: Mapping[str, Any]) -> str | None:
    """Why this plan cannot be approved for its project, or ``None``. A pull-request project integrates nothing locally,
    so a dependent would start from the plan's base without its dependencies' work: a plan with dependency edges is
    refused there (one without edges is a set of independent tasks and is fine)."""

    from config.schema import IntegrationMode
    from policy import PolicyStore

    current = next((item for item in plan["revisions"] if item["revision"] == plan["revision"]), None)
    draft = (current or {}).get("draft") or {}
    if not any(node.get("depends_on") for node in draft.get("nodes", [])):
        return None
    record = PolicyStore(ctx.store).get(plan["project_id"])
    if record is not None and record.policy.integration_mode is IntegrationMode.PULL_REQUEST:
        return ("project " + plan["project_id"] + " integrates through pull requests, so a dependent task would start "
                "without its dependencies' work; plans with depends_on need local integration (integration_mode "
                "local_ff). Revise the plan without dependency edges, or change the project's policy")
    return None


def _request(action: str, revision: int, key: str | None, **fields: Any) -> dict[str, Any]:
    document = {"schema_version": schema.SCHEMA_VERSION, "kind": "plan_action_request",
                "idempotency_key": key or service._new_key(), "action": action, "revision": revision}
    document.update({name: value for name, value in fields.items() if value is not None})
    return document


def current_revision(ctx: Context, plan_id: str) -> int:
    return int(_require(ctx, plan_id)["revision"])


def approve(ctx: Context, plan_id: str, *, revision: int | None = None, idempotency_key: str | None = None) -> dict[str, Any]:
    revision = current_revision(ctx, plan_id) if revision is None else revision
    return apply_action(ctx, plan_id, _request("approve", revision, idempotency_key))


def reject(ctx: Context, plan_id: str, *, revision: int | None = None, notes: str | None = None,
           idempotency_key: str | None = None) -> dict[str, Any]:
    revision = current_revision(ctx, plan_id) if revision is None else revision
    return apply_action(ctx, plan_id, _request("reject", revision, idempotency_key, notes=notes))


def revise(ctx: Context, plan_id: str, *, revision: int | None = None, notes: str | None = None,
           draft: Any = None, idempotency_key: str | None = None) -> dict[str, Any]:
    revision = current_revision(ctx, plan_id) if revision is None else revision
    return apply_action(ctx, plan_id, _request("revise", revision, idempotency_key, notes=notes, draft=draft))


# --- events ---------------------------------------------------------------------------------------


def plan_event_page(ctx: Context, plan_id: str, since: int = 0, *, limit: int = service.EVENT_PAGE_DEFAULT_LIMIT) -> dict[str, Any]:
    """``GET /v1/events?plan_id=<id>``: the plan's own events and its tasks' events, in the global order, as a
    ``plan_event_page`` (plan.v1): its task events are execution-api ``event`` items, its plan events ``plan_event``."""

    if not 1 <= limit <= service.EVENT_PAGE_MAX_LIMIT:
        raise CliError("invalid_limit", f"limit must be between 1 and {service.EVENT_PAGE_MAX_LIMIT}", EXIT_INVALID)
    _require(ctx, plan_id)
    events: list[dict[str, Any]] = []
    last = since
    scanned = 0
    revisions: dict[str | None, int] = {}
    for raw in PlanStore(ctx.store).list_events(plan_id, after_sequence=since, limit=limit):
        scanned += 1
        last = raw["sequence"]
        task_id = raw["task_id"]
        if task_id not in revisions:
            task = service._find_task(ctx, task_id) if task_id else None
            revisions[task_id] = (task or {"contract": {}})["contract"].get("execution_api", {}).get("revision", 1)
        converted = service._contract_event(ctx, raw, revisions[task_id])
        if converted is not None:
            events.append(converted)
    cursor = str(last) if scanned or since else None
    return {"schema_version": schema.SCHEMA_VERSION, "kind": "plan_event_page", "next_cursor": cursor, "events": events}
