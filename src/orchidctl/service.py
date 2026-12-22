"""Execution API v1 operations over Orchid's existing state store.

Every function returns plain JSON documents shaped like ``contracts/execution-api.v1.json``
(``task``, ``event_page``, ``action_result``) so the CLI is a thin renderer. All durable state
goes through ``state.StateStore``; nothing here duplicates its transition rules.
"""

from __future__ import annotations

import fnmatch
import hashlib
import math
import os
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from contracts import submission_branch
from .evidence import REVIEW_STATUS as _REVIEW_STATUS
from git.mirror import (
    BaseRefMissingError,
    BaseShaMissingError,
    BaseShaNotReachableError,
    InvalidRepoUrlError,
    MirrorError,
    MirrorFetchError,
    MirrorStore,
    normalize_repo_url,
)
from host.root import (
    ROOT_ENV,
    RootError,
    RootReport,
    check_root,
    ensure_layout,
    load_host_root_setting,
    resolve_root,
)
from state import IdempotencyConflictError, NotFoundError, StateStore, StateStoreError, TaskState
from state.models import TERMINAL_STATES
from state.store import HIGH_RISK_BLOCK_REASON, REPOSITORY_CHECK_FAILED

from . import schema

# Documented exit codes (see docs/ORCHIDCTL.md).
EXIT_OK = 0
EXIT_ERROR = 1  # unexpected failure
EXIT_INVALID = 2  # usage error, invalid document or invalid argument
EXIT_NOT_FOUND = 3
EXIT_REFUSED = 4  # action refused by the transition table, or idempotency conflict
EXIT_REPOSITORY = 5  # mirror fetch failed, base_ref/base_sha missing
EXIT_ROOT = 6  # durable root unusable

_TASK_ID_MAX = 128
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_GIT_OID_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_GLOB_CHARS = set("*?[")
_ALIAS_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
# Supervisor artifact kinds that are announced as ``artifact`` events, mapped to the contract's kinds.
_ARTIFACT_KINDS = {
    "test_result": "test_report", "flaky_test": "test_report", "diff": "diff",
    "execution_result": "other", "review": "other", "integration_result": "other",
}
_ACTOR_MAP = {"supervisor": "supervisor", "worker": "worker", "operator": "operator", "orchidctl": "operator"}


class CliError(Exception):
    """An error with a stable machine code and exit code."""

    def __init__(self, code: str, message: str, exit_code: int, details: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.details = details or []


def default_root() -> Path:
    """``$ORCHID_HOME`` or ``<passwd home>/.orchid`` (not ``$HOME``, which sandboxes rewrite)."""

    return resolve_root(None, host_config=load_host_root_setting())


@dataclass
class Context:
    root: Path
    store: StateStore
    mirrors: MirrorStore


def _vet_root(root: str | Path | None, *, create: bool, fix_permissions: bool = False) -> RootReport:
    """Resolve and vet the durable root. An explicit ``--root`` or ``$ORCHID_HOME`` is honoured wherever
    it points (temporary locations included, so existing setups keep working); the default and the host
    config ``root`` must also be persistent. Every root must be owned by the user, mode 0700 or tighter."""

    path = resolve_root(root, host_config=load_host_root_setting())
    explicit = root is not None or bool(os.environ.get(ROOT_ENV))
    try:
        report = check_root(path, create=create, fix_permissions=fix_permissions, allow_ephemeral=explicit)
        if create:
            ensure_layout(report.resolved)
        return report
    except RootError as error:
        raise CliError(error.code, str(error), EXIT_ROOT) from None


def init_root(root: str | Path | None = None, *, fix_permissions: bool = False) -> dict[str, Any]:
    """``orchidctl init``: create or vet the durable root and open (migrate) the state database."""

    report = _vet_root(root, create=True, fix_permissions=fix_permissions)
    database = report.path / "state" / "orchid.db"
    try:
        StateStore(database)
    except (OSError, sqlite3.Error, StateStoreError) as error:
        raise CliError("state_unusable", f"cannot open state database {database}: {error}", EXIT_ROOT) from None
    return {"kind": "root", **report.to_json(), "database": str(database)}


def open_context(root: str | Path | None = None, db: str | Path | None = None) -> Context:
    """Vet the durable root (creating it, mode 0700, when missing) and open its state database."""

    report = _vet_root(root, create=True)
    path = report.path
    database = Path(db) if db is not None else path / "state" / "orchid.db"
    try:
        store = StateStore(database)
    except (OSError, sqlite3.Error, StateStoreError) as error:
        raise CliError("state_unusable", f"cannot open state database {database}: {error}", EXIT_ROOT) from None
    return Context(root=path, store=store, mirrors=MirrorStore(path))


# --- recover --------------------------------------------------------------------------------


def recover(ctx: Context, log_roots: list[str] | None = None, *, remote_run_prober: Any = None) -> dict[str, Any]:
    """``orchidctl recover``: reconcile durable state with what survived a reboot or crash.

    ``remote_run_prober`` (the T3 engine's, under ``serve --t3-config``) confirms remote workers stopped; without it a
    task with an unconfirmed remote run is blocked with its checkout kept."""

    from supervisor.recovery import RecoveryBusyError, recover_after_restart

    roots = [Path(item) for item in (log_roots or [])] or [ctx.root / "journals", ctx.root / "logs"]
    try:
        report = recover_after_restart(
            ctx.store, log_roots=roots, boot_marker=ctx.root / "state" / "boot.json", remote_run_prober=remote_run_prober
        )
    except RecoveryBusyError as error:
        raise CliError("supervisor_running", str(error), EXIT_REFUSED) from None
    return report.to_json()


# --- supervisor construction ----------------------------------------------------------------


def context_provider_for(ctx: Context, project_id: str, *, env: Mapping[str, str] | None = None) -> Any:
    """The ContextOS provider the project's standing policy opts into, or ``None`` (the default).

    Read from the durable policy at call time (level-triggered), so ``orchidctl policy set`` takes effect on the
    next supervisor built, with no restart of the API. A project without a policy, or with
    ``context_provider.enabled: false``, gets ``None`` and the packet is exactly what it was.
    """

    from policy import PolicyStore
    from supervisor.contextos_provider import provider_from_policy

    record = PolicyStore(ctx.store).get(project_id)
    return None if record is None else provider_from_policy(record.policy, env=env)


def budget_guard_for(ctx: Context, project_id: str) -> Any:
    """The dollar budget guard of a project. Always on: the submission's ``budget.usd`` applies even with no policy, and
    the standing policy's ``budget.max_usd_per_task`` / ``max_usd_per_day`` cap it (read at call time, so level-triggered)."""

    from policy import BudgetGuard, PolicyStore

    record = PolicyStore(ctx.store).get(project_id)
    return BudgetGuard(ctx.store, None if record is None else record.policy.budget)


def scope_amendment_policy_for(ctx: Context, project_id: str) -> Any:
    """The project's scope-amendment policy, or ``None`` (the default: scope failures fail as before). Read at call
    time, so ``orchidctl policy set`` applies from the next supervisor built."""

    from policy import PolicyStore

    record = PolicyStore(ctx.store).get(project_id)
    return None if record is None else record.policy.scope_amendment


def scope_amendment_policy_source_for(ctx: Context, project_id: str) -> Any:
    """A zero-argument reader of the project's *current* scope-amendment policy, for the supervisor: read on every
    decision, so an owner's approval is judged against the policy of the moment it is committed (not the one in force
    when the supervisor was built, which may be hours old)."""

    return lambda: scope_amendment_policy_for(ctx, project_id)


def build_supervisor(
    ctx: Context, project_id: str, repo_path: str | Path, *, artifact_root: str | Path | None = None, **options: Any
) -> Any:
    """The one place a supervisor is constructed for a service-managed project.

    The project policy supplies the context provider, budget guard and integration override. Engine options
    are passed through unchanged. The API writes intake and leaves supervisor construction to the loop.
    """

    from policy import PolicyStore
    from supervisor.supervisor import TruthSliceSupervisor

    if "context_provider" in options:
        raise ValueError("context_provider comes from the project's standing policy, not from the caller")
    if "budget_guard" in options:
        raise ValueError("the budget guard comes from the project's standing policy, not from the caller")
    if "scope_amendment_policy" in options or "scope_amendment_policy_source" in options:
        raise ValueError("the scope-amendment policy comes from the project's standing policy, not from the caller")
    if "integration_mode" in options:
        raise ValueError("integration_mode comes from project configuration, not from the caller")
    policy = PolicyStore(ctx.store).get(project_id)
    return TruthSliceSupervisor(
        ctx.store,
        repo_path,
        artifact_root if artifact_root is not None else ctx.root / "artifacts" / project_id,
        context_provider=context_provider_for(ctx, project_id),
        budget_guard=budget_guard_for(ctx, project_id),
        scope_amendment_policy_source=scope_amendment_policy_source_for(ctx, project_id),
        integration_mode=None if policy is None else policy.policy.integration_mode,
        project_id=project_id,
        dependency_cache_root=ctx.root / "caches",
        **options,
    )


# --- policy ---------------------------------------------------------------------------------

POLICY_ACTOR = "operator"


def _policy_json(record: Any) -> dict[str, Any]:
    return {"kind": "policy", "schema_version": schema.SCHEMA_VERSION, **record.to_json()}


def policy_show(ctx: Context, project: str | None, *, history: bool = False) -> dict[str, Any]:
    """``orchidctl policy show``: the standing policy of one project (``policy: null`` when none), or all of them."""

    from policy import PolicyStore

    policies = PolicyStore(ctx.store)
    if project is None:
        document: dict[str, Any] = {
            "kind": "policy_list", "schema_version": schema.SCHEMA_VERSION,
            "policies": [record.to_json() for record in policies.list()],
        }
    else:
        record = policies.get(project)
        document = (
            _policy_json(record) if record is not None
            else {"kind": "policy", "schema_version": schema.SCHEMA_VERSION, "project_id": project, "policy": None,
                  "version": None, "sha256": None, "updated_at": None, "updated_by": None}
        )
    if history:
        document["history"] = policies.history(project)
    return document


def policy_set(ctx: Context, project: str, document: Any, *, reason: str | None = None) -> dict[str, Any]:
    from policy import PolicyError, PolicyStore

    try:
        return _policy_json(PolicyStore(ctx.store).set(project, document, actor=POLICY_ACTOR, reason=reason))
    except PolicyError as error:
        raise CliError("invalid_policy", "policy is invalid", EXIT_INVALID, details=error.errors) from None


def policy_clear(ctx: Context, project: str, *, reason: str | None = None) -> dict[str, Any]:
    from policy import PolicyStore

    cleared = PolicyStore(ctx.store).clear(project, actor=POLICY_ACTOR, reason=reason)
    return {"kind": "policy", "schema_version": schema.SCHEMA_VERSION, "project_id": project, "policy": None,
            "cleared": cleared}


# --- submit ---------------------------------------------------------------------------------


def derive_task_id(correlation_id: str, revision: int) -> str:
    """Deterministic task id for the idempotency key ``(correlation_id, revision)``."""

    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", correlation_id).strip("-._")
    if slug != correlation_id or not slug or len(slug) > 100 or ".." in slug:
        digest = hashlib.sha256(correlation_id.encode("utf-8", "surrogatepass")).hexdigest()[:8]
        slug = f"{(slug[:80].strip('-._') or 'task')}-{digest}".replace("..", ".")
    task_id = f"{slug}-r{revision}"
    if len(task_id) > _TASK_ID_MAX:
        # An enormous revision cannot overflow the 128-character id guard: derive a bounded id from a
        # digest of the whole idempotency key instead (ids that fit keep the readable form above).
        full = hashlib.sha256(f"{correlation_id}\0{revision}".encode("utf-8", "surrogatepass")).hexdigest()[:16]
        task_id = f"{(slug[:80].strip('-._') or 'task')}-{full}"
    return task_id


def has_unpaired_surrogate(value: Any) -> bool:
    """True if any string (or object key) in a decoded JSON value is not valid Unicode scalars."""

    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                return True
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _canonical_submission(document: Mapping[str, Any]) -> dict[str, Any]:
    """The document as stored: repo.url reduced to its credential-free canonical form."""

    stored = {key: value for key, value in document.items()}
    repo = dict(stored["repo"])
    repo["url"] = normalize_repo_url(repo["url"]).canonical
    stored["repo"] = repo
    return stored


def _branch_errors(repo: Mapping[str, Any]) -> list[str]:
    """``repo.default_branch``, when given, must equal ``repo.base_ref``. A task integrates into, and opens its pull
    request against, its submission's branch (``contracts.submission_branch``), so a base on one branch with
    integration into another would have the loop create or move the integration branch at the other branch's commit
    (docs/EXECUTION_API.md). Omitting ``default_branch`` is the same as naming ``base_ref``."""

    default, base = repo.get("default_branch"), repo.get("base_ref")
    if default is None or default == base:
        return []
    return [f"$.repo.default_branch: {default!r} differs from base_ref {base!r}; a task integrates into the branch "
            "it starts from: omit default_branch or set it to base_ref"]


def _semantic_errors(document: Mapping[str, Any]) -> list[str]:
    """Server-side checks the JSON Schema cannot express (contracts/README.md)."""

    errors: list[str] = _branch_errors(document.get("repo", {}))
    task = document.get("task", {})
    test_ids = [item.get("test_id") for item in task.get("required_tests", [])]
    for test_id in sorted({value for value in test_ids if test_ids.count(value) > 1}):
        errors.append(f"$.task.required_tests: duplicate test_id {test_id!r}")
    prohibited = task.get("prohibited_files", [])
    for owned in task.get("owned_files", []):
        if not _GLOB_CHARS & set(owned) and any(fnmatch.fnmatchcase(owned, pattern) for pattern in prohibited):
            errors.append(f"$.task.owned_files: {owned!r} is matched by a prohibited_files pattern")
    return errors


def _project_id(slug: str) -> str:
    if len(slug) <= 100:
        return slug
    return f"{slug[:80]}-{hashlib.sha256(slug.encode()).hexdigest()[:12]}"


def _title(objective: str) -> str:
    first = next((line.strip() for line in objective.splitlines() if line.strip()), "task")
    return first[:500]


def _commit_evidence(base_sha: str) -> list[dict[str, Any]]:
    return [{"kind": "commit", "id": "base_sha", "sha256": None, "git_sha": base_sha, "path": None}]


def receipt(ctx: Context, document: Any) -> dict[str, Any]:
    """Find the exact confirmed document. Neither correlation alone nor a derived id proves ownership."""
    if not isinstance(document, dict) or schema.validate(document, "task_submission") or has_unpaired_surrogate(document):
        raise CliError("invalid_submission", "Invalid receipt lookup", EXIT_INVALID)
    try:
        submission = _canonical_submission(document)
    except InvalidRepoUrlError as error:
        raise CliError("invalid_repo_url", str(error), EXIT_INVALID) from None
    task_id = derive_task_id(document["correlation_id"], document["revision"])
    task = _require_task(ctx, task_id)
    if task["contract"].get("execution_api") != submission:
        raise _submit_conflict(task_id)
    return task_document(ctx, task_id)


def submit(ctx: Context, document: Any) -> tuple[dict[str, Any], bool]:
    """Accept a ``task_submission``. Returns ``(task document, created)``.

    The mirror is fetched and ``base_ref``/``base_sha`` verified *before* anything is persisted,
    so a failed submit leaves no task behind. A replay of the same ``(correlation_id, revision)``
    with an identical document returns the existing task; a different document is refused.
    """

    errors = schema.validate(document, "task_submission") if isinstance(document, dict) else ["$: must be an object"]
    if not errors:
        errors = _semantic_errors(document)
    if not errors and has_unpaired_surrogate(document):
        errors = ["$: contains an unpaired UTF-16 surrogate (not valid Unicode text)"]
    if errors:
        raise CliError("invalid_submission", "submission does not satisfy execution-api.v1", EXIT_INVALID, errors)
    try:
        stored = _canonical_submission(document)
        normalized = normalize_repo_url(document["repo"]["url"])
    except InvalidRepoUrlError as error:
        raise CliError("invalid_repo_url", str(error), EXIT_INVALID) from None

    task_id = derive_task_id(document["correlation_id"], document["revision"])
    if not _TASK_ID_RE.fullmatch(task_id):  # before any repository or database change
        raise CliError("invalid_task_id", f"derived task id is not valid: {task_id[:64]!r}", EXIT_INVALID)
    contract = {"execution_api": stored}
    try:
        replayed = ctx.store.replay_intake(task_id, contract=contract)
    except IdempotencyConflictError:
        raise _submit_conflict(task_id) from None
    if replayed is not None:
        return task_document(ctx, task_id), False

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

    # One project per remote (its mirror, standing policy and budgets are keyed by it). Its ``default_branch`` is only
    # the first submission's: every task integrates into, and opens its pull request against, the branch its own
    # submission names (``contracts.submission_branch``, read from the stored submission by ``loop.ticket_for``).
    project_id = _project_id(normalized.slug)
    try:
        ctx.store.get_project(project_id)
    except NotFoundError:
        try:
            ctx.store.create_project(
                project_id,
                str(base.mirror_path),
                submission_branch(repo),
                metadata={"repo_url": base.repo_url, "mirror": True},
            )
        except sqlite3.IntegrityError:  # another submit registered the project first
            pass
    try:
        # Compare-or-insert is one store transaction: a concurrent submitter of the same key (another process, the CLI)
        # either wins and we compare against its contract, or loses the same way. The task stays DRAFT for the
        # supervisor's accept step.
        _, created = ctx.store.submit_intake(
            task_id,
            project_id,
            _title(document["task"]["objective"]),
            base.base_sha,
            contract=contract,
            max_retries=document["budget"]["attempts"] - 1,
            actor="orchidctl",
        )
    except IdempotencyConflictError:
        raise _submit_conflict(task_id) from None
    return task_document(ctx, task_id), created


def _submit_conflict(task_id: str) -> CliError:
    return CliError(
        "idempotency_conflict",
        f"task {task_id} already exists for this correlation_id and revision with a different document; "
        "bump `revision` to submit a changed contract",
        EXIT_REFUSED,
    )


def _find_task(ctx: Context, task_id: str, *, with_evidence: bool = False) -> dict[str, Any] | None:
    try:
        return ctx.store.get_task(task_id, with_evidence=True) if with_evidence else ctx.store.get_task(task_id)
    except NotFoundError:
        return None


# --- task documents -------------------------------------------------------------------------




def _require_task(ctx: Context, task_id: str, *, with_evidence: bool = False) -> dict[str, Any]:
    if not isinstance(task_id, str) or not _TASK_ID_RE.fullmatch(task_id):
        raise CliError("invalid_task_id", f"invalid task id {task_id!r}", EXIT_INVALID)
    task = _find_task(ctx, task_id, with_evidence=with_evidence)
    if task is None:
        raise CliError("not_found", f"task {task_id} not found", EXIT_NOT_FOUND)
    return task


def _incident(row: Mapping[str, Any]) -> dict[str, Any]:
    public = {k: row[k] for k in ("cause", "count", "first_at", "last_at", "retry_at", "progress_at")
              if row.get(k) is not None}
    return {**public, "escalated": bool(row["escalated"])}


def task_document(ctx: Context, task_id: str, *, history: bool = False) -> dict[str, Any]:
    """The ``task`` document (GET /v1/tasks/{id})."""

    from .evidence import projection
    task = _require_task(ctx, task_id, with_evidence=True)
    submission = task["contract"].get("execution_api", {})
    current = projection(task, history=history)
    attempts = [
        {
            "attempt_number": item["attempt_number"],
            "status": item["status"],
            "worker_id": item["worker_id"],
            "candidate_sha": current["sha_by_attempt"].get(item["attempt_number"]),
            "started_at": item["started_at"],
            "finished_at": item["finished_at"],
        }
        for item in task["attempts"]
    ]
    document: dict[str, Any] = {
        "schema_version": schema.SCHEMA_VERSION,
        "kind": "task",
        "task_id": task["id"],
        "project_id": task["project_id"],
        "title": task["title"],
        "revision": submission.get("revision", 1),
        "state": task["state"],
        "state_reason": task["state_reason"],
        "attempts": {"limit": task["max_retries"] + 1, "used": current["used"], "items": attempts},
        "allowance": current["allowance"],
        "candidate": current["candidate"],
        "candidate_status": current["candidate_status"],
        "last_verified": current["last_verified"],
        **({"history": current["history"]} if history else {}),
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
    }
    if amendments := task["evidence"]["amendments"]:
        latest = amendments[-1]
        earlier = [p for a in amendments[:-1] if a["status"] == "approved" for p in a["paths"]]
        document["scope_amendment"] = {
            "gate": latest["gate"], "paths": latest["paths"], "reason": latest["reason"] or "",
            "original": list(dict.fromkeys([*submission.get("task", {}).get("owned_files", []), *earlier])),
            "execution_id": latest["execution_id"], "candidate_sha": latest["candidate_sha"],
            "decision": latest["owner_decision"], "status": latest["status"],
            "decision_reason": latest["decision_reason"] or "",
        }
    if submission.get("budget"):
        from datetime import UTC, datetime
        from policy.budget import remaining_seconds
        budget = submission["budget"]
        remaining = remaining_seconds(task, datetime.now(UTC))
        document["budget_status"] = {"usd": budget.get("usd"), "remaining_seconds": remaining,
                                     "stop_reason": task["state_reason"] if str(task["state_reason"]).startswith("budget_exhausted") else None}
    if attempts := ctx.store.metered_attempts(task_id):
        document.setdefault("budget_status", {"usd": None, "remaining_seconds": None, "stop_reason": None})["metered_attempts"] = attempts
    if incidents := ctx.store.drive_incidents(task_id):
        document["drive_incident"] = _incident(incidents[0])
    if "correlation_id" in submission:
        document["correlation_id"] = submission["correlation_id"]
    gates = current["gates"]
    if gates:
        document["gates"] = gates
    plan = task["contract"].get("plan")
    if isinstance(plan, Mapping):  # a task of an approved plan (docs/PLANNER.md)
        from planner.store import PlanStore

        link = PlanStore(ctx.store).task_link(task_id) or {}
        document["plan"] = {"plan_id": plan["plan_id"], "node_id": plan["node_id"], "revision": plan["revision"],
                            "depends_on": list(task["dependencies"]),
                            "held": task["state"] == TaskState.DRAFT.value and not link.get("released_at")}
        if document["plan"]["held"] and link.get("hold_reason"):
            document["plan"]["hold_reason"] = link["hold_reason"]
    return document


def task_list(ctx: Context, *, project: str | None = None, state: str | None = None) -> dict[str, Any]:
    """``{"kind": "task_list", "tasks": [<task document>...]}`` (an orchidctl extension)."""

    if state is not None:
        state = state.upper()
        if state not in {member.value for member in TaskState}:
            raise CliError("invalid_state", f"unknown state {state!r}", EXIT_INVALID)
    tasks = ctx.store.list_tasks(project_id=project, state=state)
    return {"schema_version": schema.SCHEMA_VERSION, "kind": "task_list", "tasks": [task_document(ctx, t["id"]) for t in tasks]}


# --- events ---------------------------------------------------------------------------------


_TIMESTAMP_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?Z")
_CURSOR_RE = re.compile(r"[0-9]{1,18}")  # ASCII digits only; fits a signed 64-bit event sequence


def parse_cursor(value: str | None) -> int:
    if value is None or value == "":
        return 0
    if not _CURSOR_RE.fullmatch(value):
        raise CliError("invalid_cursor", f"invalid cursor {value!r}: expected the next_cursor of a previous page", EXIT_INVALID)
    return int(value)


def _provider_wait_extras(ctx: Context, event: Mapping[str, Any]) -> dict[str, Any]:
    """``reason_code`` and ``retry_at`` of a ``blocked`` event for a parked task (both optional in the contract).

    The supervisor journals ``provider_wait`` right after the transition; its ``retry_at`` is the provider's reset time
    (or the next backoff), so a client sees when the task will be resumed. Absent when no timestamp is known."""

    extras: dict[str, Any] = {"reason_code": "provider_wait"}
    for later in ctx.store.list_events(task_id=event["task_id"], after_sequence=event["sequence"], limit=3):
        if later["event_type"] == "provider_wait":
            details = later.get("details") or {}
            retry_at = details.get("retry_at") or next(
                (w.get("retry_at") or w.get("next_probe_at") for w in details.get("waiting_on", [])
                 if w.get("retry_at") or w.get("next_probe_at")), None)
            if isinstance(retry_at, str) and _TIMESTAMP_RE.fullmatch(retry_at):
                extras["retry_at"] = retry_at
            probes = [details.get("next_probe_at"), *(w.get("next_probe_at") for w in details.get("waiting_on", [])
                                                        if isinstance(w, dict))]
            valid = [t for t in probes if isinstance(t, str) and _TIMESTAMP_RE.fullmatch(t)]
            if valid:
                extras["next_probe_at"] = min(valid)
            break
        if later["event_type"] == "task_transitioned":
            break
    return extras


def _contract_event(ctx: Context, event: Mapping[str, Any], revision: int) -> dict[str, Any] | None:
    kind = event["event_type"]
    details = event.get("details") or {}
    reason = details.get("reason")
    if kind == "task_created":
        base = next((e.get("git_sha") for e in event["evidence"] if e.get("git_sha")), None)
        payload: dict[str, Any] = {"revision": revision}
        if base:
            payload["resolved_base_sha"] = base
        contract_type = "accepted"
    elif kind in {"task_transitioned", "task_claimed"} and event["from_state"] and event["to_state"]:
        target = event["to_state"]
        if target == "DONE":
            contract_type, payload = "done", {"summary": reason or "task completed"}
            if details.get("integration_mode") != "pull_request":
                integration = ctx.store.get_integration_result(event["task_id"])
                if integration and integration.get("integrated_sha") and _GIT_OID_RE.fullmatch(integration["integrated_sha"]):
                    payload["integrated_sha"] = integration["integrated_sha"]
        elif target in {"BLOCKED", "ESCALATED", "PROVIDER_WAIT"}:
            contract_type, payload = "blocked", {"reason": reason or target.lower()}
            if target == "PROVIDER_WAIT":
                payload.update(_provider_wait_extras(ctx, event))
            elif isinstance(reason, str) and reason.startswith("provider_wait_exhausted"):
                payload["reason_code"] = "provider_wait_exhausted"
            elif isinstance(reason, str) and reason.startswith("budget_exhausted"):
                payload["reason_code"] = "budget_cap"
            elif isinstance(reason, str) and reason.startswith("scope_amendment_denied"):
                payload["reason_code"] = "scope_amendment_denied"
            elif reason == HIGH_RISK_BLOCK_REASON:
                payload["reason_code"] = HIGH_RISK_BLOCK_REASON
            elif isinstance(reason, str) and reason.startswith(f"{REPOSITORY_CHECK_FAILED}:"):
                payload["reason_code"] = REPOSITORY_CHECK_FAILED
        elif target == "RETRYABLE":
            contract_type, payload = "failed", {"reason": reason or "attempt failed", "retryable": True}
        else:
            contract_type = "state_changed"
            payload = {"from": event["from_state"], "to": target, "reason": reason}
    elif kind in {"revision_requested", "revision_refused", "task_paused", "task_resumed", "cancel_requested",
                  "cancel_refused", "retry_requested", "retry_refused"} and event["to_state"]:
        contract_type = "state_changed"
        label = {"revision_requested": "revision requested", "revision_refused": "revision refused",
                 "task_paused": "task paused", "task_resumed": "task resumed",
                 "cancel_requested": "cancel requested", "cancel_refused": "cancel refused",
                 "retry_requested": "retry requested", "retry_refused": "retry refused"}[kind]
        payload = {"from": event["to_state"], "to": event["to_state"],
                   "reason": f"{label}: {reason}" if reason else label}
    elif kind in {"scope_amendment_requested", "scope_amendment_approved", "scope_amendment_denied"}:
        paths = details.get("paths")
        if not isinstance(paths, list) or not paths or not isinstance(details.get("amendment_id"), int):
            return None
        contract_type = kind
        payload = {"amendment_id": details["amendment_id"], "paths": list(paths), "source": details.get("source", "implicit")}
        if isinstance(details.get("reason"), str) and details["reason"]:
            payload["reason"] = details["reason"]
        if kind != "scope_amendment_requested":
            decided_by = {"kind": details.get("decided_by", "policy")}
            if isinstance(details.get("rule"), str) and details["rule"]:
                decided_by["rule"] = details["rule"]
            payload["decided_by"] = decided_by
            if isinstance(details.get("decision_reason"), str) and details["decision_reason"]:
                payload["decision_reason"] = details["decision_reason"]
    elif kind == "approval_required":
        if not isinstance(details.get("gate"), str) or not isinstance(details.get("summary"), str):
            return None
        contract_type = "approval_required"
        payload = {"gate": details["gate"], "summary": details["summary"], "decisions": list(details.get("decisions", ["approve", "reject"]))}
        if isinstance(details.get("reason_code"), str):
            payload["reason_code"] = details["reason_code"]
    elif kind in {"reviewer_selected", "reviewer_fallover", "reviewer_unavailable"} and isinstance(reason, str):
        # The reviewer chain (supervisor.review_fallback): which reviewer took the step, a fallover after a usage limit,
        # and the independence downgrade of a same-model last resort, as a REVIEW -> REVIEW change with its reason.
        contract_type = "state_changed"
        payload = {"from": "REVIEW", "to": "REVIEW", "reason": reason}
    elif kind == "drive_stalled" and event["from_state"] and isinstance(reason, str):
        contract_type = "state_changed"
        payload = {"from": event["from_state"], "to": event["from_state"], "reason": reason}
    elif kind == "test_selection" and isinstance(reason, str):
        state_name = "INTEGRATION" if details.get("stage") == "integration" else "SELF_TEST"
        contract_type = "state_changed"
        payload = {"from": state_name, "to": state_name, "reason": reason}
    elif kind in {"implementer_selected", "implementer_rerouted", "implementer_unavailable",
                  "implementer_checkpoint_failed"}:
        # Implementer routing (supervisor.implementation_routing): which implementer runs the attempt, a reroute from a
        # checkpoint after a provider limit, or why none could, as a RUNNING -> RUNNING change with its reason.
        contract_type = "state_changed"
        payload = {"from": "RUNNING", "to": "RUNNING",
                   "reason": reason if isinstance(reason, str) else kind.replace("_", " ")}
    elif kind == "provider_credits_exhausted" and isinstance(reason, str):
        # A provider is out of credit or over a spend cap; the reason says what to top up and how to say it was done.
        state = details.get("state") if details.get("state") in {"RUNNING", "REVIEW"} else "RUNNING"
        contract_type = "state_changed"
        payload = {"from": state, "to": state, "reason": reason}
    elif kind in {"pr_opened", "pr_updated"}:
        contract_type, payload = kind, dict(details)
    elif kind == "artifact_recorded":
        # Only artifacts with a content hash and a known size are announced; the rest stay internal.
        artifact_kind = _ARTIFACT_KINDS.get(details.get("artifact_kind"))
        sha256 = next((e.get("sha256") for e in event["evidence"] if e.get("sha256")), None)
        size = details.get("bytes")
        if artifact_kind is None or not sha256 or not isinstance(size, int) or isinstance(size, bool) or size < 0:
            return None
        contract_type, payload = "artifact", {"kind": artifact_kind, "sha256": sha256, "bytes": size}
    elif kind == "cost_recorded":
        usd = details.get("usd")
        provider, model = details.get("provider"), details.get("model")
        if (isinstance(usd, bool) or not isinstance(usd, (int, float)) or not math.isfinite(usd) or usd < 0
                or not isinstance(provider, str) or not _ALIAS_RE.fullmatch(provider)
                or not isinstance(model, str) or not _ALIAS_RE.fullmatch(model)):
            return None  # an unknown or malformed figure is not reported
        contract_type = "cost"
        payload = {"usd": float(usd), "provider": provider, "model": model}
        for field in ("input_tokens", "output_tokens"):
            if isinstance(details.get(field), int) and not isinstance(details[field], bool) and details[field] >= 0:
                payload[field] = details[field]
    elif kind == "test_rerun_verdict":
        # Never silent: a rerun's outcome is its own gate, ``test_rerun:<test id>`` (a new gate name inside the
        # existing payload shape, so strict v1 clients keep validating). ``passed`` means a rerun passed (a flaky
        # pass); ``failed`` means every rerun failed. ``report_sha256`` is the ``test_report`` artifact listing
        # every attempt.
        verdict, test_id = details.get("verdict"), details.get("test_id")
        if verdict not in {"flaky", "failed"} or not isinstance(test_id, str) or not test_id:
            return None
        contract_type = "gate_result"
        payload = {"gate": f"test_rerun:{test_id}", "status": "passed" if verdict == "flaky" else "failed"}
        if isinstance(details.get("report_sha256"), str):
            payload["report_sha256"] = details["report_sha256"]
    elif kind == "review_recorded":
        contract_type = "gate_result"
        payload = {"gate": "review", "status": _REVIEW_STATUS.get(details.get("verdict", ""), "blocked")}
    elif kind == "plan_status_changed" and event["task_id"] is None:
        # A plan's own event (docs/PLANNER.md): no task, a ``plan_id`` instead.
        payload = {key: details[key] for key in ("plan_id", "revision", "from", "to", "reason", "counts") if key in details}
        if not isinstance(payload.get("plan_id"), str) or not isinstance(payload.get("to"), str):
            return None
        return {
            "sequence": event["sequence"], "id": event["id"], "type": "plan_status_changed",
            "plan_id": payload["plan_id"], "timestamp": event["created_at"],
            "actor": _ACTOR_MAP.get(event["actor"], "system"), "payload": payload,
        }
    else:
        return None
    return {
        "sequence": event["sequence"],
        "id": event["id"],
        "type": contract_type,
        "task_id": event["task_id"],
        "timestamp": event["created_at"],
        "actor": _ACTOR_MAP.get(event["actor"], "system"),
        "payload": payload,
    }


def event_page(ctx: Context, task_id: str, since: int = 0) -> dict[str, Any]:
    """The ``event_page`` document (GET /v1/events?since=<cursor>), filtered to one task."""

    task = _require_task(ctx, task_id)
    revision = task["contract"].get("execution_api", {}).get("revision", 1)
    events = []
    last = since
    for raw in ctx.store.list_events(task_id=task_id, after_sequence=since):
        last = raw["sequence"]  # advance past events with no contract form too
        converted = _contract_event(ctx, raw, revision)
        if converted is not None:
            events.append(converted)
    cursor = str(last) if events or since else None
    return {"schema_version": schema.SCHEMA_VERSION, "kind": "event_page", "next_cursor": cursor, "events": events}


EVENT_PAGE_DEFAULT_LIMIT = 500
EVENT_PAGE_MAX_LIMIT = 1000


def global_event_page(
    ctx: Context, since: int = 0, *, task_id: str | None = None, limit: int = EVENT_PAGE_DEFAULT_LIMIT,
    plan_id: str | None = None, include_plans: bool = False,
) -> dict[str, Any]:
    """The ``event_page`` document for ``GET /v1/events?since=<cursor>``: the ordered log across all tasks.

    The cursor is the durable event sequence (a single total order). At most ``limit`` raw events are
    scanned per page, so ``next_cursor`` advances past events that have no contract form as well.

    Plans (docs/PLANNER.md) are opt-in, so the v1 feed keeps its shape (every event has a ``task_id``): ``plan_id``
    narrows the page to one plan's events and its tasks' events, and ``include_plans`` (``?include=plans``) adds every
    plan's ``plan_status_changed`` events to the unfiltered feed. Either returns a ``plan_event_page`` (plan.v1).
    """

    if plan_id is not None:
        if task_id is not None or include_plans:
            raise CliError("invalid_query", "plan_id excludes task_id and include=plans", EXIT_INVALID)
        from .plans import plan_event_page

        return plan_event_page(ctx, plan_id, since, limit=limit)
    if include_plans and task_id is not None:
        raise CliError("invalid_query", "include=plans applies to the unfiltered feed only", EXIT_INVALID)
    if not 1 <= limit <= EVENT_PAGE_MAX_LIMIT:
        raise CliError("invalid_limit", f"limit must be between 1 and {EVENT_PAGE_MAX_LIMIT}", EXIT_INVALID)
    if task_id is not None:
        _require_task(ctx, task_id)
    revisions: dict[str, int] = {}
    events: list[dict[str, Any]] = []
    last = since
    scanned = 0
    # Filter, order and LIMIT in SQL: only this page is read and decoded, however long the history is.
    for raw in ctx.store.list_events(task_id=task_id, after_sequence=since, limit=limit):
        scanned += 1
        last = raw["sequence"]
        revision = revisions.get(raw["task_id"])
        if revision is None:
            revision = revisions[raw["task_id"]] = (
                _find_task(ctx, raw["task_id"]) or {"contract": {}}
            )["contract"].get("execution_api", {}).get("revision", 1)
        converted = _contract_event(ctx, raw, revision)
        if converted is not None and (include_plans or "task_id" in converted):
            events.append(converted)
    cursor = str(last) if scanned or since else None
    kind = "plan_event_page" if include_plans else "event_page"
    return {"schema_version": schema.SCHEMA_VERSION, "kind": kind, "next_cursor": cursor, "events": events}


def is_terminal(ctx: Context, task_id: str) -> bool:
    return TaskState(_require_task(ctx, task_id)["state"]) in TERMINAL_STATES


# --- actions --------------------------------------------------------------------------------


def _latest_sequence(ctx: Context, task_id: str) -> int:
    return ctx.store.last_event_sequence(task_id)


def _digest(action: str, **fields: Any) -> str:
    import json

    return hashlib.sha256(json.dumps({"action": action, **fields}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _new_key() -> str:
    import uuid

    return f"cli-{uuid.uuid4().hex}"


def _from_ledger(ctx: Context, action: str, task_id: str, outcome: Mapping[str, Any]) -> dict[str, Any]:
    task = _require_task(ctx, task_id)
    return _action_result(action, task, outcome["accepted"], outcome.get("reason"), outcome["event_sequence"],
                          status=outcome.get("status"))


def cancel(ctx: Context, task_id: str, *, reason: str | None = None, idempotency_key: str | None = None,
           revision_key: str | None = None) -> dict[str, Any]:
    """The ``cancel`` action: write cancel intake. The supervisor applies or refuses it.

    ``accepted: true`` with ``status: "pending"`` means the intent is recorded and the task state is unchanged;
    the supervisor cancels the task (or refuses, ``status: "refused"``) at its next reconcile and the same key
    then reports that outcome. An already-cancelled task is ``status: "applied"``; a DONE task is refused.
    """

    _require_task(ctx, task_id)
    if reason is not None and not reason.strip():
        raise CliError("invalid_reason", "reason must be non-empty when provided", EXIT_INVALID)
    fields = {"revision_key": revision_key} if revision_key is not None else {}
    try:
        outcome = ctx.store.request_cancellation(
            task_id, idempotency_key=idempotency_key or _new_key(), request_sha256=_digest("cancel", reason=reason, **fields),
            reason=reason, revision_key=revision_key,
        )
    except IdempotencyConflictError as error:
        raise CliError("idempotency_conflict", str(error), EXIT_REFUSED) from None
    return _from_ledger(ctx, "cancel", task_id, outcome)


def revise(ctx: Context, task_id: str, *, feedback: str, idempotency_key: str | None = None) -> dict[str, Any]:
    """The ``revise`` action: write revise intake. The supervisor turns it into a new attempt.

    Accepted for DONE, BLOCKED and ESCALATED tasks; any other state is refused (``accepted: false``) with the
    allowed states in ``reason``. The task state does not change here. ``feedback`` is untrusted text.
    """

    _require_task(ctx, task_id)
    if not isinstance(feedback, str) or not feedback.strip():
        raise CliError("invalid_feedback", "feedback must be non-empty", EXIT_INVALID)
    if len(feedback) > 20000:
        raise CliError("invalid_feedback", "feedback is limited to 20000 characters", EXIT_INVALID)
    key = idempotency_key or _new_key()
    try:
        outcome = ctx.store.request_revision(
            task_id, idempotency_key=key, request_sha256=_digest("revise", feedback=feedback), feedback=feedback
        )
    except IdempotencyConflictError as error:
        raise CliError("idempotency_conflict", str(error), EXIT_REFUSED) from None
    return _from_ledger(ctx, "revise", task_id, outcome)


def retry(ctx: Context, task_id: str, *, reason: str | None = None, idempotency_key: str | None = None) -> dict[str, Any]:
    """The owner's ``retry`` action: write retry intake. The supervisor loop turns it into ``READY``.

    Accepted for BLOCKED and RETRYABLE tasks (``accepted: true``, ``status: "pending"``; the task state is unchanged
    until the loop reconciles it, then the same key reports ``applied`` or ``refused``). Any other state is refused with
    the allowed states in ``reason``. BLOCKED and ESCALATED stay human decisions: only the owner's call moves them.
    """

    _require_task(ctx, task_id)
    if reason is not None and not reason.strip():
        raise CliError("invalid_reason", "reason must be non-empty when provided", EXIT_INVALID)
    try:
        outcome = ctx.store.request_retry(
            task_id, idempotency_key=idempotency_key or _new_key(), request_sha256=_digest("retry", reason=reason),
            reason=reason,
        )
    except IdempotencyConflictError as error:
        raise CliError("idempotency_conflict", str(error), EXIT_REFUSED) from None
    return _from_ledger(ctx, "retry", task_id, outcome)


def approve(
    ctx: Context, task_id: str, *, gate: str, decision: str, reason: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """The owner's ``approve`` action on a ``scope_amendment:<id>`` gate (``approval_required``): write the decision as
    intake. The supervisor applies it (widens ``owned_files`` and continues, or blocks the task).

    ``accepted: true`` with ``status: "pending"`` means the answer is queued; the task state is unchanged until the
    supervisor reconciles it, and the same key then reports ``applied``. A gate that is not pending (decided, queued,
    unknown, or the task left SELF_TEST) is refused with the reason. Replaying the same key and body writes nothing.
    """

    _require_task(ctx, task_id)
    if not isinstance(gate, str) or not gate.startswith("scope_amendment:"):
        raise CliError("invalid_gate", f"unknown gate {gate!r}: only scope_amendment:<id> gates exist", EXIT_INVALID)
    if decision not in {"approve", "reject"}:
        raise CliError("invalid_decision", "decision must be approve or reject", EXIT_INVALID)
    if reason is not None and not reason.strip():
        raise CliError("invalid_reason", "reason must be non-empty when provided", EXIT_INVALID)
    try:
        outcome = ctx.store.request_scope_amendment_decision(
            task_id, gate=gate, decision=decision, idempotency_key=idempotency_key or _new_key(),
            request_sha256=_digest("approve", gate=gate, decision=decision, reason=reason), reason=reason,
        )
    except IdempotencyConflictError as error:
        raise CliError("idempotency_conflict", str(error), EXIT_REFUSED) from None
    return _from_ledger(ctx, "approve", task_id, outcome)


def hold(ctx: Context, task_id: str, *, paused: bool, reason: str | None = None,
         idempotency_key: str | None = None) -> dict[str, Any]:
    """The per-task ``pause`` / ``resume`` actions (intake only; see docs/EXECUTION_API.md)."""

    _require_task(ctx, task_id)
    if reason is not None and not reason.strip():
        raise CliError("invalid_reason", "reason must be non-empty when provided", EXIT_INVALID)
    action = "pause" if paused else "resume"
    try:
        outcome = ctx.store.set_task_hold(
            task_id, hold=paused, idempotency_key=idempotency_key or _new_key(),
            request_sha256=_digest(action, reason=reason), reason=reason,
        )
    except IdempotencyConflictError as error:
        raise CliError("idempotency_conflict", str(error), EXIT_REFUSED) from None
    return _from_ledger(ctx, action, task_id, outcome)


def _action_result(
    action: str, task: Mapping[str, Any], accepted: bool, reason: str | None, sequence: int, status: str | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema_version": schema.SCHEMA_VERSION,
        "kind": "action_result",
        "action": action,
        "task_id": task["id"],
        "accepted": accepted,
        "state": task["state"],
        "event_sequence": sequence,
    }
    if status:
        result["status"] = status
    if reason:
        result["reason"] = reason[:2000]
    return result


EXIT_NOT_IMPLEMENTED = EXIT_ERROR  # HTTP 501; the CLI never dispatches these actions
NOT_IMPLEMENTED_ACTIONS = {
    "approve": "only scope_amendment:<id> gates exist (the approval_required events Orchid emits); no other gate is implemented",
    "continue_review": "review-only continuation is not exposed through the Execution API yet",
}


def apply_action(ctx: Context, task_id: str, request: Any) -> dict[str, Any]:
    """``POST /v1/tasks/{id}/actions``: validate an ``action_request`` and dispatch it.

    ``cancel``, ``revise``, ``pause`` and ``resume`` write intake (cancellation or revision row, task hold) with
    an idempotency ledger; the supervisor makes every state change and no action starts work itself. Every other action the
    contract defines is refused with ``not_implemented`` after the request itself has been validated.
    """

    errors = schema.validate(request, "action_request") if isinstance(request, dict) else ["$: must be an object"]
    if errors:
        raise CliError("invalid_action", "action request does not satisfy execution-api.v1", EXIT_INVALID, errors)
    _require_task(ctx, task_id)
    action = request["action"]
    if action == "cancel":
        return cancel(ctx, task_id, reason=request.get("reason"), idempotency_key=request["idempotency_key"],
                      revision_key=request.get("revision_key"))
    if action == "revise":
        return revise(ctx, task_id, feedback=request["feedback"], idempotency_key=request["idempotency_key"])
    if action == "retry":
        return retry(ctx, task_id, reason=request.get("reason"), idempotency_key=request["idempotency_key"])
    if action == "approve" and request["gate"].startswith("scope_amendment:"):
        return approve(ctx, task_id, gate=request["gate"], decision=request["decision"],
                       reason=request.get("reason"), idempotency_key=request["idempotency_key"])
    if action in {"pause", "resume"}:
        return hold(ctx, task_id, paused=action == "pause", reason=request.get("reason"),
                    idempotency_key=request["idempotency_key"])
    raise CliError("not_implemented", f"action {action!r}: {NOT_IMPLEMENTED_ACTIONS[action]}", EXIT_NOT_IMPLEMENTED)


# --- capacity -------------------------------------------------------------------------------

_LIMIT_STATUS = {"rate_limit": "THROTTLED", "usage_window": "COOLDOWN", "credits_exhausted": "CREDITS_EXHAUSTED"}
_ALIAS_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _alias(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", value.lower()).strip("_")
    cleaned = cleaned if cleaned and cleaned[0].isalpha() else f"p_{cleaned}"
    return cleaned[:64] if _ALIAS_RE.fullmatch(cleaned[:64]) else "unknown"


def handoff_checks(ctx: Context, project_id: str, submission: Mapping[str, Any],
                   nodes: Any = ()) -> tuple[str, list[str]]:
    """The same publication and runner decisions for intake and a real draft's approval."""
    from policy import PolicyStore
    from supervisor.suites import eligibility

    record = PolicyStore(ctx.store).get(project_id)
    policy = record.policy if record else None
    mode = policy.integration_mode.value if policy and policy.integration_mode is not None else "unconfigured"
    publication = submission.get("publication")
    blockers = []
    edge = next(((parent, node["id"]) for node in nodes for parent in node.get("depends_on", [])), None)
    if edge and (mode == "pull_request" or publication in {"pull_request", "none"}):
        detail = "integrates through pull requests" if mode == "pull_request" else "cannot merge parent work under this publication setting"
        blockers.append(f"{edge[0]} → {edge[1]} needs the parent on its base. This project {detail}. "
                        "Use one bounded task or start the dependent task after verifying the parent's merge on the target branch.")
    if publication == "pull_request" and mode != "pull_request":
        blockers.append(f"Project {project_id} uses {mode}. Pull request publication requires a project configured for PRs. Keep local.")
    if mode == "pull_request" and publication not in {"pull_request", "none"}:
        blockers.append("Confirm publication permission for this pull request project before approval.")
    if mode == "pull_request" or publication in {"pull_request", "none"}:
        tests = (submission.get("task") or submission["task_defaults"])["required_tests"]
        if problem := eligibility(tests, policy, require_policy=publication == "pull_request" or mode == "pull_request"):
            blockers.append(problem)
    return mode, blockers


def preflight(ctx: Context, document: Any, *, loop: Any = None) -> dict[str, Any]:
    """Check the proposed contract without fetching a mirror, creating a task or calling a worker."""
    from . import plans
    if not isinstance(document, dict):
        raise CliError("invalid_submission", "Expected a submission", EXIT_INVALID)
    plan = document.get("kind") == "plan_submission"
    preview = document.get("kind") == "project_check"
    errors = (schema.validate(document, "plan_submission", contract="plan") if plan
              else schema.validate(document, "project_check" if preview else "task_submission"))
    if not errors and preview:
        document = {**document, "task": {"required_tests": document["required_tests"]}}
    if not errors:
        errors = _branch_errors(document["repo"]) if plan else _semantic_errors(document)
    if not errors and plan:
        probe = document.get("draft") or {"schema": "orchid.plan/v1", "nodes": [plans._PROBE_NODE]}
        check = plans.validate_draft(plans.derive_plan_id(document["correlation_id"]), document, probe, 1)
        errors.extend(e for e in check.errors if "draft" in document or "'probe'" not in e)
    if errors or has_unpaired_surrogate(document):
        raise CliError("invalid_submission", "Check the proposed contract", EXIT_INVALID, errors)
    try:
        project_id = _project_id(normalize_repo_url(document["repo"]["url"]).slug)
    except InvalidRepoUrlError as error:
        raise CliError("invalid_repo_url", str(error), EXIT_INVALID) from None
    mode, blockers = handoff_checks(ctx, project_id, document, (document.get("draft") or {}).get("nodes", []))
    active = loop is not None and loop.running() and ctx.store.get_control_mode()["mode"] == "RUNNING"
    if not active:
        blockers.append("The supervisor is paused or unavailable. Wait or keep local.")
    planner = False
    billing = "unconfirmed"
    if active:
        try:
            if plan and loop.planner_for:
                planner = loop.planner_for(ctx, project_id) is not None
            options = loop.options_for(ctx, project_id)
            gateway = options.get("gateway")
            if gateway is not None:
                routes = [(options.get(k), gateway.billing_mode(options.get(k)))
                          for k in ("implementation_provider", "review_provider")]
                modes = {mode for _, mode in routes}
                billing = next(iter(modes)) if len(modes) == 1 else "mixed"
                if any(mode not in {"subscription", "offline"} and not (
                        mode == "api" and gateway.approved_estimate(name, ctx.store, project_id))
                       for name, mode in routes):
                    blockers.append("Choose a verified unmetered route or approve estimated T3 spend in host and project policy.")
            elif options.get("configured_execution") is not None:
                billing = "selected at dispatch"
            else:
                billing = "offline"
        except Exception:
            blockers.append("Check the worker configuration for this project or keep local.")
    if plan and "draft" not in document and not planner:
        blockers.append("Planner unavailable for this project. Supply a draft or send one smaller task.")
    return {"schema_version": schema.SCHEMA_VERSION, "kind": "preflight", "project_id": project_id,
            "integration_mode": mode, "base_ref": document["repo"]["base_ref"], "planner": planner,
            "billing": billing, "blockers": blockers}


def capabilities_document(*, planner: bool = False, dispatch: bool = False) -> dict[str, Any]:
    """Use the loaded schema pair. A file deployment cannot change a running server's contract."""
    import hashlib
    import json

    def digest(document: Mapping[str, Any]) -> str:
        return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    return {
        "schema_version": schema.SCHEMA_VERSION, "kind": "capabilities",
        "contracts": {"execution": digest(schema.load_schema()), "plan": digest(schema.load_plan_schema())},
        "features": ["task", "publication", "revise", "revision_receipts", "revision_withdrawal", "retry", "pause", "resume", "approve", "scope_amendment", "scope_snapshot",
                     "candidate_evidence", "dispatch_status", "preflight", "attempt_budget", "bounded_spend", "wall_clock", "events_by_task", "task_receipts", "plan_draft", "plan_generate", "plan_actions", "cancel"],
        "planner": planner, "dispatch": dispatch,
    }


def _dispatch_snapshot(ctx, loop, providers, next_probe):
    """Observe without calling pending(), which may itself reconcile a fault."""
    from contracts.limits import format_utc, parse_utc
    from .loop import DRIVEN_STATES

    phase, active, updated = loop.activity if loop else ("offline", None, None)
    live = bool(loop and loop.running())
    control = ctx.store.get_control_mode()["mode"]
    now = loop.now() if loop else None
    waiting = len(ctx.store.list_tasks(state=TaskState.PROVIDER_WAIT))
    review_enabled = getattr(loop, "review_enabled", None)
    held = review_enabled is not None and not review_enabled()
    queued = [row for row, cancelling in ctx.store.drive_candidates(DRIVEN_STATES)
              if row["id"] != active and (cancelling or row["state"] != "REVIEW" or not held)]
    if active:
        row = ctx.store.get_task(active)
        phase = row["state"].lower() if row else phase
    age = None
    if queued and now:
        age = max(0, int((now - min(parse_utc(row["created_at"]) for row in queued)).total_seconds()))
    if control != "RUNNING":
        state = control.lower()
    elif not live:
        state = "offline"
    elif phase in ("fault", "starting"):
        state = phase
    elif phase != "idle":
        state = "busy"
    elif updated is None or (now - updated).total_seconds() > max(30, loop.interval * 3):
        state = "stale"
    elif waiting and not any(p["status"] == "READY" for p in providers):
        state = "provider_wait"
    elif queued:
        state = "queued"
    else:
        state = "idle"
    return {"status": state, "can_start": state == "idle", "parallelism": 1, "loop_running": live,
            "stage": phase, "task_id": active, "heartbeat": format_utc(updated) if updated else None,
            "queued": len(queued), "oldest_request_seconds": age, "provider_wait": waiting,
            "next_probe_at": format_utc(next_probe) if next_probe else None}


def capacity_document(ctx: Context, *, slots_total: int = 1, loop: Any = None) -> dict[str, Any]:
    """The ``capacity`` document (GET /v1/capacity): worker slots and the live provider-availability tracker.

    Tracker rows are keyed ``(provider, account)``, so ``engine`` is reported as ``tracker`` (the tracker does
    not record one). ``unknown`` rows that name no probe time cannot be expressed and are omitted.
    """

    from contracts.limits import format_utc
    from state.availability import AvailabilityStore

    if slots_total < 1:
        raise CliError("invalid_slots", "slots_total must be at least 1", EXIT_INVALID)
    running = len(ctx.store.list_tasks(state=TaskState.RUNNING))
    store = AvailabilityStore(ctx.store)
    providers: list[dict[str, Any]] = []
    next_probe = None
    for record in store.list_records():
        if record.status.value != "available" and record.next_probe_at:
            next_probe = min(next_probe, record.next_probe_at) if next_probe else record.next_probe_at
        entry: dict[str, Any] = {
            "key": {"engine": "tracker", "provider": _alias(record.provider), "account": record.account[:128] or "default"},
            "probe_count": record.probe_count,
        }
        if record.last_probe_at:
            entry["last_probe_at"] = format_utc(record.last_probe_at)
        state = record.status.value
        if state == "available":
            entry["status"] = "READY"
        elif state == "limited" or state == "credits_exhausted":
            kind = record.limit_kind.value if record.limit_kind else state
            retry = record.retry_at or record.next_probe_at
            if retry is None:
                continue
            entry.update(status=_LIMIT_STATUS.get(kind, "COOLDOWN"), reason_code=_alias(record.reason or kind),
                         retry_at=format_utc(retry))
        else:
            if record.next_probe_at is None:
                continue
            entry.update(status="CIRCUIT_OPEN", reason_code=_alias(record.reason or "probe_failed"),
                         retry_at=format_utc(record.next_probe_at))
        providers.append(entry)
    dispatch = _dispatch_snapshot(ctx, loop, providers, next_probe)
    running = max(running, int(dispatch["task_id"] is not None))
    incidents = {row["subject"][1:]: _incident(row) for row in ctx.store.drive_incidents()
                 if row["subject"] in (":plans", ":waits")}
    return {
        **({"reconcilers": incidents} if incidents else {}),
        "schema_version": schema.SCHEMA_VERSION,
        "kind": "capacity",
        "observed_at": format_utc(store.now()),
        "workers": {"slots_total": slots_total, "slots_free": int(dispatch["can_start"] and not running), "running": running},
        "dispatch": dispatch,
        "providers": providers,
    }


def set_control(ctx: Context, mode: str, *, reason: str | None = None) -> dict[str, Any]:
    """``pause``/``resume``: Orchid's global control mode (an orchidctl extension document)."""

    if reason is not None and not reason.strip():
        raise CliError("invalid_reason", "reason must be non-empty when provided", EXIT_INVALID)
    control = ctx.store.set_control_mode(mode, reason=reason, actor="operator")
    return {"schema_version": schema.SCHEMA_VERSION, "kind": "control_mode", **control}


def topped_up(ctx: Context, provider: str, account: str | None = None) -> dict[str, Any]:
    """The owner's "I've topped up" for a provider that ran out of credit: its ``credits_exhausted`` records become
    available, so waiting tasks are released at the next reconcile pass and routing may pick it again.

    ``provider`` is a tracker provider (``orchidctl capacity``). A T3 instance has two forms of record, the provider alias
    ``t3-<instance>`` (what a parked task waits on) and the per-model ``t3/<instance>/<model>`` (what routing reads); a
    top-up of either form (``t3-<instance>`` with or without an account, or ``t3`` with ``<instance>/<model>``) clears both
    for that instance, so its waiting tasks are released and routing may pick it again. Nothing is probed: there is no
    free way to check."""

    from state.availability import AvailabilityStore

    if not isinstance(provider, str) or not provider.strip():
        raise CliError("invalid_provider", "provider must be non-empty", EXIT_INVALID)
    store = AvailabilityStore(ctx.store)
    changed = store.confirm_topped_up(provider, account)
    instances: set[str] = set()
    if provider.startswith("t3-"):
        instances.add(provider[len("t3-"):])
    elif provider == "t3":
        instances.update(
            record.account.split("/", 1)[0] for record in changed if "/" in record.account
        )
        if account is not None and "/" in account:
            instances.add(account.split("/", 1)[0])
    for instance in sorted(instances):
        for record in store.list_records():
            if record.provider == "t3" and record.account.startswith(f"{instance}/"):
                changed += store.confirm_topped_up("t3", record.account)
        if provider != f"t3-{instance}" or account is not None:
            changed += store.confirm_topped_up(f"t3-{instance}")
    return {
        "schema_version": schema.SCHEMA_VERSION, "kind": "topped_up", "provider": provider,
        "released": [f"{record.provider}/{record.account}" for record in changed],
    }


def provider_wait_tick(ctx: Context) -> dict[str, Any]:
    """Delegate to the existing ``orchid-state provider-wait-tick`` implementation."""

    from state.cli import _provider_wait_tick

    return {"schema_version": schema.SCHEMA_VERSION, "kind": "provider_wait_tick", **_provider_wait_tick(ctx.store, None)}
