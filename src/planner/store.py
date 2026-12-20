"""Durable plans (migration 0009; docs/PLANNER.md) over ``state.StateStore``.

Every write is one ``StateStore`` transaction (``BEGIN IMMEDIATE``); task creation, dependency edges and transitions go
through the store's own methods, composed inside it, so the transition table and the dependency check stay the store's.
Plan events are rows of the ordinary ``events`` table with no ``task_id`` (``plan_status_changed``).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from state import IdempotencyConflictError, NotFoundError, StateStore, TaskState
from state.store import ValidationError

from .model import (
    DEPENDENCY_NOT_INTEGRATED,
    EXECUTING_STATUSES,
    REVISABLE_STATUSES,
    DraftCheck,
    child_submission,
    child_task_id,
    node_order,
    plain,
)

ACTOR = "planner"
EVENT = "plan_status_changed"
# Task states a dependent can never get past without the owner: its dependents are blocked.
FAILED_STATES = frozenset({TaskState.BLOCKED.value, TaskState.ESCALATED.value, TaskState.CANCELLED.value})


class PlanNotFound(NotFoundError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def rollup(tasks: Sequence[Mapping[str, Any]]) -> tuple[str, dict[str, int], Mapping[str, Any] | None]:
    """``(status, counts, first blocking task)`` of a plan's tasks: DONE when all are; BLOCKED when one needs the owner
    (BLOCKED, ESCALATED or CANCELLED), or a held task cannot be released because its dependencies' work is not on the
    integration branch; RUNNING otherwise. A held task (DRAFT) counts as ``waiting``."""

    counts = {"total": len(tasks), "done": 0, "active": 0, "waiting": 0, "blocked": 0}
    blocking = None
    for task in tasks:
        state = task["state"]
        if state == TaskState.DONE.value:
            counts["done"] += 1
        elif state == TaskState.DRAFT.value:
            counts["waiting"] += 1
            if str(task.get("hold_reason") or "").startswith(DEPENDENCY_NOT_INTEGRATED + ":"):
                blocking = blocking or task
        elif state in FAILED_STATES:
            counts["blocked"] += 1
            blocking = blocking or task
        else:
            counts["active"] += 1
    if counts["total"] and counts["done"] == counts["total"]:
        return "DONE", counts, None
    if blocking is not None:
        return "BLOCKED", counts, blocking
    return "RUNNING", counts, None


class PlanSchemaError(RuntimeError):
    """The database's planner tables predate the final migration 0009 (a development build of the planner)."""


# Columns migration 0009 must have created. 0009 changed in place while the planner was unreleased: a database migrated
# by an early build of the branch has the tables without these, and no later migration adds them.
_REQUIRED_COLUMNS = {"plan_tasks": {"released_at", "hold_reason"}}


def check_schema(store: StateStore) -> None:
    """Refuse, with a clear message, a database whose planner tables are not the final migration 0009's. Checked once
    per ``StateStore``; a database without the planner tables at all is left to the ordinary migration check."""

    if getattr(store, "_plan_schema_checked", False):
        return
    conn = store._connect()
    try:
        for table, required in _REQUIRED_COLUMNS.items():
            columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            if columns and not required <= columns:
                raise PlanSchemaError(
                    f"table {table} lacks {', '.join(sorted(required - columns))}: this database was migrated by a "
                    "pre-release build of the planner (migration 0009 changed before release). Rebuild the database: "
                    "move it aside and run `orchidctl init`"
                )
    finally:
        conn.close()
    store._plan_schema_checked = True  # type: ignore[attr-defined]


class PlanStore:
    def __init__(self, store: StateStore) -> None:
        self.store = store
        check_schema(store)

    # --- reads ------------------------------------------------------------------------------------------------

    def _row(self, conn: sqlite3.Connection, plan_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
        if row is None:
            raise PlanNotFound(f"plan {plan_id} does not exist")
        return row

    def _revisions(self, conn: sqlite3.Connection, plan_id: str) -> list[dict[str, Any]]:
        return [
            {
                "revision": row["revision"], "source": row["source"], "status": row["status"],
                "owner_notes": row["owner_notes"],
                "draft": json.loads(row["draft_json"]) if row["draft_json"] else None,
                "warnings": json.loads(row["warnings_json"]), "reason": row["reason"],
                "generation_attempts": row["generation_attempts"], "created_at": row["created_at"],
                "decided_at": row["decided_at"],
            }
            for row in conn.execute(
                "SELECT * FROM plan_revisions WHERE plan_id = ? ORDER BY revision", (plan_id,)
            )
        ]

    def _tasks(self, conn: sqlite3.Connection, plan_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            """SELECT p.node_id, p.task_id, p.revision, p.released_at, p.hold_reason, t.state, t.state_reason,
                      t.base_sha, t.version
                 FROM plan_tasks AS p JOIN tasks AS t ON t.id = p.task_id
                WHERE p.plan_id = ? ORDER BY t.created_at, p.task_id""",
            (plan_id,),
        ).fetchall()
        result = []
        for row in rows:
            deps = [
                dep["depends_on_task_id"]
                for dep in conn.execute(
                    "SELECT depends_on_task_id FROM task_dependencies WHERE task_id = ? ORDER BY depends_on_task_id",
                    (row["task_id"],),
                )
            ]
            result.append({**dict(row), "depends_on": deps})
        return result

    def _plan(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "plan_id": row["id"], "project_id": row["project_id"], "correlation_id": row["correlation_id"],
            "submission": json.loads(row["submission_json"]), "submission_sha256": row["submission_sha256"],
            "base_sha": row["base_sha"], "status": row["status"], "status_reason": row["status_reason"],
            "revision": row["revision"], "approved_revision": row["approved_revision"], "version": row["version"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "revisions": self._revisions(conn, row["id"]), "tasks": self._tasks(conn, row["id"]),
        }

    def get(self, plan_id: str) -> dict[str, Any]:
        conn = self.store._connect()
        try:
            return self._plan(conn, self._row(conn, plan_id))
        finally:
            conn.close()

    def find(self, plan_id: str) -> dict[str, Any] | None:
        try:
            return self.get(plan_id)
        except PlanNotFound:
            return None

    def list(self, *, status: str | None = None, statuses: Sequence[str] | None = None) -> list[dict[str, Any]]:
        wanted = list(statuses or ([status] if status else []))
        statement = "SELECT * FROM plans"
        if wanted:
            statement += f" WHERE status IN ({', '.join('?' for _ in wanted)})"
        statement += " ORDER BY created_at, id"
        conn = self.store._connect()
        try:
            return [self._plan(conn, row) for row in conn.execute(statement, wanted).fetchall()]
        finally:
            conn.close()

    def task_link(self, task_id: str) -> dict[str, Any] | None:
        """The ``plan_tasks`` row of a plan task (``released_at``, ``hold_reason`` ...), or ``None``."""

        conn = self.store._connect()
        try:
            row = conn.execute("SELECT * FROM plan_tasks WHERE task_id = ?", (task_id,)).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def is_released(self, task_id: str) -> bool:
        """Whether the executor released this plan task to the supervisor (its dependencies were all DONE)."""

        conn = self.store._connect()
        try:
            row = conn.execute("SELECT released_at FROM plan_tasks WHERE task_id = ?", (task_id,)).fetchone()
            return row is not None and row["released_at"] is not None
        finally:
            conn.close()

    def list_events(
        self, plan_id: str, *, after_sequence: int = 0, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """The plan's own events and every event of its tasks, in the global order."""

        statement = (
            "SELECT * FROM events WHERE sequence > ? AND ("
            " (task_id IS NULL AND event_type = ? AND json_extract(details_json, '$.plan_id') = ?)"
            " OR task_id IN (SELECT task_id FROM plan_tasks WHERE plan_id = ?)) ORDER BY sequence"
        )
        params: list[Any] = [int(after_sequence), EVENT, plan_id, plan_id]
        if limit is not None:
            statement += " LIMIT ?"
            params.append(int(limit))
        conn = self.store._connect()
        try:
            return [self.store._event_from_row(row) for row in conn.execute(statement, params)]
        finally:
            conn.close()

    # --- writes -----------------------------------------------------------------------------------------------

    def _event(
        self, conn: sqlite3.Connection, row: Mapping[str, Any], *, revision: int, from_status: str | None,
        to_status: str, reason: str | None, actor: str, counts: Mapping[str, int] | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "plan_id": row["id"], "revision": revision, "from": from_status, "to": to_status, "reason": reason,
        }
        if counts is not None:
            details["counts"] = dict(counts)
        self.store._append_event(
            conn, task_id=None, event_type=EVENT, from_state=None, to_state=None, actor=actor,
            evidence=[{"kind": "commit", "id": "plan_base_sha", "sha256": None, "git_sha": row["base_sha"],
                       "path": None}],
            details=details,
        )

    def _set_status(
        self, conn: sqlite3.Connection, plan_id: str, status: str, *, reason: str | None, actor: str,
        revision: int | None = None, approved_revision: int | None = None, counts: Mapping[str, int] | None = None,
    ) -> None:
        row = self._row(conn, plan_id)
        new_revision = revision if revision is not None else row["revision"]
        conn.execute(
            "UPDATE plans SET status = ?, status_reason = ?, revision = ?, approved_revision = COALESCE(?, approved_revision),"
            " version = version + 1, updated_at = ? WHERE id = ?",
            (status, reason, new_revision, approved_revision, _now(), plan_id),
        )
        self._event(conn, row, revision=new_revision, from_status=row["status"], to_status=status, reason=reason,
                    actor=actor, counts=counts)

    def create(
        self, *, plan_id: str, project_id: str, correlation_id: str, submission: Mapping[str, Any],
        submission_sha256: str, base_sha: str, check: DraftCheck | None, owner_notes: str | None,
        actor: str = "operator",
    ) -> tuple[dict[str, Any], bool]:
        """Insert the plan (revision 1: a validated manual draft, or a request for the plan role) or replay it.

        Returns ``(plan, created)``; the same ``correlation_id`` with another document is an idempotency conflict."""

        def operation(conn: sqlite3.Connection) -> tuple[dict[str, Any], bool]:
            existing = conn.execute("SELECT * FROM plans WHERE correlation_id = ?", (correlation_id,)).fetchone()
            if existing is None:
                existing = conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
            if existing is not None:
                if existing["submission_sha256"] != submission_sha256 or existing["correlation_id"] != correlation_id:
                    raise IdempotencyConflictError(
                        f"plan {existing['id']} already exists for this correlation_id with a different document"
                    )
                return self._plan(conn, existing), False
            now = _now()
            status = "DRAFT" if check is not None else "GENERATING"
            conn.execute(
                "INSERT INTO plans(id, project_id, correlation_id, submission_json, submission_sha256, base_sha, status,"
                " revision, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (plan_id, project_id, correlation_id, _dumps(plain(submission)), submission_sha256, base_sha, status,
                 now, now),
            )
            conn.execute(
                "INSERT INTO plan_revisions(plan_id, revision, source, status, owner_notes, draft_json, warnings_json,"
                " created_at) VALUES (?, 1, ?, ?, ?, ?, ?, ?)",
                (plan_id, "manual" if check is not None else "model", "draft" if check is not None else "generating",
                 owner_notes, _dumps(check.draft) if check is not None else None,
                 _dumps(check.warnings if check is not None else []), now),
            )
            row = self._row(conn, plan_id)
            self._event(conn, row, revision=1, from_status=None, to_status=status,
                        reason="plan submitted" if check is not None else "plan requested", actor=actor)
            return self._plan(conn, row), True

        return self.store._write(operation)

    # --- generation (the plan role, driven by the loop) -----------------------------------------------------------

    def planner_wait(self, plan_id: str, revision: int, reason: str | None) -> bool:
        """One visible wait per missing role, without consuming a generation attempt."""
        def operation(conn: sqlite3.Connection) -> bool:
            row = self._row(conn, plan_id)
            if row["status"] != "GENERATING" or row["revision"] != revision or row["status_reason"] == reason:
                return False
            if reason is None and not str(row["status_reason"]).startswith("planner_unavailable"):
                return False
            self._set_status(conn, plan_id, "GENERATING", reason=reason, actor=ACTOR)
            return True
        return self.store._write(operation)

    def begin_generation(self, plan_id: str, revision: int, *, max_attempts: int) -> int | None:
        """Count one plan-role run of a GENERATING revision, durably, before it starts. Returns the attempt number, or
        ``None`` when there is nothing to run (no longer GENERATING, another revision, or its attempts are spent)."""

        def operation(conn: sqlite3.Connection) -> int | None:
            row = self._row(conn, plan_id)
            if row["status"] != "GENERATING" or row["revision"] != revision:
                return None
            attempts = conn.execute(
                "SELECT generation_attempts FROM plan_revisions WHERE plan_id = ? AND revision = ?", (plan_id, revision)
            ).fetchone()["generation_attempts"]
            if attempts >= max_attempts:
                return None
            conn.execute(
                "UPDATE plan_revisions SET generation_attempts = generation_attempts + 1 WHERE plan_id = ? AND revision = ?",
                (plan_id, revision),
            )
            return attempts + 1

        return self.store._write(operation)

    def finish_generation(
        self, plan_id: str, revision: int, *, check: DraftCheck | None, reason: str | None, actor: str = ACTOR
    ) -> bool:
        """GENERATING -> DRAFT with the validated draft, or -> FAILED with ``reason``. False if the plan moved on."""

        def operation(conn: sqlite3.Connection) -> bool:
            row = self._row(conn, plan_id)
            if row["status"] != "GENERATING" or row["revision"] != revision:
                return False
            now = _now()
            if check is not None and check.ok:
                conn.execute(
                    "UPDATE plan_revisions SET status = 'draft', draft_json = ?, warnings_json = ?, reason = NULL"
                    " WHERE plan_id = ? AND revision = ?",
                    (_dumps(check.draft), _dumps(check.warnings), plan_id, revision),
                )
                self._set_status(conn, plan_id, "DRAFT", reason="draft ready for approval", actor=actor)
            else:
                text = (reason or "plan generation failed")[:2000]
                conn.execute(
                    "UPDATE plan_revisions SET status = 'failed', reason = ?, decided_at = ? WHERE plan_id = ? AND revision = ?",
                    (text, now, plan_id, revision),
                )
                self._set_status(conn, plan_id, "FAILED", reason=text, actor=actor)
            return True

        return self.store._write(operation)

    # --- the owner's decisions ------------------------------------------------------------------------------------

    def decide(
        self, plan_id: str, *, action: str, revision: int, idempotency_key: str, request_sha256: str,
        notes: str | None = None, check: DraftCheck | None = None, actor: str = "operator",
        approve_refusal: str | None = None,
    ) -> dict[str, Any]:
        """``approve`` / ``reject`` / ``revise`` the current revision. Returns ``{accepted, reason, replayed}``.

        ``approve_refusal`` is a reason the caller found to refuse an approval (a pull-request project and a plan with
        dependency edges); it is recorded like any other refusal.

        Approval creates every task (DRAFT, held), its dependency edges and the ``plan_tasks`` rows in the same
        transaction: all of them or none. A decision on another revision than the current one is refused, so an owner
        never approves a draft they did not see."""

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            row = self._row(conn, plan_id)
            ledger = conn.execute(
                "SELECT * FROM plan_action_ledger WHERE plan_id = ? AND idempotency_key = ?", (plan_id, idempotency_key)
            ).fetchone()
            if ledger is not None:
                if ledger["request_sha256"] != request_sha256:
                    raise IdempotencyConflictError(
                        f"idempotency key {idempotency_key!r} was already used for a different plan action"
                    )
                return {**json.loads(ledger["result_json"]), "replayed": True}
            try:
                # A savepoint: an approval that cannot create its tasks writes none of them, and is recorded as refused.
                result = self.store._write(lambda inner: self._decide(
                    inner, row, action=action, revision=revision, notes=notes, check=check, actor=actor,
                    approve_refusal=approve_refusal,
                ))
            except ValidationError as error:
                result = {"accepted": False, "reason": str(error)}
            after = self._row(conn, plan_id)
            result = {**result, "status": after["status"], "revision": after["revision"]}  # as decided, for a replay
            # Accepted or refused, the outcome is recorded: a replay of the key returns it and decides nothing again.
            conn.execute(
                "INSERT INTO plan_action_ledger(plan_id, idempotency_key, action, request_sha256, result_json,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (plan_id, idempotency_key, action, request_sha256, _dumps(result), _now()),
            )
            return {**result, "replayed": False}

        return self.store._write(operation)

    def _decide(
        self, conn: sqlite3.Connection, row: sqlite3.Row, *, action: str, revision: int, notes: str | None,
        check: DraftCheck | None, actor: str, approve_refusal: str | None = None,
    ) -> dict[str, Any]:
        plan_id, current = row["id"], row["revision"]
        status = self._row(conn, plan_id)["status"]
        if revision != current:
            return {"accepted": False, "reason": f"revision {revision} is not the current revision ({current})"}
        now = _now()
        if action in {"approve", "reject"}:
            # A plan stuck in GENERATING (no planner, a slow one) can be rejected; a late planner result is dropped.
            allowed = {"DRAFT", "GENERATING"} if action == "reject" else {"DRAFT"}
            if status not in allowed:
                if action == "approve" and status in EXECUTING_STATUSES and row["approved_revision"] == revision:
                    return {"accepted": True, "reason": "already approved"}
                if action == "reject" and status == "REJECTED":
                    return {"accepted": True, "reason": "already rejected"}
                return {"accepted": False,
                        "reason": f"cannot {action} a plan in status {status}; it needs " + " or ".join(sorted(allowed))}
            if action == "approve" and approve_refusal:
                return {"accepted": False, "reason": approve_refusal}
            if action == "reject":
                conn.execute(
                    "UPDATE plan_revisions SET status = 'rejected', reason = ?, decided_at = ? WHERE plan_id = ? AND revision = ?",
                    (notes, now, plan_id, revision),
                )
                self._set_status(conn, plan_id, "REJECTED", reason=notes or "rejected by the owner", actor=actor)
                return {"accepted": True, "reason": "rejected"}
            self._materialize(conn, row, revision)
            conn.execute(
                "UPDATE plan_revisions SET status = 'approved', decided_at = ? WHERE plan_id = ? AND revision = ?",
                (now, plan_id, revision),
            )
            self._set_status(conn, plan_id, "APPROVED", reason="approved by the owner", actor=actor,
                             approved_revision=revision)
            return {"accepted": True, "reason": "approved; the supervisor loop starts the tasks whose dependencies are done"}
        # revise
        manual = check is not None
        if status == "GENERATING" and not manual:
            return {"accepted": False,
                    "reason": "the plan role is still generating this revision; revise it with a hand-written draft, "
                              "or reject it first"}
        if status not in REVISABLE_STATUSES and status != "GENERATING":
            return {"accepted": False,
                    "reason": f"cannot revise a plan in status {status}; revise needs one of: "
                              + ", ".join(sorted(REVISABLE_STATUSES | {"GENERATING"}))
                              + " (GENERATING only with a hand-written draft)"}
        new_revision = current + 1
        if status in {"DRAFT", "GENERATING"}:
            conn.execute(
                "UPDATE plan_revisions SET status = 'superseded', decided_at = ? WHERE plan_id = ? AND revision = ?",
                (now, plan_id, current),
            )
        conn.execute(
            "INSERT INTO plan_revisions(plan_id, revision, source, status, owner_notes, draft_json, warnings_json,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (plan_id, new_revision, "manual" if manual else "model", "draft" if manual else "generating", notes,
             _dumps(check.draft) if manual else None, _dumps(check.warnings if manual else []), now),
        )
        target = "DRAFT" if manual else "GENERATING"
        self._set_status(conn, plan_id, target, reason=f"revision {new_revision} requested by the owner", actor=actor,
                         revision=new_revision)
        return {"accepted": True, "reason": f"revision {new_revision} " + ("drafted" if manual else "queued for the plan role")}

    def _materialize(self, conn: sqlite3.Connection, row: sqlite3.Row, revision: int) -> None:
        plan_id = row["id"]
        draft = json.loads(conn.execute(
            "SELECT draft_json FROM plan_revisions WHERE plan_id = ? AND revision = ?", (plan_id, revision)
        ).fetchone()["draft_json"])
        submission = json.loads(row["submission_json"])
        # A model may omit an instruction. Bind the approved round's owner notes to every child verbatim.
        notes = [entry["owner_notes"] for entry in self._revisions(conn, plan_id)
                 if entry["revision"] <= revision and entry.get("owner_notes")]
        if notes:
            submission["owner_notes"] = "\n\n".join(notes)
        attempts = int(submission["budget"]["attempts"])
        nodes = node_order(draft)
        for node in nodes:
            task_id = child_task_id(plan_id, node["id"])
            document = child_submission(submission, plan_id=plan_id, node=node)
            # ``plan`` in the contract marks the task held from the moment it exists (the loop reads it from the row).
            contract = {"execution_api": document,
                        "plan": {"plan_id": plan_id, "node_id": node["id"], "revision": revision}}
            try:
                self.store.create_task(
                    task_id, row["project_id"], str(node["title"])[:500], row["base_sha"], contract=contract,
                    max_retries=max(attempts - 1, 0), actor=ACTOR,
                )
            except sqlite3.IntegrityError:
                raise ValidationError(f"task {task_id} already exists; create a new plan") from None
            conn.execute(
                "INSERT INTO plan_tasks(plan_id, node_id, task_id, revision) VALUES (?, ?, ?, ?)",
                (plan_id, node["id"], task_id, revision),
            )
        for node in nodes:
            for dep in node["depends_on"]:
                self.store.add_dependency(child_task_id(plan_id, node["id"]), child_task_id(plan_id, dep), actor=ACTOR)

    # --- execution (the executor, driven by the loop) -------------------------------------------------------------

    def release_task(self, task_id: str, base_sha: str, *, reason: str, details: Mapping[str, Any]) -> bool:
        """Release a held task whose dependencies are all DONE: set its base (the integrated tip they produced) and mark
        it released, in one transaction. The task stays DRAFT: the supervisor's own accept step (ticket, repository
        checks, the ``high_risk`` gate) takes it to READY on its next pass. False when it is not (any more) held."""

        def operation(conn: sqlite3.Connection) -> bool:
            task = self.store._task_row(conn, task_id)
            link = conn.execute("SELECT released_at FROM plan_tasks WHERE task_id = ?", (task_id,)).fetchone()
            if task["state"] != TaskState.DRAFT.value or link is None or link["released_at"] is not None:
                return False
            deps = conn.execute(
                "SELECT t.state FROM task_dependencies AS d JOIN tasks AS t ON t.id = d.depends_on_task_id"
                " WHERE d.task_id = ?", (task_id,),
            ).fetchall()
            if any(dep["state"] != TaskState.DONE.value for dep in deps):
                return False
            now = _now()
            if base_sha != task["base_sha"]:
                conn.execute(
                    "UPDATE tasks SET base_sha = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                    (base_sha, now, task_id),
                )
            conn.execute("UPDATE plan_tasks SET released_at = ?, hold_reason = NULL WHERE task_id = ?", (now, task_id))
            self.store._append_event(
                conn, task_id=task_id, event_type="plan_task_released", from_state=None, to_state=None, actor=ACTOR,
                evidence=[{"kind": "commit", "id": "base_sha", "sha256": None, "git_sha": base_sha, "path": None}],
                details={"reason": reason, "from": task["base_sha"], "to": base_sha, **dict(details)},
            )
            return True

        return self.store._write(operation)

    def set_hold(self, task_id: str, reason: str | None) -> bool:
        """Record why a held task cannot be released (``None``: it simply waits). One event per change; the task stays
        DRAFT, so it never needs an owner action of its own: it is released once its dependencies are DONE."""

        def operation(conn: sqlite3.Connection) -> bool:
            link = conn.execute("SELECT released_at, hold_reason FROM plan_tasks WHERE task_id = ?", (task_id,)).fetchone()
            task = self.store._task_row(conn, task_id)
            if link is None or link["released_at"] is not None or task["state"] != TaskState.DRAFT.value:
                return False
            if link["hold_reason"] == reason:
                return False
            conn.execute("UPDATE plan_tasks SET hold_reason = ? WHERE task_id = ?", (reason, task_id))
            self.store._append_event(
                conn, task_id=task_id, event_type="plan_task_held", from_state=None, to_state=None, actor=ACTOR,
                evidence=self.store._task_evidence(task), details={"reason": reason},
            )
            return True

        return self.store._write(operation)

    def set_rollup(self, plan_id: str, status: str, *, reason: str | None, counts: Mapping[str, int]) -> bool:
        """Record the rolled-up status of an executing plan (one event per change). False when unchanged."""

        def operation(conn: sqlite3.Connection) -> bool:
            row = self._row(conn, plan_id)
            if row["status"] not in EXECUTING_STATUSES or (row["status"] == status and row["status_reason"] == reason):
                return False
            if row["status"] == status:  # same status, new reason (another task is now the blocker): no event
                conn.execute("UPDATE plans SET status_reason = ?, updated_at = ? WHERE id = ?", (reason, _now(), plan_id))
                return True
            self._set_status(conn, plan_id, status, reason=reason, actor=ACTOR, counts=counts)
            return True

        return self.store._write(operation)


__all__ = ["FAILED_STATES", "PlanNotFound", "PlanSchemaError", "PlanStore", "check_schema", "rollup"]
