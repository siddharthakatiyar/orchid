"""SQLite-backed state store with transactional claims and event-backed transitions."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from .models import ALLOWED_TRANSITIONS, TaskState, parse_task_state


class StateStoreError(RuntimeError):
    """Base class for state-store errors that callers can report directly."""


class ValidationError(StateStoreError):
    """Raised when caller-supplied state data is malformed."""


class NotFoundError(StateStoreError):
    """Raised when a project, task, attempt, or execution is not present."""


class InvalidTransitionError(StateStoreError):
    """Raised when an edge is not in the central transition graph."""


class DependencyBlockedError(StateStoreError):
    """Raised when unfinished dependencies prevent readiness or claiming."""


class ClaimUnavailableError(StateStoreError):
    """Raised when another worker or the global cap owns the available work."""


class IdempotencyConflictError(StateStoreError):
    """Raised when an action idempotency key is reused with a different request."""


class RetryExhaustedError(StateStoreError):
    """Raised when an attempt to enter RETRYABLE would exceed retry authority."""


T = TypeVar("T")

_EVIDENCE_KINDS = frozenset(
    {
        "execution_result",
        "worker_report",
        "test_result",
        "review",
        "diff",
        "integration_result",
        "commit",
        "artifact",
    }
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")
_REVIEW_VERDICTS = frozenset(
    {"APPROVED", "CHANGES_REQUESTED", "REJECTED", "BLOCKED"}
)
_ACTION_KINDS = frozenset(
    {
        "ACCEPT_TASK",
        "DISPATCH_IMPLEMENTER",
        "DISPATCH_REVIEWER",
        "RUN_VERIFICATION",
        "REQUEST_REVISION",
        "APPROVE_INTEGRATION",
        "INTEGRATE",
        "MARK_DONE",
        "BLOCK_TASK",
        "UNBLOCK_TASK",
        "FAIL_TASK",
    }
)
PULL_REQUEST_FAILURE_PREFIX = "pull_request_failed: "
# A task whose risk is not ``ordinary`` is BLOCKED with this reason by the supervisor's accept step; only an owner
# ``retry`` releases it (``revise`` is refused, so the approval is always that one explicit action).
HIGH_RISK_BLOCK_REASON = "high_risk_requires_human"
# The accept step's repository checks failed (base not reachable, a frozen location unreadable, ...): the task is BLOCKED
# ``repository_check_failed: <cause>`` so the owner can fix the repository and ``retry`` or ``revise``.
REPOSITORY_CHECK_FAILED = "repository_check_failed"

_CONTROL_MODES = frozenset({"RUNNING", "PAUSED", "STOPPED"})


def _file_size(path: str | None) -> int | None:
    """Size in bytes of an artifact's file, or ``None`` when there is no readable regular file."""

    if not path:
        return None
    try:
        candidate = Path(path)
        return candidate.stat().st_size if candidate.is_file() else None
    except OSError:
        return None


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _json_from_db(value: str) -> Any:
    return json.loads(value)


class StateStore:
    """The single durable state boundary used by the control-plane supervisor.

    Each mutation starts with ``BEGIN IMMEDIATE``. SQLite then serializes writers before
    any check-then-act decision, which is what makes a task claim atomic even when two
    processes race for the same task.
    """

    def __init__(
        self,
        database_path: str | Path,
        *,
        migrations_dir: str | Path | None = None,
        implementation_cap: int = 3,
    ) -> None:
        if implementation_cap < 1:
            raise ValidationError("implementation_cap must be at least one")
        self.database_path = Path(database_path)
        self.migrations_dir = (
            Path(migrations_dir)
            if migrations_dir is not None
            else Path(__file__).resolve().parents[2] / "migrations"
        )
        self.implementation_cap = implementation_cap
        self._txn = threading.local()  # the open write transaction of this thread, so writes can compose
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    def migrate(self) -> None:
        """Apply the checked-in, forward-only migrations exactly once."""

        if not self.migrations_dir.is_dir():
            raise StateStoreError(f"migration directory does not exist: {self.migrations_dir}")

        migration_files = sorted(self.migrations_dir.glob("[0-9][0-9][0-9][0-9]_*.sql"))
        if not migration_files:
            raise StateStoreError(f"no migration files found in {self.migrations_dir}")

        expected_numbers = list(range(1, len(migration_files) + 1))
        actual_numbers = [int(path.name[:4]) for path in migration_files]
        if actual_numbers != expected_numbers:
            raise StateStoreError("migration numbers must be zero-padded, gapless, and start at 0001")

        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    filename TEXT NOT NULL UNIQUE,
                    applied_at TEXT NOT NULL
                )
                """
            )
            applied = {
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations")
            }
            for path in migration_files:
                version = int(path.name[:4])
                if version in applied:
                    continue
                sql = path.read_text(encoding="utf-8")
                now = _utc_now()
                try:
                    conn.executescript(
                        "BEGIN IMMEDIATE;\n"
                        + sql
                        + "\nINSERT INTO schema_migrations(version, filename, applied_at) VALUES ("
                        + f"{version}, {json.dumps(path.name)}, {json.dumps(now)}"
                        + ");\nCOMMIT;"
                    )
                except Exception:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
        finally:
            conn.close()

    def create_project(
        self,
        project_id: str,
        repo_path: str,
        default_branch: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Register a project without inspecting or mutating its repository."""

        self._require_non_empty("project_id", project_id)
        self._require_non_empty("repo_path", repo_path)
        self._require_non_empty("default_branch", default_branch)
        if not Path(repo_path).is_absolute():
            raise ValidationError("repo_path must be absolute")
        payload = self._mapping_or_empty(metadata, "metadata")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            conn.execute(
                """
                INSERT INTO projects(id, repo_path, default_branch, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (project_id, repo_path, default_branch, _json(payload), _utc_now()),
            )
            return self._project_from_row(self._project_row(conn, project_id))

        return self._write(operation)

    def create_task(
        self,
        task_id: str,
        project_id: str,
        title: str,
        base_sha: str,
        *,
        contract: Mapping[str, Any] | None = None,
        max_retries: int = 3,
        actor: str = "supervisor",
    ) -> dict[str, Any]:
        """Persist a DRAFT task and its immutable creation event."""

        self._require_non_empty("task_id", task_id)
        self._require_non_empty("project_id", project_id)
        self._require_non_empty("title", title)
        self._require_non_empty("base_sha", base_sha)
        self._require_non_empty("actor", actor)
        if not _GIT_SHA_RE.fullmatch(base_sha):
            raise ValidationError("base_sha must be a full hexadecimal git object id")
        if max_retries < 0:
            raise ValidationError("max_retries must be zero or greater")
        contract_payload = self._mapping_or_empty(contract, "contract")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            self._project_row(conn, project_id)
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO tasks(
                    id, project_id, title, contract_json, base_sha, state, retry_count,
                    max_retries, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'DRAFT', 0, ?, ?, ?)
                """,
                (
                    task_id,
                    project_id,
                    title,
                    _json(contract_payload),
                    base_sha,
                    max_retries,
                    now,
                    now,
                ),
            )
            self._append_event(
                conn,
                task_id=task_id,
                event_type="task_created",
                from_state=None,
                to_state=TaskState.DRAFT,
                actor=actor,
                evidence=[
                    {
                        "kind": "commit",
                        "id": "base_sha",
                        "sha256": None,
                        "git_sha": base_sha,
                        "path": None,
                    }
                ],
                details={"project_id": project_id, "title": title},
            )
            return self._task_from_row(self._task_row(conn, task_id))

        return self._write(operation)

    def add_dependency(
        self, task_id: str, depends_on_task_id: str, *, actor: str = "supervisor"
    ) -> None:
        """Add a same-project DAG edge while both task contracts are still DRAFT."""

        self._require_non_empty("task_id", task_id)
        self._require_non_empty("depends_on_task_id", depends_on_task_id)
        if task_id == depends_on_task_id:
            raise ValidationError("a task cannot depend on itself")

        def operation(conn: sqlite3.Connection) -> None:
            task = self._task_row(conn, task_id)
            prerequisite = self._task_row(conn, depends_on_task_id)
            if task["project_id"] != prerequisite["project_id"]:
                raise ValidationError("dependencies must remain within one project")
            if task["state"] != TaskState.DRAFT.value:
                raise ValidationError("dependencies can only be added while the task is DRAFT")
            if self._would_create_cycle(conn, task_id, depends_on_task_id):
                raise ValidationError("dependency would create a cycle")
            conn.execute(
                """
                INSERT INTO task_dependencies(task_id, depends_on_task_id, created_at)
                VALUES (?, ?, ?)
                """,
                (task_id, depends_on_task_id, _utc_now()),
            )
            self._append_event(
                conn,
                task_id=task_id,
                event_type="task_dependency_added",
                from_state=None,
                to_state=None,
                actor=actor,
                evidence=self._task_evidence(task),
                details={"depends_on_task_id": depends_on_task_id},
            )

        self._write(operation)

    def claim_task(self, task_id: str, worker_id: str, *, actor: str = "supervisor") -> dict[str, Any]:
        """Atomically claim one READY task for a worker and allocate an attempt.

        The lock row, task transition, and attempt row share one transaction. A competing
        worker sees either a non-READY task or an active lock; it cannot receive an attempt.
        """

        self._require_non_empty("task_id", task_id)
        self._require_non_empty("worker_id", worker_id)
        self._require_non_empty("actor", actor)

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, task_id)
            if self._continuations(conn, task_id):
                raise ClaimUnavailableError("review-only continuation forbids implementation claims")
            if conn.execute("SELECT 1 FROM task_holds WHERE task_id = ?", (task_id,)).fetchone():
                raise ClaimUnavailableError(f"task {task_id} is paused")
            if task["state"] != TaskState.READY.value:
                raise ClaimUnavailableError(
                    f"task {task_id} is {task['state']}, not {TaskState.READY.value}"
                )
            self._assert_dependencies_satisfied(conn, task_id)
            running = conn.execute(
                "SELECT COUNT(*) AS count FROM tasks WHERE state = ?",
                (TaskState.RUNNING.value,),
            ).fetchone()["count"]
            if running >= self.implementation_cap:
                raise ClaimUnavailableError(
                    f"implementation cap of {self.implementation_cap} live workers is reached"
                )

            now = _utc_now()
            lock_id = _new_id("lock")
            try:
                conn.execute(
                    """
                    INSERT INTO locks(id, resource_key, task_id, owner_id, acquired_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (lock_id, f"task:{task_id}", task_id, worker_id, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ClaimUnavailableError(f"task {task_id} is already claimed") from exc

            changed = conn.execute(
                """
                UPDATE tasks
                   SET state = ?, claimed_by = ?, claimed_at = ?, state_reason = NULL,
                       updated_at = ?, version = version + 1
                 WHERE id = ? AND state = ?
                """,
                (
                    TaskState.RUNNING.value,
                    worker_id,
                    now,
                    now,
                    task_id,
                    TaskState.READY.value,
                ),
            ).rowcount
            if changed != 1:
                raise ClaimUnavailableError(f"task {task_id} became unavailable before claim")

            attempt_number = conn.execute(
                "SELECT COALESCE(MAX(attempt_number), 0) + 1 AS number FROM task_attempts WHERE task_id = ?",
                (task_id,),
            ).fetchone()["number"]
            attempt_id = _new_id("attempt")
            conn.execute(
                """
                INSERT INTO task_attempts(
                    id, task_id, attempt_number, worker_id, status, retry_number, started_at
                ) VALUES (?, ?, ?, ?, 'RUNNING', ?, ?)
                """,
                (attempt_id, task_id, attempt_number, worker_id, task["retry_count"], now),
            )
            evidence = self._task_evidence(task)
            self._append_event(
                conn,
                task_id=task_id,
                event_type="task_claimed",
                from_state=TaskState.READY,
                to_state=TaskState.RUNNING,
                actor=actor,
                evidence=evidence,
                details={
                    "attempt_id": attempt_id,
                    "attempt_number": attempt_number,
                    "lock_id": lock_id,
                    "worker_id": worker_id,
                },
            )
            result = self._task_from_row(self._task_row(conn, task_id))
            result["claim"] = {
                "attempt_id": attempt_id,
                "attempt_number": attempt_number,
                "lock_id": lock_id,
                "worker_id": worker_id,
            }
            return result

        return self._write(operation)

    def review_continuation(self, task_id):
        """Latest durable review-only authority, including a not-yet-applied intent."""
        rows = [a for a in self.list_actions(task_id)
                if a['kind'] == 'UNBLOCK_TASK' and a['details'].get('mode') == 'review_only/v1']
        return rows[-1] if rows else None

    @staticmethod
    def _continuations(conn, task_id):
        return [row for row in conn.execute(
            "SELECT * FROM supervisor_actions WHERE task_id = ? AND kind = 'UNBLOCK_TASK' ORDER BY created_at, id",
            (task_id,)) if _json_from_db(row['details_json']).get('mode') == 'review_only/v1']

    def _assert_review_continuation(self, conn, task, key):
        rows = self._continuations(conn, task['id'])
        if not rows or rows[-1]['idempotency_key'] != key:
            raise InvalidTransitionError('review continuation authority missing')
        action = rows[-1]; details = _json_from_db(action['details_json'])
        if (action['status'] != 'planned' or action['from_state'] != 'BLOCKED'
                or action['to_state'] != 'REVIEW' or details['expected_version'] != task['version']
                or datetime.now(UTC) >= datetime.fromisoformat(details['expires_at'])
                or conn.execute('SELECT mode FROM control_state WHERE singleton = 1').fetchone()['mode'] != 'RUNNING'
                or conn.execute('SELECT 1 FROM integration_results WHERE task_id = ?', (task['id'],)).fetchone()):
            raise InvalidTransitionError('review continuation state or authority changed')
        implementation = conn.execute('SELECT * FROM executions WHERE id = ?', (details['implementation_id'],)).fetchone()
        failed = conn.execute('SELECT * FROM executions WHERE id = ?', (details['failed_review_id'],)).fetchone()
        if (implementation is None or failed is None
                or implementation['task_id'] != task['id'] or implementation['role'] != 'implement'
                or implementation['status'] != 'succeeded' or implementation['output_sha'] != action['candidate_sha']
                or failed['task_id'] != task['id'] or failed['role'] != 'review'
                or failed['input_sha'] != action['candidate_sha']
                or failed['status'] not in {'invalid_output', 'failed', 'provider_failed', 'timed_out', 'cancelled', 'process_failed'}
                or conn.execute('SELECT 1 FROM executions WHERE id = ? OR external_id = ?',
                    (details['review_execution_id'], details['review_execution_id'])).fetchone()):
            raise InvalidTransitionError('review continuation execution binding changed')
        return action

    def transition_task(
        self,
        task_id: str,
        to_state: TaskState | str,
        *,
        evidence: Iterable[Mapping[str, Any]],
        actor: str = "supervisor",
        reason: str | None = None,
        unless_stopped: bool = False,
        review_continuation_key: str | None = None,
        pull_request: Mapping[str, Any] | None = None,
        retry_pull_request: bool = False,
    ) -> dict[str, Any]:
        """Apply one validated state transition and append its immutable event."""

        self._require_non_empty("task_id", task_id)
        self._require_non_empty("actor", actor)
        target = self._parse_state(to_state)
        validated_evidence = self._validate_evidence(evidence)
        if reason is not None and not reason.strip():
            raise ValidationError("reason must be non-empty when provided")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, task_id)
            source = self._parse_state(task["state"])
            if (pull_request is not None and unless_stopped and target is TaskState.DONE
                    and source in (TaskState.INTEGRATION, TaskState.CANCELLED)):
                # The external call may have succeeded just before a stop became visible.
                # Serialize pending intake with this result, retaining the real link even
                # when closing the task as DONE would contradict the owner's decision.
                if source is TaskState.INTEGRATION and self._cancel_pending(conn, task_id):
                    self.reconcile_cancellations(task_id)
                    task = self._task_row(conn, task_id)
                    source = self._parse_state(task["state"])
                if (source is TaskState.CANCELLED or
                        conn.execute("SELECT mode FROM control_state WHERE singleton = 1").fetchone()["mode"] != "RUNNING" or
                        conn.execute("SELECT 1 FROM task_holds WHERE task_id=?", (task_id,)).fetchone()):
                    self._assert_pull_request_preconditions(conn, task, pull_request)
                    self._observe_pr(conn, task_id, actor, validated_evidence, pull_request)
                    return self._task_from_row(task)
            if unless_stopped and (
                source in {TaskState.CANCELLED, TaskState.DONE}
                or conn.execute("SELECT mode FROM control_state WHERE singleton = 1").fetchone()["mode"] == "STOPPED"
            ):
                self._append_event(conn, task_id=task_id, event_type="late_transition_suppressed",
                    from_state=None, to_state=None, actor=actor, evidence=validated_evidence,
                    details={"requested_state": target.value, "reason": reason})
                return self._task_from_row(task)
            continuation = None
            if review_continuation_key is not None:
                if source is not TaskState.BLOCKED or target is not TaskState.REVIEW or actor != 'operator':
                    raise InvalidTransitionError('review continuation requires operator BLOCKED -> REVIEW')
                continuation = self._assert_review_continuation(conn, task, review_continuation_key)
            if target in {TaskState.READY, TaskState.RUNNING, TaskState.RETRYABLE} and self._continuations(conn, task_id):
                raise InvalidTransitionError('review-only continuation forbids writer scheduling')
            if retry_pull_request:
                if (source is not TaskState.BLOCKED or target is not TaskState.INTEGRATION
                        or not (task["state_reason"] or "").startswith(PULL_REQUEST_FAILURE_PREFIX)):
                    raise InvalidTransitionError("only a failed publication can resume integration")
            if continuation is None and not retry_pull_request and target not in ALLOWED_TRANSITIONS[source]:
                raise InvalidTransitionError(f"cannot transition {source.value} -> {target.value}")
            if source is TaskState.READY and target is TaskState.RUNNING:
                raise InvalidTransitionError("READY -> RUNNING is only allowed through claim_task")
            if target is TaskState.READY:
                self._assert_dependencies_satisfied(conn, task_id)
            if target in {TaskState.BLOCKED, TaskState.ESCALATED, TaskState.PROVIDER_WAIT} and not reason:
                raise ValidationError(f"{target.value} requires a reason")
            if target is TaskState.RETRYABLE and task["retry_count"] >= task["max_retries"]:
                raise RetryExhaustedError(
                    f"task {task_id} exhausted {task['max_retries']} retries; escalate or block it"
                )
            if retry_pull_request or (source is TaskState.REVIEW and target is TaskState.INTEGRATION):
                self._assert_integration_review(conn, task_id)
                self._assert_approval_action(conn, task_id)
            if pull_request is not None:
                if source is not TaskState.INTEGRATION or target is not TaskState.DONE:
                    raise InvalidTransitionError("pull request completion requires INTEGRATION -> DONE")
                self._assert_pull_request_preconditions(conn, task, pull_request)
            elif source is TaskState.INTEGRATION and target is TaskState.DONE:
                self._assert_done_preconditions(conn, task_id)

            now = _utc_now()
            retry_count = task["retry_count"] + (1 if target is TaskState.RETRYABLE else 0)
            state_reason = reason if target in {
                TaskState.BLOCKED,
                TaskState.ESCALATED,
                TaskState.PROVIDER_WAIT,
            } else None
            conn.execute(
                """
                UPDATE tasks
                   SET state = ?, state_reason = ?, retry_count = ?, updated_at = ?,
                       version = version + 1,
                       claimed_by = CASE WHEN ? = 'RUNNING' THEN claimed_by ELSE NULL END,
                       claimed_at = CASE WHEN ? = 'RUNNING' THEN claimed_at ELSE NULL END
                 WHERE id = ?
                """,
                (
                    target.value,
                    state_reason,
                    retry_count,
                    now,
                    target.value,
                    target.value,
                    task_id,
                ),
            )
            if continuation is not None:
                conn.execute("UPDATE supervisor_actions SET status = 'applied', applied_at = ? WHERE id = ?",
                             (now, continuation['id']))
            self._close_active_claim_if_needed(conn, task_id, source, target, now)
            if source is TaskState.SELF_TEST and target is not TaskState.SELF_TEST:
                # A scope amendment's gate lives exactly as long as the SELF_TEST of the attempt it was asked for. Leaving
                # SELF_TEST any other way than through the gate (cancel, stop, recovery, an operator) closes it here, in the
                # same transaction, so it can never be answered later and widen the scope of another attempt.
                self._void_open_scope_amendments(conn, task, source, f"void:task_{target.value.lower()}", now)
            if pull_request is not None:
                self._observe_pr(conn, task_id, actor, validated_evidence, pull_request)
            self._append_event(
                conn,
                task_id=task_id,
                event_type="task_transitioned",
                from_state=source,
                to_state=target,
                actor=actor,
                evidence=validated_evidence,
                details={"reason": reason, "retry_count": retry_count,
                         **({"review_continuation": continuation["id"]} if continuation is not None else {}),
                         **({"integration_mode": "pull_request"} if pull_request is not None else {})},
            )
            if target is TaskState.BLOCKED and reason == HIGH_RISK_BLOCK_REASON:
                self._refuse_pending_revisions(conn, task, target, actor, now)
            elif target is TaskState.CANCELLED:
                self._refuse_pending_revisions(conn, task, target, actor, now, "task cancelled")
            return self._task_from_row(self._task_row(conn, task_id))

        return self._write(operation)

    def record_execution(
        self,
        task_id: str,
        attempt_id: str,
        *,
        role: str,
        status: str,
        provider: str | None = None,
        provider_org: str | None = None,
        model: str | None = None,
        external_id: str | None = None,
        input_sha: str | None = None,
        output_sha: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
        actor: str = "supervisor",
        expected_claim_owner: str | None = None,
        expected_state: str | None = None,
    ) -> dict[str, Any]:
        """Append a provider-neutral execution record to a task attempt."""

        self._require_non_empty("task_id", task_id)
        self._require_non_empty("attempt_id", attempt_id)
        self._require_non_empty("role", role)
        self._require_non_empty("status", status)
        self._require_non_empty("actor", actor)
        metadata_payload = self._mapping_or_empty(metadata, "metadata")
        for field_name, value in {
            "provider": provider,
            "provider_org": provider_org,
            "model": model,
            "external_id": external_id,
        }.items():
            if value is not None:
                self._require_non_empty(field_name, value)

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, task_id)
            attempt = conn.execute(
                "SELECT * FROM task_attempts WHERE id = ? AND task_id = ?",
                (attempt_id, task_id),
            ).fetchone()
            if attempt is None:
                raise NotFoundError(f"attempt {attempt_id} does not belong to task {task_id}")
            if expected_state is not None and (task['state'] != expected_state or
                    conn.execute("SELECT mode FROM control_state WHERE singleton = 1").fetchone()['mode'] == 'STOPPED'):
                raise ClaimUnavailableError('execution completion no longer owns its active stage')
            if expected_claim_owner is not None:
                mode = conn.execute("SELECT mode FROM control_state WHERE singleton = 1").fetchone()["mode"]
                if (mode != 'RUNNING' or task['state'] != 'RUNNING'
                        or task['claimed_by'] != expected_claim_owner
                        or attempt['worker_id'] != expected_claim_owner or attempt['status'] != 'RUNNING'):
                    raise ClaimUnavailableError('execution completion no longer owns the running claim')
            execution_number = conn.execute(
                """
                SELECT COALESCE(MAX(execution_number), 0) + 1 AS number
                  FROM executions WHERE task_attempt_id = ?
                """,
                (attempt_id,),
            ).fetchone()["number"]
            execution_id = _new_id("execution")
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO executions(
                    id, task_id, task_attempt_id, execution_number, role, status, provider,
                    provider_org, model, external_id, input_sha, output_sha, metadata_json,
                    started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    execution_id,
                    task_id,
                    attempt_id,
                    execution_number,
                    role,
                    status,
                    provider,
                    provider_org,
                    model,
                    external_id,
                    input_sha,
                    output_sha,
                    _json(metadata_payload),
                    started_at or now,
                    finished_at,
                ),
            )
            self._append_event(
                conn,
                task_id=task_id,
                event_type="execution_recorded",
                from_state=None,
                to_state=None,
                actor=actor,
                evidence=self._task_evidence(self._task_row(conn, task_id)),
                details={
                    "attempt_id": attempt_id,
                    "execution_id": execution_id,
                    "execution_number": execution_number,
                    "provider": provider,
                    "provider_org": provider_org,
                    "role": role,
                    "status": status,
                },
            )
            return self._execution_from_row(
                conn.execute("SELECT * FROM executions WHERE id = ?", (execution_id,)).fetchone()
            )

        return self._write(operation)

    def record_review(
        self,
        task_id: str,
        *,
        verdict: str,
        execution_id: str | None = None,
        candidate_sha: str | None = None,
        findings: Iterable[Mapping[str, Any]] | None = None,
        blocking_count: int | None = None,
        reviewer_org: str | None = None,
        actor: str = "supervisor",
        require_active: bool = False,
    ) -> dict[str, Any]:
        """Persist review evidence without binding it to a provider implementation."""

        self._require_non_empty("task_id", task_id)
        verdict = verdict.upper()
        if verdict not in _REVIEW_VERDICTS:
            raise ValidationError(f"unknown review verdict {verdict!r}")
        findings_list = list(findings or [])
        if not all(isinstance(finding, Mapping) for finding in findings_list):
            raise ValidationError("findings must contain JSON objects")
        inferred_blocking = sum(1 for finding in findings_list if finding.get("blocking") is True)
        if any(
            finding.get("severity") in {"critical", "major"}
            and finding.get("blocking") is not True
            for finding in findings_list
        ):
            raise ValidationError("critical and major review findings must be blocking")
        if blocking_count is None:
            blocking_count = inferred_blocking
        if blocking_count < 0:
            raise ValidationError("blocking_count must be zero or greater")
        if blocking_count != inferred_blocking:
            raise ValidationError("blocking_count must match the persisted findings")
        if verdict == "APPROVED" and blocking_count != 0:
            raise ValidationError("an approved review cannot contain blocking findings")
        if candidate_sha is None or not _GIT_SHA_RE.fullmatch(candidate_sha):
            raise ValidationError("a review requires a full candidate_sha")
        if execution_id is not None:
            self._require_non_empty("execution_id", execution_id)
        if reviewer_org is not None:
            self._require_non_empty("reviewer_org", reviewer_org)

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, task_id)
            if require_active and (task['state'] != 'REVIEW' or
                    conn.execute("SELECT mode FROM control_state WHERE singleton = 1").fetchone()['mode'] == 'STOPPED'):
                raise ClaimUnavailableError('review completion no longer owns an active review')
            if execution_id is None:
                raise ValidationError("a review must cite its persisted review execution")
            execution = conn.execute(
                """
                SELECT id, role, status, provider_org, input_sha, output_sha FROM executions
                 WHERE id = ? AND task_id = ?
                """,
                (execution_id, task_id),
            ).fetchone()
            if execution is None:
                raise NotFoundError(f"execution {execution_id} does not belong to task {task_id}")
            if execution["role"].casefold() != "review":
                raise ValidationError("a review must cite an execution whose role is review")
            if execution["status"].casefold() != "succeeded":
                raise ValidationError("a review must cite a successful review execution")
            if execution["input_sha"] != candidate_sha or execution["output_sha"] != candidate_sha:
                raise ValidationError("review execution input and output must match candidate_sha")
            execution_org = execution["provider_org"]
            if not execution_org:
                raise ValidationError("a review execution must persist its provider organization")
            if reviewer_org is not None and reviewer_org != execution_org:
                raise ValidationError("reviewer_org must match the persisted review execution")
            stored_reviewer_org = execution_org
            review_id = _new_id("review")
            conn.execute(
                """
                INSERT INTO reviews(
                    id, task_id, execution_id, candidate_sha, verdict, blocking_count,
                    findings_json, reviewer_org, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    review_id,
                    task_id,
                    execution_id,
                    candidate_sha,
                    verdict,
                    blocking_count,
                    _json(findings_list),
                    stored_reviewer_org,
                    _utc_now(),
                ),
            )
            self._append_event(
                conn,
                task_id=task_id,
                event_type="review_recorded",
                from_state=None,
                to_state=None,
                actor=actor,
                evidence=self._task_evidence(task),
                details={
                    "review_id": review_id,
                    "verdict": verdict,
                    "blocking_count": blocking_count,
                    "execution_id": execution_id,
                },
            )
            return self._review_from_row(
                conn.execute("SELECT * FROM reviews WHERE id = ?", (review_id,)).fetchone()
            )

        return self._write(operation)

    def get_task(self, task_id: str, *, with_evidence: bool = False) -> dict[str, Any]:
        """Read an API projection in a single snapshot, including attempt boundaries and execution results."""
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            task = self._task_from_row(self._task_row(conn, task_id))
            task["dependencies"] = [
                row["depends_on_task_id"]
                for row in conn.execute(
                    """
                    SELECT depends_on_task_id FROM task_dependencies
                    WHERE task_id = ? ORDER BY depends_on_task_id
                    """,
                    (task_id,),
                )
            ]
            task["attempts"] = [
                self._attempt_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM task_attempts WHERE task_id = ? ORDER BY attempt_number",
                    (task_id,),
                )
            ]
            if with_evidence:
                task["evidence"] = self._evidence_rows(conn, task_id)
            return task
        finally:
            conn.close()

    def _evidence_rows(self, conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
        rows = {}
        for name, table, convert, order in (
            ("executions", "executions", self._execution_from_row, "execution_number, id"),
            ("worktrees", "supervisor_worktrees", self._worktree_from_row, "created_at, execution_id"),
            ("artifacts", "supervisor_artifacts", self._artifact_from_row, "created_at, id"),
            ("tests", "supervisor_test_results", self._test_result_from_row, "created_at, id"),
            ("reviews", "reviews", self._review_from_row, "created_at, id"),
        ):
            rows[name] = [convert(row) for row in conn.execute(
                f"SELECT * FROM {table} WHERE task_id=? ORDER BY {order}", (task_id,))]
        rows["amendments"] = [self._amendment(row) for row in conn.execute(
            "SELECT * FROM scope_amendments WHERE task_id=? ORDER BY id", (task_id,))]
        rows["rounds"] = [row[0] for row in conn.execute(
            "SELECT attempt_number FROM task_revisions WHERE task_id=? AND status='applied' ORDER BY id", (task_id,))]
        return rows

    def list_tasks(
        self, *, project_id: str | None = None, state: TaskState | str | None = None
    ) -> list[dict[str, Any]]:
        """List tasks from durable current state, never from in-memory queues."""

        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        if state is not None:
            clauses.append("state = ?")
            params.append(self._parse_state(state).value)
        statement = "SELECT * FROM tasks"
        if clauses:
            statement += " WHERE " + " AND ".join(clauses)
        statement += " ORDER BY created_at, id"

        conn = self._connect()
        try:
            return [self._task_from_row(row) for row in conn.execute(statement, params)]
        finally:
            conn.close()

    def drive_candidates(self, states: Iterable[str]) -> list[tuple[dict[str, Any], bool]]:
        """One snapshot for ordinary work plus pending requests on otherwise idle tasks.

        Keep the state filter inside the union, so even a completely idle machine can use the state
        and partial request indexes. Cancellation bypasses every hold, including in-memory backoff.
        """
        driven = tuple(sorted(states))
        marks = ",".join("?" for _ in driven)
        statement = f"""
            WITH work AS (
                SELECT id FROM tasks WHERE state IN ({marks})
                UNION SELECT task_id FROM task_cancellations WHERE status='pending'
                UNION SELECT task_id FROM task_revisions WHERE status='pending'
                UNION SELECT task_id FROM task_retries WHERE status='pending'
            )
            SELECT t.*, EXISTS (SELECT 1 FROM task_cancellations c WHERE c.task_id=t.id
                                  AND c.status='pending') AS cancelling
            FROM work JOIN tasks t ON t.id=work.id
            WHERE cancelling OR (
              NOT EXISTS (SELECT 1 FROM task_holds h WHERE h.task_id=t.id)
              AND (
                EXISTS (SELECT 1 FROM task_retries r WHERE r.task_id=t.id AND r.status='pending')
                OR (NOT (t.state='BLOCKED' AND t.state_reason IS ?)
                    AND EXISTS (SELECT 1 FROM task_revisions v WHERE v.task_id=t.id AND v.status='pending'))
                OR (t.state IN ({marks})
                    AND NOT (t.state='SELF_TEST' AND EXISTS (
                        SELECT 1 FROM scope_amendments a WHERE a.task_id=t.id
                        AND a.status='pending' AND a.owner_decision IS NULL))
                    AND NOT (t.state='DRAFT' AND json_type(t.contract_json, '$.plan') IS NOT NULL
                        AND NOT EXISTS (SELECT 1 FROM plan_tasks p WHERE p.task_id=t.id AND p.released_at IS NOT NULL)))
              )
            ) ORDER BY t.created_at, t.id
        """
        conn = self._connect()
        try:
            return [(self._task_from_row(row), bool(row["cancelling"]))
                    for row in conn.execute(statement, (*driven, HIGH_RISK_BLOCK_REASON, *driven))]
        finally:
            conn.close()

    def drive_incidents(self, subject: str | None = None) -> list[dict[str, Any]]:
        """Only a fault at the current durable task version can hold back a drive."""
        conn = self._connect()
        try:
            query = """SELECT d.* FROM drive_incidents d LEFT JOIN tasks t ON t.id=d.subject
                       WHERE (d.version IS NULL OR d.version=t.version)"""
            rows = conn.execute(query) if subject is None else conn.execute(query + " AND d.subject=?", (subject,))
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def record_drive_failure(
        self, subject: str, cause: str, fingerprint: str, now: str, retry_at: str, threshold: int,
    ) -> dict[str, Any]:
        """Store a compact diagnostic and enqueue its single escalation in the same transaction."""
        def record(conn: sqlite3.Connection) -> dict[str, Any]:
            task = None if subject in (":plans", ":waits") else self._task_row(conn, subject)
            previous = conn.execute("SELECT * FROM drive_incidents WHERE subject=?", (subject,)).fetchone()
            version = task["version"] if task else None
            if previous and previous["version"] != version:
                previous = None
            same = previous and previous["fingerprint"] == fingerprint
            count = previous["count"] + 1 if same else 1
            first = previous["first_at"] if same else now
            announced = bool(previous and previous["escalated"])
            escalate = count >= threshold and not announced
            conn.execute(
                """INSERT OR REPLACE INTO drive_incidents
                   (subject,version,cause,fingerprint,count,first_at,last_at,retry_at,progress_at,escalated)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (subject, version, cause, fingerprint, count, first, now, retry_at,
                 task["updated_at"] if task else None, int(announced or escalate)),
            )
            if escalate and task:
                state = TaskState(task["state"])
                self._append_event(
                    conn, task_id=subject, event_type="drive_stalled", from_state=state, to_state=state,
                    actor="loop", evidence=self._task_evidence(task),
                    details={"reason": f"driver stalled: {cause} ({count} failures). Next retry {retry_at}"},
                )
            return dict(conn.execute("SELECT * FROM drive_incidents WHERE subject=?", (subject,)).fetchone())

        return self._write(record)

    def clear_drive_failure(self, subject: str) -> None:
        self._write(lambda conn: conn.execute("DELETE FROM drive_incidents WHERE subject=?", (subject,)))

    def list_events(
        self, *, task_id: str | None = None, after_sequence: int = 0, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """List append-only events in their durable total order.

        ``after_sequence`` and ``limit`` are applied in SQL, so only the requested page is read and decoded.
        """

        clauses, params = ["sequence > ?"], [int(after_sequence)]
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(task_id)
        statement = f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY sequence"
        if limit is not None:
            statement += " LIMIT ?"
            params.append(int(limit))
        conn = self._connect()
        try:
            return [self._event_from_row(row) for row in conn.execute(statement, params)]
        finally:
            conn.close()

    def _observe_pr(self, conn, task_id, actor, evidence, pull_request):
        previous = self._latest_pull_request(conn, task_id)
        if previous != pull_request:
            self._append_event(
                conn, task_id=task_id, event_type="pr_updated" if previous else "pr_opened",
                from_state=None, to_state=None, actor=actor, evidence=evidence, details=dict(pull_request),
            )

    def get_pull_request(self, task_id: str) -> dict[str, Any] | None:
        """The last pull request and head published for this task."""
        conn = self._connect()
        try:
            return self._latest_pull_request(conn, task_id)
        finally:
            conn.close()

    @staticmethod
    def _latest_pull_request(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            """SELECT details_json FROM events WHERE task_id = ? AND event_type IN ('pr_opened', 'pr_updated')
               ORDER BY sequence DESC LIMIT 1""",
            (task_id,),
        ).fetchone()
        return _json_from_db(row["details_json"]) if row is not None else None

    def metered_attempts(self, task_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT r.invocation_id,r.bound_usd AS estimated_usd,
                          json_extract(e.details_json,'$.usd') AS reported_usd
                   FROM budget_reservations r
                   LEFT JOIN events e ON e.task_id=r.task_id AND e.event_type='cost_recorded'
                       AND json_extract(e.details_json,'$.dedup_key')=r.invocation_id
                   WHERE r.task_id=? ORDER BY r.reserved_at""", (task_id,),
            )
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def budget_window(
        self, task_id: str, *, midnight: str, decide: Callable[[dict[str, Any]], T],
        reservation: tuple[str, float] | None = None,
    ) -> T:
        """Read the task, plan and project together. Only an admitted reservation takes the write path."""
        def operation(conn: sqlite3.Connection) -> T:
            project = self._task_row(conn, task_id)["project_id"]
            plan = conn.execute(
                "SELECT p.id,json_extract(p.submission_json,'$.max_total_usd') AS cap "
                "FROM plan_tasks pt JOIN plans p ON p.id=pt.plan_id WHERE pt.task_id=?", (task_id,)
            ).fetchone()
            plan_id = plan["id"] if plan else None
            # A cost event replaces its reservation in the same transaction. Unreported calls
            # count against every later day until resolved. Never equate missing usage with $0.
            totals = conn.execute(
                """WITH charges(task_id,usd,at,held) AS (
                       SELECT task_id,json_extract(details_json,'$.usd'),created_at,0
                         FROM events WHERE event_type='cost_recorded'
                       UNION ALL
                       SELECT task_id,bound_usd,reserved_at,1 FROM budget_reservations WHERE settled_at IS NULL
                   )
                   SELECT COALESCE(SUM(CASE WHEN c.task_id=? THEN c.usd END),0) AS task,
                          COALESCE(SUM(CASE WHEN c.task_id=? AND c.held THEN c.usd END),0) AS reserved,
                          COALESCE(SUM(CASE WHEN pt.plan_id=? THEN c.usd END),0) AS plan,
                          COALESCE(SUM(CASE WHEN c.at>=? OR c.held THEN c.usd END),0) AS day
                     FROM tasks t JOIN charges c ON c.task_id=t.id LEFT JOIN plan_tasks pt ON pt.task_id=t.id
                    WHERE t.project_id=? AND (c.task_id=? OR pt.plan_id=? OR c.at>=? OR c.held)""",
                (task_id, task_id, plan_id, midnight, project, task_id, plan_id, midnight),
            ).fetchone()
            duplicate = reservation is not None and conn.execute(
                "SELECT 1 FROM budget_reservations WHERE task_id=? AND invocation_id=?", (task_id, reservation[0])
            ).fetchone() is not None
            result = decide({**dict(totals), "plan_id": plan_id, "plan_cap": plan["cap"] if plan else None,
                             "duplicate": duplicate})
            if reservation is not None and result is None:
                conn.execute(
                    "INSERT INTO budget_reservations(task_id,invocation_id,bound_usd,reserved_at) VALUES(?,?,?,?)",
                    (task_id, *reservation, _utc_now()),
                )
            return result

        if reservation is not None:
            return self._write(operation)
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            return operation(conn)
        finally:
            conn.close()

    def reported_spend_usd(
        self, *, task_id: str | None = None, project_id: str | None = None, since: str | None = None
    ) -> float:
        """Dollars providers reported, summed from the durable ``cost_recorded`` events (one per invocation).

        The ledger is the immutable event log itself, so it survives a restart and cannot drift from the hashed results
        the events point at. ``task_id`` or ``project_id`` narrow it; ``since`` (an event timestamp, UTC) bounds it from
        below. Only a figure a provider reported is in it: a plan-billed call that reports no dollars adds nothing.
        """

        clauses, params = ["e.event_type = 'cost_recorded'"], []
        if task_id is not None:
            clauses.append("e.task_id = ?")
            params.append(task_id)
        if project_id is not None:
            clauses.append("t.project_id = ?")
            params.append(project_id)
        if since is not None:
            clauses.append("e.created_at >= ?")
            params.append(since)
        statement = (
            "SELECT COALESCE(SUM(json_extract(e.details_json, '$.usd')), 0.0) FROM events e "
            f"JOIN tasks t ON t.id = e.task_id WHERE {' AND '.join(clauses)}"
        )
        conn = self._connect()
        try:
            return float(conn.execute(statement, params).fetchone()[0])
        finally:
            conn.close()

    def last_event_sequence(self, task_id: str) -> int:
        """Sequence of the task's newest event (1 when it has none)."""

        conn = self._connect()
        try:
            return self._last_sequence(conn, task_id)
        finally:
            conn.close()

    def list_executions(self, task_id: str) -> list[dict[str, Any]]:
        """Return immutable provider-neutral execution history for one task."""

        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            return [
                self._execution_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM executions WHERE task_id = ? ORDER BY started_at, id", (task_id,)
                )
            ]
        finally:
            conn.close()

    def attach_execution_configuration_snapshot(
        self,
        execution_id: str,
        *,
        snapshot: Mapping[str, Any],
        artifact_id: str,
        artifact_sha256: str,
        snapshot_hash: str,
    ) -> dict[str, Any]:
        """Idempotently attach a verified snapshot while preserving unrelated metadata keys.

        Snapshot verification remains in ``config.snapshot`` so the state layer does not acquire
        configuration or resolver dependencies.  This method only enforces immutable attachment
        and existing artifact linkage; it does not alter lifecycle state or create a result.
        """

        self._require_non_empty("execution_id", execution_id)
        self._require_non_empty("artifact_id", artifact_id)
        if not isinstance(snapshot, Mapping):
            raise ValidationError("configuration snapshot must be a mapping")
        if not _SHA256_RE.fullmatch(artifact_sha256):
            raise ValidationError("snapshot artifact sha256 must be lowercase hexadecimal")
        if not _SHA256_RE.fullmatch(snapshot_hash):
            raise ValidationError("snapshot hash must be lowercase hexadecimal")
        snapshot_payload = dict(snapshot)
        artifact_reference = {
            "id": artifact_id,
            "sha256": artifact_sha256,
            "snapshot_hash": snapshot_hash,
        }

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            row = conn.execute(
                "SELECT * FROM executions WHERE id = ?", (execution_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"execution {execution_id} does not exist")
            artifact = conn.execute(
                "SELECT * FROM supervisor_artifacts WHERE id = ?", (artifact_id,)
            ).fetchone()
            if artifact is None:
                raise NotFoundError(f"snapshot artifact {artifact_id} does not exist")
            if (
                artifact["sha256"] != artifact_sha256
                or artifact["kind"] != "configuration_snapshot"
                or artifact["stage"] != "pre_provider_invocation"
            ):
                raise ValidationError("snapshot artifact hash does not match persisted artifact")
            artifact_payload = _json_from_db(artifact["payload_json"])
            if not isinstance(artifact_payload, dict) or any(
                artifact_payload.get(key) != value
                for key, value in {
                    "snapshot_id": artifact_id,
                    "snapshot_hash": snapshot_hash,
                    "artifact_sha256": artifact_sha256,
                    "execution_id": snapshot_payload.get("execution_id"),
                    "invocation_id": snapshot_payload.get("invocation_id"),
                    "configuration_snapshot": snapshot_payload,
                }.items()
            ):
                raise ValidationError(
                    "snapshot artifact payload does not match attachment"
                )
            metadata = _json_from_db(row["metadata_json"])
            if not isinstance(metadata, dict):
                raise ValidationError("execution metadata must be a mapping")
            expected = {
                "configuration_snapshot": snapshot_payload,
                "configuration_snapshot_artifact": artifact_reference,
                "configuration_snapshot_id": artifact_id,
                "configuration_snapshot_artifact_id": artifact_id,
                "configuration_snapshot_artifact_hash": artifact_sha256,
                "resolved_config_hash": snapshot_payload.get("resolved_config_hash"),
                "selected_profile": snapshot_payload.get("selected_profile"),
                "logical_role": snapshot_payload.get("logical_role"),
                "engine_alias": snapshot_payload.get("selection", {}).get("engine_alias"),
                "provider_alias": snapshot_payload.get("selection", {}).get("provider_alias"),
                "configured_independence_group": snapshot_payload.get("selection", {}).get(
                    "independence_group"
                ),
                "model_alias": snapshot_payload.get("selection", {}).get("model_alias"),
                "native_model_id": snapshot_payload.get("selection", {}).get(
                    "native_model_id"
                ),
                "billing_mode": snapshot_payload.get("selection", {}).get("billing_mode"),
                "candidate_alias": snapshot_payload.get("selection", {}).get(
                    "candidate_alias"
                ),
                "candidate_trace": snapshot_payload.get("candidate_evaluation"),
            }
            for key, value in expected.items():
                if key in metadata and metadata[key] != value:
                    raise ValidationError(
                        f"execution configuration snapshot attachment {key!r} conflicts"
                    )
            metadata.update(expected)
            conn.execute(
                "UPDATE executions SET metadata_json = ? WHERE id = ?",
                (_json(metadata), execution_id),
            )
            updated = conn.execute(
                "SELECT * FROM executions WHERE id = ?", (execution_id,)
            ).fetchone()
            assert updated is not None
            return self._execution_from_row(updated)

        return self._write(operation)

    def list_reviews(self, task_id: str) -> list[dict[str, Any]]:
        """Return the immutable review history for one task."""

        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            return [
                self._review_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM reviews WHERE task_id = ? ORDER BY created_at, id",
                    (task_id,),
                )
            ]
        finally:
            conn.close()

    def get_project(self, project_id: str) -> dict[str, Any]:
        """Return one registered project."""

        conn = self._connect()
        try:
            return self._project_from_row(self._project_row(conn, project_id))
        finally:
            conn.close()

    def plan_action(
        self,
        *,
        action_id: str,
        idempotency_key: str,
        task_id: str,
        kind: str,
        from_state: str,
        to_state: str,
        reason_code: str,
        evidence: Iterable[Mapping[str, Any]],
        candidate_sha: str | None = None,
        details: Mapping[str, Any] | None = None,
        actor: str = "supervisor",
    ) -> dict[str, Any]:
        """Persist an idempotent supervisor decision before its side effect."""

        for name, value in {
            "action_id": action_id,
            "idempotency_key": idempotency_key,
            "task_id": task_id,
            "kind": kind,
            "from_state": from_state,
            "to_state": to_state,
            "reason_code": reason_code,
            "actor": actor,
        }.items():
            self._require_non_empty(name, value)
        if kind not in _ACTION_KINDS:
            raise ValidationError(f"unknown supervisor action kind {kind!r}")
        if candidate_sha is not None and not _GIT_SHA_RE.fullmatch(candidate_sha):
            raise ValidationError("candidate_sha must be a full hexadecimal git object id")
        validated_evidence = self._validate_evidence(evidence)
        detail_payload = self._mapping_or_empty(details, "details")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            self._task_row(conn, task_id)
            existing = conn.execute(
                "SELECT * FROM supervisor_actions WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                expected = (
                    task_id,
                    kind,
                    from_state,
                    to_state,
                    candidate_sha,
                    reason_code,
                    _json(validated_evidence),
                )
                observed = (
                    existing["task_id"],
                    existing["kind"],
                    existing["from_state"],
                    existing["to_state"],
                    existing["candidate_sha"],
                    existing["reason_code"],
                    existing["evidence_json"],
                )
                if observed != expected:
                    raise ValidationError(
                        f"idempotency key {idempotency_key!r} was reused for a different action"
                    )
                return self._action_from_row(existing)
            created_at = _utc_now()
            conn.execute(
                """
                INSERT INTO supervisor_actions(
                    id, idempotency_key, task_id, kind, from_state, to_state,
                    candidate_sha, reason_code, evidence_json, details_json, status,
                    created_at, applied_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'planned', ?, NULL)
                """,
                (
                    action_id,
                    idempotency_key,
                    task_id,
                    kind,
                    from_state,
                    to_state,
                    candidate_sha,
                    reason_code,
                    _json(validated_evidence),
                    _json(detail_payload),
                    created_at,
                ),
            )
            self._append_event(
                conn,
                task_id=task_id,
                event_type="supervisor_action_planned",
                from_state=None,
                to_state=None,
                actor=actor,
                evidence=validated_evidence,
                details={
                    "action_id": action_id,
                    "idempotency_key": idempotency_key,
                    "kind": kind,
                    "from_state": from_state,
                    "to_state": to_state,
                    "reason_code": reason_code,
                },
            )
            row = conn.execute(
                "SELECT * FROM supervisor_actions WHERE id = ?", (action_id,)
            ).fetchone()
            assert row is not None
            return self._action_from_row(row)

        return self._write(operation)

    def finish_action(
        self,
        idempotency_key: str,
        *,
        status: str = "applied",
        details: Mapping[str, Any] | None = None,
        actor: str = "supervisor",
    ) -> dict[str, Any]:
        """Mark a planned action applied or failed without duplicating its event."""

        self._require_non_empty("idempotency_key", idempotency_key)
        self._require_non_empty("actor", actor)
        if status not in {"applied", "failed"}:
            raise ValidationError("action status must be applied or failed")
        detail_payload = self._mapping_or_empty(details, "details")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            row = conn.execute(
                "SELECT * FROM supervisor_actions WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"supervisor action {idempotency_key} does not exist")
            if row["status"] == status:
                return self._action_from_row(row)
            if row["status"] != "planned":
                raise ValidationError(
                    f"cannot change action {idempotency_key} from {row['status']} to {status}"
                )
            applied_at = _utc_now()
            merged_details = {**_json_from_db(row["details_json"]), **detail_payload}
            conn.execute(
                """
                UPDATE supervisor_actions
                   SET status = ?, details_json = ?, applied_at = ?
                 WHERE id = ? AND status = 'planned'
                """,
                (status, _json(merged_details), applied_at, row["id"]),
            )
            self._append_event(
                conn,
                task_id=row["task_id"],
                event_type=f"supervisor_action_{status}",
                from_state=None,
                to_state=None,
                actor=actor,
                evidence=_json_from_db(row["evidence_json"]),
                details={"action_id": row["id"], "kind": row["kind"], **detail_payload},
            )
            updated = conn.execute(
                "SELECT * FROM supervisor_actions WHERE id = ?", (row["id"],)
            ).fetchone()
            assert updated is not None
            return self._action_from_row(updated)

        return self._write(operation)

    def list_actions(self, task_id: str) -> list[dict[str, Any]]:
        """Return the durable supervisor decision history for a task."""

        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            return [
                self._action_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM supervisor_actions WHERE task_id = ? ORDER BY created_at, id",
                    (task_id,),
                )
            ]
        finally:
            conn.close()

    def record_artifact(
        self,
        *,
        artifact_id: str,
        task_id: str,
        kind: str,
        stage: str,
        git_sha: str | None = None,
        sha256: str | None = None,
        path: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record an immutable content-addressed supervisor artifact idempotently."""

        for name, value in {
            "artifact_id": artifact_id,
            "task_id": task_id,
            "kind": kind,
            "stage": stage,
        }.items():
            self._require_non_empty(name, value)
        if git_sha is not None and not _GIT_SHA_RE.fullmatch(git_sha):
            raise ValidationError("artifact git_sha must be a full hexadecimal git object id")
        if sha256 is not None and not _SHA256_RE.fullmatch(sha256):
            raise ValidationError("artifact sha256 must be lowercase 64-character hexadecimal")
        if git_sha is None and sha256 is None:
            raise ValidationError("artifact requires git_sha or sha256")
        if path is not None and not isinstance(path, str):
            raise ValidationError("artifact path must be a string or null")
        payload_value = self._mapping_or_empty(payload, "payload")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            self._task_row(conn, task_id)
            existing = conn.execute(
                "SELECT * FROM supervisor_artifacts WHERE id = ?", (artifact_id,)
            ).fetchone()
            expected = (task_id, kind, stage, git_sha, sha256, path, _json(payload_value))
            if existing is not None:
                observed = tuple(
                    existing[name]
                    for name in (
                        "task_id",
                        "kind",
                        "stage",
                        "git_sha",
                        "sha256",
                        "path",
                        "payload_json",
                    )
                )
                if observed != expected:
                    raise ValidationError(f"artifact id {artifact_id!r} was reused")
                return self._artifact_from_row(existing)
            conn.execute(
                """
                INSERT INTO supervisor_artifacts(
                    id, task_id, kind, stage, git_sha, sha256, path, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (artifact_id, *expected, _utc_now()),
            )
            row = conn.execute(
                "SELECT * FROM supervisor_artifacts WHERE id = ?", (artifact_id,)
            ).fetchone()
            assert row is not None
            # Only a new row is announced (the call is idempotent), in the same transaction as the insert.
            # ``bytes`` is the on-disk size when the artifact has a file; ``None`` means unknown, never a guess.
            self._append_event(
                conn,
                task_id=task_id,
                event_type="artifact_recorded",
                from_state=None,
                to_state=None,
                actor="supervisor",
                evidence=[{"kind": "artifact", "id": artifact_id, "sha256": sha256, "git_sha": git_sha, "path": path}],
                details={"artifact_id": artifact_id, "artifact_kind": kind, "stage": stage, "bytes": _file_size(path)},
            )
            return self._artifact_from_row(row)

        return self._write(operation)

    def atomically(self, operation: Callable[[], T]) -> T:
        """Run ``operation`` (store writes) in one transaction: all of its writes commit together or none do.

        A nested call runs in a SAVEPOINT: a caught inner failure rolls back its own writes only."""

        return self._write(lambda conn: operation())

    def append_event_once(
        self,
        *,
        task_id: str,
        event_type: str,
        dedup_key: str,
        details: Mapping[str, Any],
        evidence: Iterable[Mapping[str, Any]],
        actor: str = "supervisor",
    ) -> bool:
        """Append one durable event unless this task already has one of that type with the same ``dedup_key``.

        Returns whether it was appended. Used for facts the supervisor observes (cost, flaky tests) so that a
        replay after a crash never repeats them.
        """

        self._require_non_empty("dedup_key", dedup_key)

        def operation(conn: sqlite3.Connection) -> bool:
            self._task_row(conn, task_id)
            for existing in conn.execute(
                "SELECT details_json FROM events WHERE task_id = ? AND event_type = ?", (task_id, event_type)
            ):
                recorded = _json_from_db(existing["details_json"])
                if isinstance(recorded, dict) and recorded.get("dedup_key") == dedup_key:
                    return False
            self._append_event(
                conn,
                task_id=task_id,
                event_type=event_type,
                from_state=None,
                to_state=None,
                actor=actor,
                evidence=evidence,
                details={**details, "dedup_key": dedup_key},
            )
            if event_type == "cost_recorded" and isinstance(details.get("usd"), (int, float)) and not isinstance(details["usd"], bool) and 0 <= details["usd"] < float("inf"):
                conn.execute(
                    "UPDATE budget_reservations SET settled_at=? WHERE task_id=? AND invocation_id=? AND settled_at IS NULL",
                    (_utc_now(), task_id, dedup_key),
                )
            return True

        return self._write(operation)

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM supervisor_artifacts WHERE id = ?", (artifact_id,)
            ).fetchone()
            return self._artifact_from_row(row) if row is not None else None
        finally:
            conn.close()

    def list_artifacts(self, task_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            return [
                self._artifact_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM supervisor_artifacts WHERE task_id = ? ORDER BY created_at, id",
                    (task_id,),
                )
            ]
        finally:
            conn.close()

    def record_worktree(
        self,
        *,
        execution_id: str,
        task_id: str,
        role: str,
        branch: str,
        path: str,
        base_sha: str,
        status: str = "active",
    ) -> dict[str, Any]:
        """Record one execution-scoped worktree before provider invocation."""

        for name, value in {
            "execution_id": execution_id,
            "task_id": task_id,
            "role": role,
            "branch": branch,
            "path": path,
            "base_sha": base_sha,
            "status": status,
        }.items():
            self._require_non_empty(name, value)
        if role not in {"implement", "revise", "review", "integration"}:
            raise ValidationError(f"invalid worktree role {role!r}")
        if status not in {"active", "retained", "retired"}:
            raise ValidationError(f"invalid worktree status {status!r}")
        if not _GIT_SHA_RE.fullmatch(base_sha):
            raise ValidationError("worktree base_sha must be a full hexadecimal git object id")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            self._task_row(conn, task_id)
            row = conn.execute(
                "SELECT * FROM supervisor_worktrees WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            expected = (task_id, role, branch, path, base_sha)
            if row is not None:
                observed = tuple(row[name] for name in ("task_id", "role", "branch", "path", "base_sha"))
                if observed != expected:
                    raise ValidationError(f"worktree execution id {execution_id!r} was reused")
                return self._worktree_from_row(row)
            conn.execute(
                """
                INSERT INTO supervisor_worktrees(
                    execution_id, task_id, role, branch, path, base_sha, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (execution_id, *expected, status, _utc_now()),
            )
            created = conn.execute(
                "SELECT * FROM supervisor_worktrees WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            assert created is not None
            return self._worktree_from_row(created)

        return self._write(operation)

    def get_worktree(self, execution_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM supervisor_worktrees WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            return self._worktree_from_row(row) if row is not None else None
        finally:
            conn.close()

    def set_worktree_status(self, execution_id: str, status: str) -> dict[str, Any]:
        """Move an execution worktree record to ``retained`` or ``retired`` (never back to ``active``)."""

        self._require_non_empty("execution_id", execution_id)
        if status not in {"retained", "retired"}:
            raise ValidationError(f"invalid worktree disposition {status!r}")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            row = conn.execute(
                "SELECT * FROM supervisor_worktrees WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"unknown worktree execution {execution_id!r}")
            if row["status"] == "retired" and status != "retired":
                raise ValidationError("a retired worktree cannot be reopened")
            conn.execute(
                "UPDATE supervisor_worktrees SET status = ? WHERE execution_id = ?", (status, execution_id)
            )
            return self._worktree_from_row(
                conn.execute(
                    "SELECT * FROM supervisor_worktrees WHERE execution_id = ?", (execution_id,)
                ).fetchone()
            )

        return self._write(operation)

    def list_worktrees(self, task_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            return [
                self._worktree_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM supervisor_worktrees WHERE task_id = ? ORDER BY created_at, execution_id",
                    (task_id,),
                )
            ]
        finally:
            conn.close()

    def record_test_result(self, result: Mapping[str, Any], *, require_active: bool = False) -> dict[str, Any]:
        """Persist one deterministic command result for an exact candidate SHA."""

        required = {
            "id",
            "task_id",
            "stage",
            "candidate_sha",
            "test_id",
            "command",
            "status",
            "exit_code",
            "duration_seconds",
            "stdout_path",
            "stdout_sha256",
            "stderr_path",
            "stderr_sha256",
        }
        missing = required - set(result)
        if missing:
            raise ValidationError(f"test result missing fields: {', '.join(sorted(missing))}")
        if result["stage"] not in {"candidate", "integration"}:
            raise ValidationError("test result stage must be candidate or integration")
        if result["status"] not in {
            "succeeded",
            "failed",
            "timed_out",
            "cancelled",
            "start_failed",
        }:
            raise ValidationError("test result has unknown status")
        if not isinstance(result["command"], (list, tuple)) or not result["command"]:
            raise ValidationError("test result command must be a non-empty argv list")
        if not _GIT_SHA_RE.fullmatch(str(result["candidate_sha"])):
            raise ValidationError("test result candidate_sha must be a full git object id")
        for name in ("stdout_sha256", "stderr_sha256"):
            if not _SHA256_RE.fullmatch(str(result[name])):
                raise ValidationError(f"test result {name} must be lowercase sha256")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, str(result["task_id"]))
            if require_active and (task['state'] != {'candidate':'SELF_TEST', 'integration':'INTEGRATION'}[result['stage']]
                    or conn.execute('SELECT mode FROM control_state WHERE singleton = 1').fetchone()['mode'] == 'STOPPED'):
                raise ClaimUnavailableError('verification completion no longer owns an active stage')
            row = conn.execute(
                "SELECT * FROM supervisor_test_results WHERE id = ?", (result["id"],)
            ).fetchone()
            if row is not None:
                existing = self._test_result_from_row(row)
                expected = {
                    key: list(value) if key == "command" else value
                    for key, value in result.items()
                    if key in required
                }
                observed = {key: existing[key] for key in required}
                if observed != expected:
                    raise ValidationError(f"test result id {result['id']!r} was reused")
                return existing
            conn.execute(
                """
                INSERT INTO supervisor_test_results(
                    id, task_id, stage, candidate_sha, test_id, command_json, status,
                    exit_code, duration_seconds, stdout_path, stdout_sha256, stderr_path,
                    stderr_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result["id"],
                    result["task_id"],
                    result["stage"],
                    result["candidate_sha"],
                    result["test_id"],
                    _json(list(result["command"])),
                    result["status"],
                    result["exit_code"],
                    float(result["duration_seconds"]),
                    result["stdout_path"],
                    result["stdout_sha256"],
                    result["stderr_path"],
                    result["stderr_sha256"],
                    _utc_now(),
                ),
            )
            created = conn.execute(
                "SELECT * FROM supervisor_test_results WHERE id = ?", (result["id"],)
            ).fetchone()
            assert created is not None
            return self._test_result_from_row(created)

        return self._write(operation)

    def list_test_results(
        self, task_id: str, *, stage: str | None = None, candidate_sha: str | None = None
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            clauses = ["task_id = ?"]
            params: list[Any] = [task_id]
            if stage is not None:
                clauses.append("stage = ?")
                params.append(stage)
            if candidate_sha is not None:
                clauses.append("candidate_sha = ?")
                params.append(candidate_sha)
            query = "SELECT * FROM supervisor_test_results WHERE " + " AND ".join(clauses)
            query += " ORDER BY created_at, id"
            return [self._test_result_from_row(row) for row in conn.execute(query, params)]
        finally:
            conn.close()

    def record_integration_result(self, result: Mapping[str, Any]) -> dict[str, Any]:
        """Persist the complete integration decision for one candidate."""

        required = {
            "id",
            "task_id",
            "candidate_sha",
            "previous_default_sha",
            "integrated_sha",
            "rebase_status",
            "tests_passed",
            "fast_forwarded",
            "default_head_verified",
        }
        missing = required - set(result)
        if missing:
            raise ValidationError(f"integration result missing fields: {', '.join(sorted(missing))}")
        details = result.get("details", {})
        if not isinstance(details, Mapping):
            raise ValidationError("integration result details must be an object")
        for name in ("candidate_sha", "previous_default_sha"):
            if not _GIT_SHA_RE.fullmatch(str(result[name])):
                raise ValidationError(f"integration result {name} must be a full git object id")
        if result["integrated_sha"] is not None and not _GIT_SHA_RE.fullmatch(
            str(result["integrated_sha"])
        ):
            raise ValidationError("integration result integrated_sha must be a full git object id or null")
        for name in ("tests_passed", "fast_forwarded", "default_head_verified"):
            if not isinstance(result[name], bool):
                raise ValidationError(f"integration result {name} must be a boolean")
        if result["default_head_verified"] and not (
            result["tests_passed"]
            and result["fast_forwarded"]
            and result["integrated_sha"] is not None
        ):
            raise ValidationError(
                "verified default head requires tests, fast-forward, and an integrated SHA"
            )

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            self._task_row(conn, str(result["task_id"]))
            existing = conn.execute(
                "SELECT * FROM integration_results WHERE task_id = ? AND candidate_sha = ?",
                (result["task_id"], result["candidate_sha"]),
            ).fetchone()
            if existing is not None:
                observed = self._integration_from_row(existing)
                expected = {
                    "id": result["id"],
                    "task_id": result["task_id"],
                    "candidate_sha": result["candidate_sha"],
                    "previous_default_sha": result["previous_default_sha"],
                    "integrated_sha": result["integrated_sha"],
                    "rebase_status": result["rebase_status"],
                    "tests_passed": result["tests_passed"],
                    "fast_forwarded": result["fast_forwarded"],
                    "default_head_verified": result["default_head_verified"],
                    "details": dict(details),
                }
                if any(observed[key] != value for key, value in expected.items()):
                    raise ValidationError(
                        "integration result candidate was reused for different evidence"
                    )
                return observed
            conn.execute(
                """
                INSERT INTO integration_results(
                    id, task_id, candidate_sha, previous_default_sha, integrated_sha,
                    rebase_status, tests_passed, fast_forwarded, default_head_verified,
                    details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result["id"],
                    result["task_id"],
                    result["candidate_sha"],
                    result["previous_default_sha"],
                    result["integrated_sha"],
                    result["rebase_status"],
                    int(bool(result["tests_passed"])),
                    int(bool(result["fast_forwarded"])),
                    int(bool(result["default_head_verified"])),
                    _json(details),
                    _utc_now(),
                ),
            )
            row = conn.execute(
                "SELECT * FROM integration_results WHERE id = ?", (result["id"],)
            ).fetchone()
            assert row is not None
            return self._integration_from_row(row)

        return self._write(operation)

    def get_integration_result(self, task_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            row = conn.execute(
                "SELECT * FROM integration_results WHERE task_id = ? ORDER BY created_at DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            return self._integration_from_row(row) if row is not None else None
        finally:
            conn.close()

    def set_control_mode(
        self, mode: str, *, reason: str | None = None, actor: str = "operator"
    ) -> dict[str, Any]:
        """Durably set the global supervisor mode used by PAUSE/RESUME/STOP_ALL."""

        mode = mode.upper()
        if mode not in _CONTROL_MODES:
            raise ValidationError(f"unknown control mode {mode!r}")
        self._require_non_empty("actor", actor)
        if reason is not None and not reason.strip():
            raise ValidationError("control reason must be non-empty when provided")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            now = _utc_now()
            conn.execute(
                "UPDATE control_state SET mode = ?, reason = ?, updated_at = ? WHERE singleton = 1",
                (mode, reason, now),
            )
            conn.execute(
                "INSERT INTO control_events(id, mode, reason, actor, created_at) VALUES (?, ?, ?, ?, ?)",
                (_new_id("control"), mode, reason, actor, now),
            )
            return {"mode": mode, "reason": reason, "updated_at": now}

        return self._write(operation)

    def get_control_mode(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM control_state WHERE singleton = 1").fetchone()
            assert row is not None
            return {"mode": row["mode"], "reason": row["reason"], "updated_at": row["updated_at"]}
        finally:
            conn.close()

    def list_control_events(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            return [dict(row) for row in conn.execute("SELECT * FROM control_events ORDER BY sequence")]
        finally:
            conn.close()

    def acquire_integration_lock(self, task_id: str, owner_id: str) -> None:
        """Acquire the singleton integration lane transactionally."""

        self._require_non_empty("task_id", task_id)
        self._require_non_empty("owner_id", owner_id)

        def operation(conn: sqlite3.Connection) -> None:
            self._task_row(conn, task_id)
            existing = conn.execute("SELECT * FROM integration_lock WHERE singleton = 1").fetchone()
            if existing is not None:
                if existing["task_id"] == task_id and existing["owner_id"] == owner_id:
                    return
                raise ClaimUnavailableError(
                    f"integration lane is owned by task {existing['task_id']}"
                )
            conn.execute(
                "INSERT INTO integration_lock(singleton, task_id, owner_id, acquired_at) VALUES (1, ?, ?, ?)",
                (task_id, owner_id, _utc_now()),
            )

        self._write(operation)

    def release_integration_lock(self, task_id: str, owner_id: str) -> None:
        """Release only the caller's singleton integration lane."""

        def operation(conn: sqlite3.Connection) -> None:
            conn.execute(
                "DELETE FROM integration_lock WHERE singleton = 1 AND task_id = ? AND owner_id = ?",
                (task_id, owner_id),
            )

        self._write(operation)

    # --- revise intake, per-task hold and the action ledger (migration 0005) -----------------------

    REVISABLE_STATES = frozenset({TaskState.DONE, TaskState.BLOCKED, TaskState.ESCALATED})

    @staticmethod
    def _ledger_replay(
        conn: sqlite3.Connection, task_id: str, key: str, request_sha256: str
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM api_action_ledger WHERE task_id = ? AND idempotency_key = ?", (task_id, key)
        ).fetchone()
        if row is None:
            return None
        if row["request_sha256"] != request_sha256:
            raise IdempotencyConflictError(
                f"idempotency key {key!r} was already used for a different request on task {task_id}"
            )
        return _json_from_db(row["result_json"])

    @staticmethod
    def _ledger_put(
        conn: sqlite3.Connection, task_id: str, key: str, action: str, request_sha256: str, result: Mapping[str, Any]
    ) -> None:
        conn.execute(
            "INSERT INTO api_action_ledger(task_id, idempotency_key, action, request_sha256, result_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, key, action, request_sha256, _json(result), _utc_now()),
        )

    @staticmethod
    def _last_sequence(conn: sqlite3.Connection, task_id: str) -> int:
        return conn.execute("SELECT MAX(sequence) AS s FROM events WHERE task_id = ?", (task_id,)).fetchone()["s"] or 1

    def request_revision(
        self, task_id: str, *, idempotency_key: str, request_sha256: str, feedback: str, actor: str = "operator"
    ) -> dict[str, Any]:
        """Write revise intake. Never changes the task state; the supervisor reconciles it.

        Returns ``{accepted, state, reason, event_sequence, replayed}``. Refusals (state, pending revision)
        are reported with ``accepted: False`` and are not recorded in the ledger, so a retry after the
        task reaches a revisable state works under the same key.
        """

        self._require_non_empty("idempotency_key", idempotency_key)
        self._require_non_empty("feedback", feedback)

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, task_id)
            replay = self._ledger_replay(conn, task_id, idempotency_key, request_sha256)
            if replay is not None:
                row = conn.execute(
                    "SELECT status, refused_reason FROM task_revisions WHERE task_id = ? AND idempotency_key = ?",
                    (task_id, idempotency_key),
                ).fetchone()
                if row is not None and row["status"] == "refused":
                    return {**replay, "accepted": False, "status": "refused", "reason": row["refused_reason"], "replayed": True}
                if row is not None and row["status"] == "applied":
                    return {**replay, "status": "applied", "reason": "revision applied", "replayed": True}
                return {**replay, "status": "pending", "replayed": True}
            state = self._parse_state(task["state"])

            def refused(reason: str) -> dict[str, Any]:
                return {"accepted": False, "state": state.value, "reason": reason,
                        "event_sequence": self._last_sequence(conn, task_id), "replayed": False}

            if conn.execute("SELECT 1 FROM revision_withdrawals WHERE task_id=? AND revision_key=?",
                            (task_id, idempotency_key)).fetchone():
                return {**refused("revision withdrawn by owner"), "status": "refused"}
            if conn.execute("SELECT 1 FROM task_cancellations WHERE task_id=? AND status='pending'", (task_id,)).fetchone():
                return {**refused("task cancellation pending"), "status": "refused"}
            if state not in self.REVISABLE_STATES:
                allowed = ", ".join(sorted(s.value for s in self.REVISABLE_STATES))
                return refused(f"cannot revise a task in state {state.value}; revise needs one of: {allowed}")
            if state is TaskState.BLOCKED and task["state_reason"] == HIGH_RISK_BLOCK_REASON:
                return refused(self.HIGH_RISK_REVISION_REFUSAL)
            if conn.execute(
                "SELECT 1 FROM task_revisions WHERE task_id = ? AND status = 'pending'", (task_id,)
            ).fetchone():
                return refused("a revision is already pending for this task")
            digest = hashlib.sha256(feedback.encode("utf-8")).hexdigest()
            now = _utc_now()
            cursor = conn.execute(
                "INSERT INTO task_revisions(task_id, idempotency_key, feedback, feedback_sha256, requested_from_state,"
                " requested_by, requested_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (task_id, idempotency_key, feedback, digest, state.value, actor, now),
            )
            self._append_event(
                conn, task_id=task_id, event_type="revision_requested", from_state=state, to_state=state,
                actor=actor, evidence=self._task_evidence(task),
                details={"revision_id": cursor.lastrowid, "feedback_sha256": digest, "feedback_bytes": len(feedback.encode("utf-8"))},
            )
            result = {"accepted": True, "state": state.value, "status": "pending",
                      "reason": "revision queued; the supervisor will start a new attempt",
                      "event_sequence": self._last_sequence(conn, task_id)}
            self._ledger_put(conn, task_id, idempotency_key, "revise", request_sha256, result)
            return {**result, "replayed": False}

        return self._write(operation)

    HIGH_RISK_REVISION_REFUSAL = (
        f"the task is blocked with {HIGH_RISK_BLOCK_REASON}: approve it with retry before revising"
    )

    def _refuse_pending_revisions(
        self, conn: sqlite3.Connection, task: sqlite3.Row, state: TaskState, actor: str, now: str,
        reason: str = HIGH_RISK_REVISION_REFUSAL,
    ) -> list[int]:
        rows = conn.execute(
            "SELECT id FROM task_revisions WHERE task_id = ? AND status = 'pending' ORDER BY id", (task["id"],)
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE task_revisions SET status = 'refused', refused_at = ?, refused_reason = ? WHERE id = ?",
                (now, reason, row["id"]),
            )
            self._append_event(
                conn, task_id=task["id"], event_type="revision_refused", from_state=state, to_state=state,
                actor=actor, evidence=self._task_evidence(task),
                details={"revision_id": row["id"], "reason": reason},
            )
        return [row["id"] for row in rows]

    def begin_revision(self, task_id: str, *, actor: str = "supervisor") -> dict[str, Any] | None:
        """Reconcile the oldest pending revision into READY, atomically.

        Returns the revision (with ``attempt_number``, the attempt that will carry its feedback) or ``None``
        when there is nothing to do: no pending revision, the task is paused, its state is not revisable, or it is
        BLOCKED with ``HIGH_RISK_BLOCK_REASON`` (only ``retry`` releases that).
        DONE/BLOCKED/ESCALATED -> READY is an edge only this method may take. The retry budget restarts.
        """

        def operation(conn: sqlite3.Connection) -> dict[str, Any] | None:
            task = self._task_row(conn, task_id)
            row = conn.execute(
                "SELECT * FROM task_revisions WHERE task_id = ? AND status = 'pending' ORDER BY id LIMIT 1", (task_id,)
            ).fetchone()
            if row is None or conn.execute("SELECT 1 FROM task_holds WHERE task_id = ?", (task_id,)).fetchone():
                return None
            source = self._parse_state(task["state"])
            if conn.execute("SELECT 1 FROM task_cancellations WHERE task_id=? AND status='pending'", (task_id,)).fetchone():
                return None
            if source not in self.REVISABLE_STATES or self._continuations(conn, task_id):
                return None
            if source is TaskState.BLOCKED and task["state_reason"] == HIGH_RISK_BLOCK_REASON:
                self._refuse_pending_revisions(conn, task, source, actor, _utc_now())
                return None
            self._assert_dependencies_satisfied(conn, task_id)
            now = _utc_now()
            attempt = conn.execute(
                "SELECT COALESCE(MAX(attempt_number), 0) + 1 AS n FROM task_attempts WHERE task_id = ?", (task_id,)
            ).fetchone()["n"]
            conn.execute(
                "UPDATE tasks SET state = 'READY', state_reason = NULL, retry_count = 0, claimed_by = NULL,"
                " claimed_at = NULL, updated_at = ?, version = version + 1 WHERE id = ?",
                (now, task_id),
            )
            conn.execute(
                "UPDATE task_revisions SET status = 'applied', applied_at = ?, attempt_number = ? WHERE id = ?",
                (now, attempt, row["id"]),
            )
            self._append_event(
                conn, task_id=task_id, event_type="task_transitioned", from_state=source, to_state=TaskState.READY,
                actor=actor, evidence=self._task_evidence(task),
                details={"reason": "revision", "revision_id": row["id"], "attempt_number": attempt,
                         "retry_count": 0, "feedback_sha256": row["feedback_sha256"]},
            )
            return {**dict(row), "status": "applied", "attempt_number": attempt}

        return self._write(operation)

    def list_revisions(self, task_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            return [dict(r) for r in conn.execute("SELECT * FROM task_revisions WHERE task_id = ? ORDER BY id", (task_id,))]
        finally:
            conn.close()

    def set_task_hold(
        self, task_id: str, *, hold: bool, idempotency_key: str, request_sha256: str,
        reason: str | None = None, actor: str = "operator",
    ) -> dict[str, Any]:
        """Per-task pause (``hold=True``) or resume. Idempotent by key and by state."""

        self._require_non_empty("idempotency_key", idempotency_key)
        action = "pause" if hold else "resume"

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, task_id)
            replay = self._ledger_replay(conn, task_id, idempotency_key, request_sha256)
            if replay is not None:
                return {**replay, "replayed": True}
            state = self._parse_state(task["state"])
            held = conn.execute("SELECT 1 FROM task_holds WHERE task_id = ?", (task_id,)).fetchone() is not None
            if hold and state is TaskState.CANCELLED:
                return {"accepted": False, "state": state.value, "replayed": False,
                        "reason": "cannot pause a CANCELLED task",
                        "event_sequence": self._last_sequence(conn, task_id)}
            if held == hold:
                result = {"accepted": True, "state": state.value, "reason": f"already {'paused' if hold else 'not paused'}",
                          "event_sequence": self._last_sequence(conn, task_id)}
            else:
                if hold:
                    conn.execute("INSERT INTO task_holds(task_id, reason, actor, created_at) VALUES (?, ?, ?, ?)",
                                 (task_id, reason, actor, _utc_now()))
                else:
                    conn.execute("DELETE FROM task_holds WHERE task_id = ?", (task_id,))
                self._append_event(
                    conn, task_id=task_id, event_type="task_paused" if hold else "task_resumed",
                    from_state=state, to_state=state, actor=actor, evidence=self._task_evidence(task),
                    details={"reason": reason},
                )
                result = {"accepted": True, "state": state.value, "reason": reason,
                          "event_sequence": self._last_sequence(conn, task_id)}
            self._ledger_put(conn, task_id, idempotency_key, action, request_sha256, result)
            return {**result, "replayed": False}

        return self._write(operation)

    def get_task_hold(self, task_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM task_holds WHERE task_id = ?", (task_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def is_task_paused(self, task_id: str) -> bool:
        return self.get_task_hold(task_id) is not None

    # --- atomic idempotent intake (Execution API submit) ------------------------------------------

    def _replay_intake(
        self, conn: sqlite3.Connection, task_id: str, contract: Mapping[str, Any], contract_key: str
    ) -> dict[str, Any] | None:
        """Compare an existing task's stored contract with ``contract``; the task's state is left as it is.

        Runs inside the caller's write transaction. Raises ``IdempotencyConflictError`` on a different contract.
        """

        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        previous = _json_from_db(row["contract_json"]).get(contract_key)
        if previous != contract.get(contract_key):
            raise IdempotencyConflictError(
                f"task {task_id} already exists for this idempotency key with a different contract"
            )
        return self._task_from_row(row)

    def replay_intake(
        self, task_id: str, *, contract: Mapping[str, Any], contract_key: str = "execution_api",
    ) -> dict[str, Any] | None:
        """One transaction: ``None`` if the task does not exist, else compare its contract and return it."""

        return self._write(lambda conn: self._replay_intake(conn, task_id, contract, contract_key))

    def submit_intake(
        self, task_id: str, project_id: str, title: str, base_sha: str, *, contract: Mapping[str, Any],
        max_retries: int, actor: str = "orchidctl", contract_key: str = "execution_api",
    ) -> tuple[dict[str, Any], bool]:
        """Compare-or-insert the task, as DRAFT, in one ``BEGIN IMMEDIATE`` transaction. The supervisor's accept step
        (ticket, repository checks, the ``high_risk`` gate) takes it out of DRAFT; intake never does.

        Two processes submitting the same key serialize here: the second sees the first's committed task and
        goes through the same contract comparison as any replay, so a different contract is a conflict and
        never an acknowledged replay. Returns ``(task, created)``.
        """

        def operation(conn: sqlite3.Connection) -> tuple[dict[str, Any], bool]:
            existing = self._replay_intake(conn, task_id, contract, contract_key)
            if existing is not None:
                return existing, False
            self.create_task(
                task_id, project_id, title, base_sha, contract=contract, max_retries=max_retries, actor=actor
            )
            return self._task_from_row(self._task_row(conn, task_id)), True

        return self._write(operation)

    # --- cancel intake (migration 0006) -------------------------------------------------------------

    @staticmethod
    def _cancel_receipt(task_state: str, row: sqlite3.Row, event_sequence: int) -> dict[str, Any]:
        status = row["status"]
        if status == "pending":
            reason = "cancellation queued; the supervisor will apply or refuse it"
        else:
            reason = row["result_reason"] or row["reason"]
        return {"accepted": status != "refused", "status": status, "state": task_state, "reason": reason,
                "event_sequence": event_sequence}

    def request_cancellation(
        self, task_id: str, *, idempotency_key: str, request_sha256: str, reason: str | None = None,
        actor: str = "operator", revision_key: str | None = None,
    ) -> dict[str, Any]:
        """Write cancel intake. Never changes the task state; the supervisor applies or refuses it.

        Returns ``{accepted, status, state, reason, event_sequence, replayed}`` where ``status`` is ``pending``
        (queued), ``applied`` (the task is CANCELLED, including an already-cancelled task) or ``refused``.
        An ordinary DONE task has no edge to CANCELLED. A revision key can instead be withdrawn
        while still pending, even when its POST is in flight. A replay reports the original outcome.
        """

        self._require_non_empty("idempotency_key", idempotency_key)

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, task_id)
            replay = self._ledger_replay(conn, task_id, idempotency_key, request_sha256)
            if replay is not None:
                row = conn.execute(
                    "SELECT * FROM task_cancellations WHERE task_id = ? AND idempotency_key = ?",
                    (task_id, idempotency_key),
                ).fetchone()
                if row is not None:
                    return {**self._cancel_receipt(task["state"], row, replay["event_sequence"]), "replayed": True}
                return {**replay, "state": task["state"], "replayed": True}
            state = self._parse_state(task["state"])
            if revision_key is not None:
                self._require_non_empty("revision_key", revision_key)
                if revision_key == idempotency_key:
                    raise IdempotencyConflictError("cancel and revise need distinct operation ids")
                target = conn.execute("SELECT id,status FROM task_revisions WHERE task_id=? AND idempotency_key=?",
                                      (task_id, revision_key)).fetchone()
                if target is None or target["status"] != "applied":
                    # The withdrawal and revision intake serialize on this database. If the
                    # revise POST arrives later, it cannot revive the original operation.
                    now = _utc_now()
                    conn.execute("INSERT OR IGNORE INTO revision_withdrawals VALUES (?,?,?)", (task_id, revision_key, now))
                    if target is not None and target["status"] == "pending":
                        # At most one pending revision per task, enforced at request_revision.
                        self._refuse_pending_revisions(conn, task, state, actor, now, "revision withdrawn by owner")
                    result = {"accepted": True, "status": "applied", "state": state.value,
                              "reason": "revision withdrawn", "event_sequence": self._last_sequence(conn, task_id)}
                    self._ledger_put(conn, task_id, idempotency_key, "cancel", request_sha256, result)
                    return {**result, "replayed": False}
                if conn.execute("SELECT 1 FROM task_revisions WHERE task_id=? AND id>? AND status IN ('pending','applied')",
                                (task_id, target["id"])).fetchone():
                    result = {"accepted": False, "status": "refused", "state": state.value,
                              "reason": "a newer revision exists", "event_sequence": self._last_sequence(conn, task_id)}
                    self._ledger_put(conn, task_id, idempotency_key, "cancel", request_sha256, result)
                    return {**result, "replayed": False}
            if state is TaskState.CANCELLED:
                result = {"accepted": True, "status": "applied", "state": state.value, "reason": "already cancelled",
                          "event_sequence": self._last_sequence(conn, task_id)}
                self._ledger_put(conn, task_id, idempotency_key, "cancel", request_sha256, result)
                return {**result, "replayed": False}
            if TaskState.CANCELLED not in ALLOWED_TRANSITIONS[state]:
                return {"accepted": False, "status": "refused", "state": state.value, "replayed": False,
                        "reason": f"cannot transition {state.value} -> CANCELLED",
                        "event_sequence": self._last_sequence(conn, task_id)}
            now = _utc_now()
            cursor = conn.execute(
                "INSERT INTO task_cancellations(task_id, idempotency_key, reason, requested_by, requested_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (task_id, idempotency_key, reason, actor, now),
            )
            self._append_event(
                conn, task_id=task_id, event_type="cancel_requested", from_state=state, to_state=state,
                actor=actor, evidence=self._task_evidence(task),
                details={"cancellation_id": cursor.lastrowid, "reason": reason},
            )
            result = {"accepted": True, "status": "pending", "state": state.value,
                      "reason": "cancellation queued; the supervisor will apply or refuse it",
                      "event_sequence": self._last_sequence(conn, task_id)}
            self._ledger_put(conn, task_id, idempotency_key, "cancel", request_sha256, result)
            return {**result, "replayed": False}

        return self._write(operation)

    def reconcile_cancellations(self, task_id: str, *, actor: str = "supervisor") -> list[dict[str, Any]]:
        """Apply or refuse every pending cancellation of ``task_id``, oldest first, in one transaction.

        A cancellation is applied through the transition table (``task_transitioned`` event by ``actor``) and
        refused (``cancel_refused`` event) when the table has no edge from the task's current state. Both
        outcomes are recorded on the intake row. Cancel is honoured while the task is paused.
        """

        def operation(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT * FROM task_cancellations WHERE task_id = ? AND status = 'pending' ORDER BY id", (task_id,)
            ).fetchall()
            resolved: list[dict[str, Any]] = []
            for row in rows:
                task = self._task_row(conn, task_id)
                state = self._parse_state(task["state"])
                now = _utc_now()
                if state is TaskState.CANCELLED:
                    status, note = "applied", "already cancelled"
                else:
                    try:
                        self.transition_task(
                            task_id, TaskState.CANCELLED, evidence=self._task_evidence(task), actor=actor,
                            reason=row["reason"],
                        )
                        status, note = "applied", row["reason"] or "cancelled"
                    except InvalidTransitionError as error:
                        status, note = "refused", str(error)
                        self._append_event(
                            conn, task_id=task_id, event_type="cancel_refused", from_state=state, to_state=state,
                            actor=actor, evidence=self._task_evidence(task),
                            details={"cancellation_id": row["id"], "reason": note},
                        )
                conn.execute(
                    "UPDATE task_cancellations SET status = ?, resolved_at = ?, result_reason = ? WHERE id = ?",
                    (status, now, note[:2000], row["id"]),
                )
                resolved.append({"id": row["id"], "idempotency_key": row["idempotency_key"], "status": status,
                                 "reason": note})
            return resolved

        return self._write(operation)

    # --- retry intake (migration 0007) ------------------------------------------------------------

    RETRYABLE_BY_OWNER = frozenset({TaskState.BLOCKED, TaskState.RETRYABLE})

    @staticmethod
    def _retry_receipt(task_state: str, row: sqlite3.Row, event_sequence: int) -> dict[str, Any]:
        status = row["status"]
        reason = "retry queued; the supervisor will apply or refuse it" if status == "pending" else (
            row["result_reason"] or row["reason"])
        return {"accepted": status != "refused", "status": status, "state": task_state, "reason": reason,
                "event_sequence": event_sequence}

    def request_retry(
        self, task_id: str, *, idempotency_key: str, request_sha256: str, reason: str | None = None,
        actor: str = "operator",
    ) -> dict[str, Any]:
        """Write retry intake for a BLOCKED or RETRYABLE task. Never changes the task state.

        Returns ``{accepted, status, state, reason, event_sequence, replayed}``; ``status`` is ``pending`` once queued.
        Any other state is refused at intake (``accepted: False``, not recorded), as is a second retry while one is
        pending. ESCALATED and PROVIDER_WAIT are not owner-retryable here (``revise`` and the wait reconciler own them).
        """

        self._require_non_empty("idempotency_key", idempotency_key)

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, task_id)
            replay = self._ledger_replay(conn, task_id, idempotency_key, request_sha256)
            if replay is not None:
                row = conn.execute(
                    "SELECT * FROM task_retries WHERE task_id = ? AND idempotency_key = ?", (task_id, idempotency_key)
                ).fetchone()
                if row is not None:
                    return {**self._retry_receipt(task["state"], row, replay["event_sequence"]), "replayed": True}
                return {**replay, "state": task["state"], "replayed": True}
            state = self._parse_state(task["state"])

            def refused(why: str) -> dict[str, Any]:
                return {"accepted": False, "status": "refused", "state": state.value, "reason": why,
                        "event_sequence": self._last_sequence(conn, task_id), "replayed": False}

            if state not in self.RETRYABLE_BY_OWNER:
                allowed = ", ".join(sorted(s.value for s in self.RETRYABLE_BY_OWNER))
                return refused(f"cannot retry a task in state {state.value}; retry needs one of: {allowed}")
            if conn.execute(
                "SELECT 1 FROM task_retries WHERE task_id = ? AND status = 'pending'", (task_id,)
            ).fetchone():
                return refused("a retry is already pending for this task")
            now = _utc_now()
            cursor = conn.execute(
                "INSERT INTO task_retries(task_id, idempotency_key, reason, requested_from_state, requested_by,"
                " requested_at) VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, idempotency_key, reason, state.value, actor, now),
            )
            self._append_event(
                conn, task_id=task_id, event_type="retry_requested", from_state=state, to_state=state,
                actor=actor, evidence=self._task_evidence(task),
                details={"retry_id": cursor.lastrowid, "reason": reason},
            )
            result = {"accepted": True, "status": "pending", "state": state.value,
                      "reason": "retry queued; the supervisor will apply or refuse it",
                      "event_sequence": self._last_sequence(conn, task_id)}
            self._ledger_put(conn, task_id, idempotency_key, "retry", request_sha256, result)
            return {**result, "replayed": False}

        return self._write(operation)

    def reconcile_retries(
        self, task_id: str, *, actor: str = "supervisor", resume_pull_request: bool = False,
        refuse_reason: str | None = None,
    ) -> list[dict[str, Any]]:
        """Apply or refuse every pending retry of ``task_id``, oldest first.

        Applying is the legal ``BLOCKED|RETRYABLE -> READY`` transition (a ``task_transitioned`` event by ``actor``);
        a task that is no longer in one of those states, or one the table or a review continuation forbids, is refused
        (``retry_refused`` event). With PR mode enabled, an owner retry of a publication failure resumes INTEGRATION.
        A paused task keeps its retry pending: the caller must not reconcile while paused. With ``refuse_reason`` every
        pending retry is refused with that reason (the caller found a precondition unmet, e.g. a remote worker of the
        task that is not confirmed stopped).
        """

        def operation(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT * FROM task_retries WHERE task_id = ? AND status = 'pending' ORDER BY id", (task_id,)
            ).fetchall()
            resolved: list[dict[str, Any]] = []
            for row in rows:
                task = self._task_row(conn, task_id)
                state = self._parse_state(task["state"])
                now = _utc_now()
                if refuse_reason is not None:
                    status, note = "refused", refuse_reason
                elif state not in self.RETRYABLE_BY_OWNER:
                    status, note = "refused", f"task is {state.value}, not BLOCKED or RETRYABLE"
                else:
                    if state is TaskState.BLOCKED and task["state_reason"] == HIGH_RISK_BLOCK_REASON:
                        self._refuse_pending_revisions(conn, task, state, actor, now)
                    try:
                        publishing = resume_pull_request and (task["state_reason"] or "").startswith(
                            PULL_REQUEST_FAILURE_PREFIX
                        )
                        self.transition_task(
                            task_id, TaskState.INTEGRATION if publishing else TaskState.READY,
                            evidence=self._task_evidence(task), actor=actor, reason="operator retry",
                            retry_pull_request=publishing,
                        )
                        status, note = "applied", row["reason"] or "retried"
                    except StateStoreError as error:
                        status, note = "refused", str(error)
                if status == "refused":
                    self._append_event(
                        conn, task_id=task_id, event_type="retry_refused", from_state=state, to_state=state,
                        actor=actor, evidence=self._task_evidence(task),
                        details={"retry_id": row["id"], "reason": note},
                    )
                conn.execute(
                    "UPDATE task_retries SET status = ?, resolved_at = ?, result_reason = ? WHERE id = ?",
                    (status, now, note[:2000], row["id"]),
                )
                resolved.append({"id": row["id"], "idempotency_key": row["idempotency_key"], "status": status,
                                 "reason": note})
            return resolved

        return self._write(operation)

    def list_retries(self, task_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            return [dict(r) for r in conn.execute("SELECT * FROM task_retries WHERE task_id = ? ORDER BY id", (task_id,))]
        finally:
            conn.close()

    @staticmethod
    def _cancel_pending(conn, task_id):
        return conn.execute(
            "SELECT 1 FROM task_cancellations WHERE task_id=? AND status='pending' LIMIT 1", (task_id,)
        ).fetchone() is not None

    def cancel_pending(self, task_id: str) -> bool:
        """Quick check for intake during a blocking verification or integration step."""
        conn = self._connect()
        try:
            return self._cancel_pending(conn, task_id)
        finally:
            conn.close()

    def list_cancellations(self, task_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            return [dict(r) for r in conn.execute(
                "SELECT * FROM task_cancellations WHERE task_id = ? ORDER BY id", (task_id,))]
        finally:
            conn.close()

    # --- scope amendments (migration 0008; docs/SCOPE_AMENDMENTS.md) --------------------------------

    SCOPE_GATE_PREFIX = "scope_amendment:"

    @staticmethod
    def _amendment(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        document = dict(row)
        document["paths"] = _json_from_db(document.pop("paths_json"))
        document["unmatched"] = _json_from_db(document.pop("unmatched_json"))
        document["path_decisions"] = _json_from_db(document.pop("path_decisions_json"))
        document["gate"] = f"scope_amendment:{document['id']}"
        return document

    def create_scope_amendment(
        self, task_id: str, *, execution_id: str, candidate_sha: str | None, source: str, paths: Sequence[str],
        unmatched: Sequence[str], reason: str | None, outcome: str, decided_by: str | None, rule: str | None,
        decision_reason: str, path_decisions: Mapping[str, Any],
        recheck: Callable[[Sequence[Mapping[str, Any]]], Mapping[str, Any]] | None = None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Record one amendment of a candidate and its decision (``outcome``: ``approved``, ``denied`` or ``pending``)
        with its events, in one transaction. Idempotent per ``(task, execution)``: a repeat after a restart returns the
        stored row and writes nothing (``created`` False). A pending one also announces ``approval_required``.

        ``(None, False)`` when the task is no longer in ``SELF_TEST`` (it was stopped or moved while the gate decided):
        nothing is recorded, so no gate is opened that nobody could close.

        ``recheck(earlier_rows)``, when given, re-decides the request **inside the write transaction that records it**,
        against the current standing policy and the task's amendments as stored at that moment (``earlier_rows``), so a
        policy tightened or switched off between the caller's decision and this commit cannot let an auto-approval
        land. It returns the decision to record (``outcome``, ``decided_by``, ``rule``, ``decision_reason``,
        ``path_decisions``), which replaces the caller's."""

        if outcome not in {"approved", "denied", "pending"} or source not in {"explicit", "implicit"}:
            raise ValidationError("invalid scope amendment")
        if not paths:
            raise ValidationError("a scope amendment needs at least one path")

        def operation(conn: sqlite3.Connection) -> tuple[dict[str, Any] | None, bool]:
            task = self._task_row(conn, task_id)
            existing = conn.execute(
                "SELECT * FROM scope_amendments WHERE task_id = ? AND execution_id = ?", (task_id, execution_id)
            ).fetchone()
            if existing is not None:
                return self._amendment(existing), False
            if self._parse_state(task["state"]) is not TaskState.SELF_TEST:
                # The task left the gate while it was deciding (stop_all, an operator): open nothing, announce nothing.
                return None, False
            nonlocal outcome, decided_by, rule, decision_reason, path_decisions
            if recheck is not None:
                earlier = [self._amendment(item) for item in conn.execute(
                    "SELECT * FROM scope_amendments WHERE task_id = ? ORDER BY id", (task_id,))]
                current = recheck(earlier)
                if current["outcome"] not in {"approved", "denied", "pending"}:
                    raise ValidationError("invalid scope amendment")
                outcome, decided_by, rule = current["outcome"], current["decided_by"], current["rule"]
                decision_reason, path_decisions = current["decision_reason"], current["path_decisions"]
            now = _utc_now()
            decided = outcome != "pending"
            cursor = conn.execute(
                "INSERT INTO scope_amendments(task_id, execution_id, candidate_sha, source, paths_json, unmatched_json,"
                " reason, requested_at, status, decided_by, decision_rule, decision_reason, path_decisions_json,"
                " decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (task_id, execution_id, candidate_sha, source, _json(list(paths)), _json(list(unmatched)), reason, now,
                 outcome, decided_by if decided else None, rule if decided else None,
                 decision_reason[:2000] if decided else None, _json(dict(path_decisions)), now if decided else None),
            )
            amendment_id = cursor.lastrowid
            state = self._parse_state(task["state"])
            common = {"amendment_id": amendment_id, "paths": list(paths), "source": source}
            if reason:
                common["reason"] = reason
            self._append_event(
                conn, task_id=task_id, event_type="scope_amendment_requested", from_state=state, to_state=state,
                actor="worker" if source == "explicit" else "supervisor", evidence=self._task_evidence(task),
                details=common,
            )
            if decided:
                self._append_event(
                    conn, task_id=task_id,
                    event_type="scope_amendment_approved" if outcome == "approved" else "scope_amendment_denied",
                    from_state=state, to_state=state, actor="supervisor", evidence=self._task_evidence(task),
                    details={**common, "decided_by": decided_by, "rule": rule, "decision_reason": decision_reason[:2000]},
                )
            else:
                summary = (
                    f"Worker asks to add {len(paths)} path(s) to owned_files: {', '.join(paths)}"
                    if source == "explicit" else
                    f"The candidate edits {len(paths)} path(s) outside owned_files: {', '.join(paths)}"
                )
                if reason:
                    summary += f" (reason: {reason})"
                self._append_event(
                    conn, task_id=task_id, event_type="approval_required", from_state=state, to_state=state,
                    actor="supervisor", evidence=self._task_evidence(task),
                    details={"gate": f"scope_amendment:{amendment_id}", "summary": summary[:2000],
                             "decisions": ["approve", "reject"], "reason_code": "scope_amendment_required",
                             "amendment_id": amendment_id},
                )
            row = conn.execute("SELECT * FROM scope_amendments WHERE id = ?", (amendment_id,)).fetchone()
            return self._amendment(row), True

        return self._write(operation)

    def get_scope_amendment(self, task_id: str, execution_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            return self._amendment(conn.execute(
                "SELECT * FROM scope_amendments WHERE task_id = ? AND execution_id = ?", (task_id, execution_id)
            ).fetchone())
        finally:
            conn.close()

    def list_scope_amendments(self, task_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            self._task_row(conn, task_id)
            return [
                self._amendment(row) for row in conn.execute(
                    "SELECT * FROM scope_amendments WHERE task_id = ? ORDER BY id", (task_id,))
            ]
        finally:
            conn.close()

    def approved_amendment_paths(self, task_id: str) -> list[str]:
        """The concrete paths approved for the task so far, in approval order (its effective ``owned_files`` widening)."""

        paths: list[str] = []
        conn = self._connect()
        try:
            for row in conn.execute(
                "SELECT paths_json FROM scope_amendments WHERE task_id = ? AND status = 'approved' ORDER BY id", (task_id,)
            ):
                paths.extend(p for p in _json_from_db(row["paths_json"]) if p not in paths)
        finally:
            conn.close()
        return paths

    def awaiting_owner_amendment(self, task_id: str) -> bool:
        """True while an amendment waits for the owner and no answer has been queued: nothing to drive."""

        conn = self._connect()
        try:
            return conn.execute(
                "SELECT 1 FROM scope_amendments WHERE task_id = ? AND status = 'pending' AND owner_decision IS NULL",
                (task_id,),
            ).fetchone() is not None
        finally:
            conn.close()

    def _amendment_receipt(self, task_state: str, row: Mapping[str, Any], event_sequence: int) -> dict[str, Any]:
        """The receipt of the owner's queued answer. ``applied`` only when the owner's answer itself decided the amendment
        (``decided_by: operator``): an approval the supervisor could not honour (the task was cancelled or left
        SELF_TEST, the feature was switched off, or the current policy now denies the path) is ``refused``, never
        ``applied``: it widened nothing. A rejection overtaken by the supervisor closing the gate first (a void, a policy
        rule, recovery) is ``refused`` too, with the rule that closed it: the amendment is denied, but not by the
        owner."""

        if row["status"] == "pending":
            return {"accepted": True, "status": "pending", "state": task_state,
                    "reason": "decision queued; the supervisor will apply it", "event_sequence": event_sequence}
        wanted = "approved" if row["owner_decision"] == "approve" else "denied"
        if row["status"] == wanted and row["decided_by"] == "operator":
            return {"accepted": True, "status": "applied", "state": task_state,
                    "reason": f"scope amendment {row['id']} {wanted} by the owner", "event_sequence": event_sequence}
        why = str(row["decision_rule"] or row["decision_reason"] or "no longer applicable")
        if wanted == "denied":
            # The gate was closed by the supervisor (policy, a void or recovery) before the owner's rejection was
            # applied: the amendment is denied, but not by the owner, and the receipt says so.
            reason = (f"scope amendment {row['id']} was {row['status']} by the supervisor ({why}) before the owner's"
                      " rejection was applied")
        else:
            reason = f"scope amendment {row['id']} was not approved: the owner's approval was not applied ({why})"
        return {"accepted": False, "status": "refused", "state": task_state, "reason": reason[:2000],
                "event_sequence": event_sequence}

    def request_scope_amendment_decision(
        self, task_id: str, *, gate: str, decision: str, idempotency_key: str, request_sha256: str,
        reason: str | None = None, actor: str = "operator",
    ) -> dict[str, Any]:
        """Owner intake for the ``approve`` action on a ``scope_amendment:<id>`` gate. Never changes the amendment's
        status or the task state; the supervisor applies it (``reconcile_scope_amendments``).

        Same key and body replays the stored receipt (no second event); the same key with another body is an
        ``IdempotencyConflictError``. Refused, and not recorded: a gate that is not this task's, one already decided or
        already answered, or a task that is no longer in SELF_TEST."""

        self._require_non_empty("idempotency_key", idempotency_key)
        if decision not in {"approve", "reject"} or not gate.startswith(self.SCOPE_GATE_PREFIX):
            raise ValidationError("invalid scope amendment decision")

        def operation(conn: sqlite3.Connection) -> dict[str, Any]:
            task = self._task_row(conn, task_id)
            state = self._parse_state(task["state"])
            replay = self._ledger_replay(conn, task_id, idempotency_key, request_sha256)
            suffix = gate[len(self.SCOPE_GATE_PREFIX):]
            row = conn.execute(  # ASCII digits only: ``str.isdigit`` accepts ``²``, which ``int`` then rejects
                "SELECT * FROM scope_amendments WHERE task_id = ? AND id = ?",
                (task_id, int(suffix) if re.fullmatch(r"[0-9]{1,15}", suffix) else -1),
            ).fetchone()
            if replay is not None:
                current = self._amendment_receipt(task["state"], dict(row), replay["event_sequence"]) if row else replay
                return {**current, "state": task["state"], "replayed": True}

            def refused(why: str) -> dict[str, Any]:
                return {"accepted": False, "status": "refused", "state": state.value, "reason": why,
                        "event_sequence": self._last_sequence(conn, task_id), "replayed": False}

            if row is None:
                return refused(f"task {task_id} has no pending approval {gate!r}")
            if row["status"] != "pending":
                return refused(f"{gate} is already {row['status']}")
            if row["owner_decision"] is not None:
                return refused(f"a decision for {gate} is already queued ({row['owner_decision']})")
            if state is not TaskState.SELF_TEST:
                return refused(f"cannot decide {gate} while the task is {state.value}; it needs SELF_TEST")
            now = _utc_now()
            conn.execute(
                "UPDATE scope_amendments SET owner_decision = ?, owner_key = ?, owner_reason = ?, owner_decided_at = ?"
                " WHERE id = ?", (decision, idempotency_key, reason, now, row["id"]),
            )
            self._append_event(
                conn, task_id=task_id, event_type="scope_amendment_decision_queued", from_state=state, to_state=state,
                actor=actor, evidence=self._task_evidence(task),
                details={"amendment_id": row["id"], "gate": gate, "decision": decision, "reason": reason},
            )
            result = {"accepted": True, "status": "pending", "state": state.value,
                      "reason": "decision queued; the supervisor will apply it",
                      "event_sequence": self._last_sequence(conn, task_id)}
            self._ledger_put(conn, task_id, idempotency_key, "approve", request_sha256, result)
            return {**result, "replayed": False}

        return self._write(operation)

    def _void_open_scope_amendments(
        self, conn: sqlite3.Connection, task: sqlite3.Row, state: TaskState, rule: str, now: str
    ) -> None:
        """Deny (``decided_by: policy``, ``rule``) every still-pending amendment of ``task``, with its event, inside the
        caller's transaction. A queued owner answer is not applied: its receipt then reads ``refused``."""

        for row in conn.execute(
            "SELECT * FROM scope_amendments WHERE task_id = ? AND status = 'pending' ORDER BY id", (task["id"],)
        ).fetchall():
            queued = row["owner_decision"] is not None
            note = f"the owner's approval was not applied: {rule}" if row["owner_decision"] == "approve" else (
                f"not decided: {rule}" if not queued else f"closed: {rule}")
            conn.execute(
                "UPDATE scope_amendments SET status = 'denied', decided_by = 'policy', decision_rule = ?,"
                " decision_reason = ?, decided_at = ? WHERE id = ? AND status = 'pending'",
                (rule, note, now, row["id"]),
            )
            details = {"amendment_id": row["id"], "paths": _json_from_db(row["paths_json"]), "source": row["source"],
                       "decided_by": "policy", "rule": rule, "decision_reason": note}
            if row["reason"]:
                details["reason"] = row["reason"]
            self._append_event(
                conn, task_id=task["id"], event_type="scope_amendment_denied", from_state=state, to_state=state,
                actor="supervisor", evidence=self._task_evidence(task), details=details,
            )

    def reconcile_scope_amendments(
        self, task_id: str, *,
        veto: Callable[[Mapping[str, Any], Sequence[Mapping[str, Any]]], str | None] | None = None,
        stale: Callable[[Mapping[str, Any]], str | None] | None = None,
        actor: str = "supervisor",
        apply_answers: bool = True,
    ) -> list[dict[str, Any]]:
        """Apply every queued owner decision of ``task_id`` (``pending`` -> ``approved``/``denied``), oldest first, with
        the ``scope_amendment_approved``/``scope_amendment_denied`` event in the same transaction. Idempotent: a row
        that is no longer pending is skipped, so a restart or a second pass changes nothing.

        An approval is a *request to widen scope*, so it is re-checked **inside the write transaction that commits
        it**, against the very row being approved and the state of that moment, never against an earlier read (an answer
        queued between a read and the transaction, or a policy tightened meanwhile, must not slip through): it only
        widens when the task is still in ``SELF_TEST`` (a cancelled, stopped or otherwise moved-on task is never widened),
        ``veto(row, earlier_rows)`` returns ``None`` and ``stale(row)`` returns ``None``. Both are the supervisor's and
        run under the write lock (nothing else can write meanwhile): ``veto`` re-evaluates the *current* standing policy
        (feature still on, ``never`` list, floor, prohibited and frozen paths, caps) for this row and the earlier
        rows as stored in this transaction; ``stale`` says whether the candidate the row was bound to is still the
        worktree's commit. Otherwise the row is **denied** by the supervisor (``decided_by: policy``, rule ``void:...`` or
        the vetoing rule) and nothing widens. A pending row nobody has answered yet is also denied when ``stale`` says its
        candidate moved (the gate is invalidated, the task blocks instead of waiting on an owner for a commit that no
        longer exists). A rejection is always applied. The update is a compare-and-set on the row it read (status, owner
        answer, paths and candidate).

        ``apply_answers=False`` (start-up recovery) only closes rows whose candidate ``stale`` says is gone, answered or
        not, and never applies an owner's answer: that stays queued for the supervisor and its checks."""

        conn = self._connect()
        try:  # a cheap read: nothing pending means no write lock is taken (the transaction below re-reads everything)
            if conn.execute(
                "SELECT 1 FROM scope_amendments WHERE task_id = ? AND status = 'pending'", (task_id,)
            ).fetchone() is None:
                return []
        finally:
            conn.close()

        def operation(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT * FROM scope_amendments WHERE task_id = ? AND status = 'pending' ORDER BY id", (task_id,),
            ).fetchall()
            resolved: list[dict[str, Any]] = []
            for row in rows:
                task = self._task_row(conn, task_id)
                state = self._parse_state(task["state"])
                queued = row["owner_decision"] is not None
                asked_approve = row["owner_decision"] == "approve"
                refusal = None
                if not apply_answers:
                    if stale is None or state is not TaskState.SELF_TEST:
                        continue
                    refusal = stale(self._amendment(row))
                    if refusal is None:
                        continue
                elif asked_approve:
                    if state is not TaskState.SELF_TEST:
                        refusal = f"void:task_{state.value.lower()}"
                    else:
                        if veto is not None:
                            earlier = [
                                self._amendment(item) for item in conn.execute(
                                    "SELECT * FROM scope_amendments WHERE task_id = ? AND id < ? ORDER BY id",
                                    (task_id, row["id"]))
                            ]
                            refusal = veto(self._amendment(row), earlier)
                        if refusal is None and stale is not None:
                            refusal = stale(self._amendment(row))
                elif not queued:
                    if stale is None or state is not TaskState.SELF_TEST:
                        continue
                    refusal = stale(self._amendment(row))
                    if refusal is None:
                        continue
                approved = asked_approve and refusal is None
                now = _utc_now()
                if refusal is not None:
                    note = (f"the owner's approval was not applied: {refusal}" if asked_approve
                            else f"closed: {refusal}" if queued else f"not decided: {refusal}")
                    by, rule = "policy", refusal
                else:
                    note = row["owner_reason"] or ("approved by the owner" if approved else "rejected by the owner")
                    by, rule = "operator", "owner"
                changed = conn.execute(
                    "UPDATE scope_amendments SET status = ?, decided_by = ?, decision_rule = ?,"
                    " decision_reason = ?, decided_at = ? WHERE id = ? AND status = 'pending'"
                    " AND owner_decision IS ? AND paths_json = ? AND candidate_sha IS ?",
                    ("approved" if approved else "denied", by, rule, note[:2000], now, row["id"],
                     row["owner_decision"], row["paths_json"], row["candidate_sha"]),
                ).rowcount
                if changed != 1:  # the row is no longer what was judged: decide nothing, the next pass starts over
                    continue
                details = {"amendment_id": row["id"], "paths": _json_from_db(row["paths_json"]), "source": row["source"],
                           "decided_by": "owner" if by == "operator" else "policy", "rule": rule,
                           "decision_reason": note[:2000]}
                if row["reason"]:
                    details["reason"] = row["reason"]
                self._append_event(
                    conn, task_id=task_id,
                    event_type="scope_amendment_approved" if approved else "scope_amendment_denied",
                    from_state=state, to_state=state, actor="operator" if by == "operator" else "supervisor",
                    evidence=self._task_evidence(task), details=details,
                )
                resolved.append({"id": row["id"], "status": "approved" if approved else "denied"})
            return resolved

        return self._write(operation)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.database_path,
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    def _write(self, operation: Callable[[sqlite3.Connection], T]) -> T:
        active = getattr(self._txn, "conn", None)
        if active is not None:  # composed inside a larger store transaction: a SAVEPOINT, so a caught failure undoes its own writes
            self._savepoints = getattr(self, "_savepoints", 0) + 1
            name = f"orchid_sp_{self._savepoints}"
            active.execute(f"SAVEPOINT {name}")
            try:
                result = operation(active)
            except BaseException:
                active.execute(f"ROLLBACK TO {name}")
                active.execute(f"RELEASE {name}")
                raise
            active.execute(f"RELEASE {name}")
            return result
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._txn.conn = conn
            try:
                result = operation(conn)
            finally:
                self._txn.conn = None
            conn.commit()
            return result
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _require_non_empty(name: str, value: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"{name} must be a non-empty string")

    @staticmethod
    def _mapping_or_empty(value: Mapping[str, Any] | None, name: str) -> Mapping[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise ValidationError(f"{name} must be a JSON object")
        return value

    @staticmethod
    def _parse_state(value: TaskState | str) -> TaskState:
        try:
            return parse_task_state(value)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def _project_row(self, conn: sqlite3.Connection, project_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"project {project_id} does not exist")
        return row

    def _task_row(self, conn: sqlite3.Connection, task_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"task {task_id} does not exist")
        return row

    def _would_create_cycle(
        self, conn: sqlite3.Connection, task_id: str, depends_on_task_id: str
    ) -> bool:
        row = conn.execute(
            """
            WITH RECURSIVE prerequisites(id) AS (
                SELECT depends_on_task_id
                  FROM task_dependencies
                 WHERE task_id = ?
                UNION
                SELECT dependency.depends_on_task_id
                  FROM task_dependencies AS dependency
                  JOIN prerequisites ON dependency.task_id = prerequisites.id
            )
            SELECT 1 FROM prerequisites WHERE id = ? LIMIT 1
            """,
            (depends_on_task_id, task_id),
        ).fetchone()
        return row is not None

    def _assert_dependencies_satisfied(self, conn: sqlite3.Connection, task_id: str) -> None:
        rows = conn.execute(
            """
            SELECT dependency.depends_on_task_id, prerequisite.state
              FROM task_dependencies AS dependency
              JOIN tasks AS prerequisite ON prerequisite.id = dependency.depends_on_task_id
             WHERE dependency.task_id = ? AND prerequisite.state <> ?
             ORDER BY dependency.depends_on_task_id
            """,
            (task_id, TaskState.DONE.value),
        ).fetchall()
        if rows:
            details = ", ".join(f"{row['depends_on_task_id']}={row['state']}" for row in rows)
            raise DependencyBlockedError(f"task {task_id} has unfinished dependencies: {details}")

    def _assert_integration_review(self, conn: sqlite3.Connection, task_id: str) -> None:
        review = conn.execute(
            """
            SELECT verdict, blocking_count, reviewer_org, execution_id FROM reviews
             WHERE task_id = ?
             ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        if review is None:
            raise ValidationError("REVIEW -> INTEGRATION requires a persisted review")
        if review["verdict"] != "APPROVED" or review["blocking_count"] != 0:
            raise ValidationError("REVIEW -> INTEGRATION requires an approved non-blocking review")
        continuations = self._continuations(conn, task_id)
        if continuations:
            action = continuations[-1]
            details = _json_from_db(action['details_json'])
            execution = conn.execute('SELECT external_id, status FROM executions WHERE id = ?',
                                     (review['execution_id'],)).fetchone()
            if (action['status'] != 'applied' or execution is None or execution['status'] != 'succeeded'
                    or execution['external_id'] != details['review_execution_id']
                    or review['reviewer_org'] != 'deepseek_primary_organization'):
                raise ValidationError('integration requires the current authorized continuation review')
        candidate = conn.execute(
            """
            SELECT output_sha FROM executions
             WHERE task_id = ?
               AND lower(role) IN ('implement', 'implementation', 'revise')
               AND lower(status) = 'succeeded'
             ORDER BY started_at DESC, id DESC LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        if candidate is None or not candidate["output_sha"]:
            raise ValidationError("REVIEW -> INTEGRATION requires a successful candidate execution")
        reviewed_candidate = conn.execute(
            """
            SELECT candidate_sha FROM reviews
             WHERE task_id = ? ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        if reviewed_candidate["candidate_sha"] != candidate["output_sha"]:
            raise ValidationError("review does not match the current implementation candidate")
        implementation_orgs = {
            row["provider_org"]
            for row in conn.execute(
                """
                SELECT DISTINCT provider_org FROM executions
                 WHERE task_id = ?
                   AND lower(role) IN ('implement', 'implementation', 'revise')
                   AND provider_org IS NOT NULL
                """,
                (task_id,),
            )
        }
        if review["reviewer_org"] in implementation_orgs and not self._owner_allowed_last_resort(
            conn, task_id, review["execution_id"]
        ):
            raise ValidationError(
                "REVIEW -> INTEGRATION requires an organization independent of implementation"
            )

    @staticmethod
    def _owner_allowed_last_resort(conn: sqlite3.Connection, task_id: str, review_execution_row: str) -> bool:
        """The one exception to the independence rule: the review ran on the owner's ``same_model_last_resort``
        (supervisor.review_fallback), as recorded in a ``review_selection`` artifact written before that review was
        dispatched, naming exactly this execution and provider."""

        execution = conn.execute(
            "SELECT external_id, provider, status FROM executions WHERE id = ? AND task_id = ?",
            (review_execution_row, task_id),
        ).fetchone()
        if execution is None or execution["status"] != "succeeded":
            return False
        external_id = str(execution["external_id"] or "")
        if not external_id.startswith("invoke-"):
            return False
        slot_id = external_id[len("invoke-"):]
        row = conn.execute(
            "SELECT kind, payload_json FROM supervisor_artifacts WHERE id = ? AND task_id = ?",
            (f"review-selection-{slot_id}", task_id),
        ).fetchone()
        if row is None or row["kind"] != "review_selection":
            return False
        payload = _json_from_db(row["payload_json"])
        return (
            isinstance(payload, dict)
            and payload.get("independence") == "same_family_last_resort"
            and payload.get("execution_id") == slot_id
            and payload.get("provider") == execution["provider"]
        )

    @staticmethod
    def _assert_approval_action(conn: sqlite3.Connection, task_id: str) -> None:
        review = conn.execute(
            "SELECT candidate_sha FROM reviews WHERE task_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        approval = conn.execute(
            """
            SELECT candidate_sha FROM supervisor_actions
             WHERE task_id = ? AND kind = 'APPROVE_INTEGRATION'
               AND status IN ('planned', 'applied')
             ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        if approval is None or review is None or approval["candidate_sha"] != review["candidate_sha"]:
            raise ValidationError(
                "REVIEW -> INTEGRATION requires a persisted supervisor approval for the reviewed SHA"
            )

    def _assert_pull_request_preconditions(
        self, conn: sqlite3.Connection, task: sqlite3.Row, pr: Mapping[str, Any]
    ) -> None:
        task_id = task["id"]
        self._assert_integration_review(conn, task_id)
        self._assert_approval_action(conn, task_id)
        reviewed = conn.execute(
            "SELECT candidate_sha FROM reviews WHERE task_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            (task_id,),
        ).fetchone()["candidate_sha"]
        number = pr.get("number")
        if (set(pr) != {"url", "number", "branch", "head_sha", "draft"}
                or pr["head_sha"] != reviewed or type(number) is not int or number < 1
                or type(pr["draft"]) is not bool or pr["branch"] != f"orchid/{task_id}"
                or not re.fullmatch(rf"https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/pull/{number}",
                                    str(pr["url"]))):
            raise ValidationError("pull request evidence does not match the approved candidate")
        previous = self._latest_pull_request(conn, task_id)
        if previous is not None and previous["url"].lower() != pr["url"].lower():
            raise ValidationError("pull request identity changed during revision")
        contract = _json_from_db(task["contract_json"])
        if "execution_api" in contract:
            contract = contract["execution_api"]["task"]
        required = {test["test_id"]: test["command"] for test in contract["required_tests"] if test["required"]}
        passed = {
            test["test_id"]: _json_from_db(test["command_json"])
            for test in conn.execute(
                """SELECT test_id, command_json FROM supervisor_test_results
                   WHERE task_id = ? AND stage = 'integration' AND candidate_sha = ? AND status = 'succeeded'""",
                (task_id, reviewed),
            )
        }
        if not required or required != passed:
            raise ValidationError("pull request completion requires green integration tests on its head SHA")

    @staticmethod
    def _assert_done_preconditions(conn: sqlite3.Connection, task_id: str) -> None:
        integration = conn.execute(
            """
            SELECT * FROM integration_results
             WHERE task_id = ?
             ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        if integration is None:
            raise ValidationError("INTEGRATION -> DONE requires a persisted integration result")
        if not (
            integration["integrated_sha"]
            and integration["tests_passed"] == 1
            and integration["fast_forwarded"] == 1
            and integration["default_head_verified"] == 1
        ):
            raise ValidationError(
                "INTEGRATION -> DONE requires green tests, fast-forward, and verified default head"
            )
        mark_done = conn.execute(
            """
            SELECT candidate_sha FROM supervisor_actions
             WHERE task_id = ? AND kind = 'MARK_DONE'
               AND status IN ('planned', 'applied')
             ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        if mark_done is None or mark_done["candidate_sha"] != integration["integrated_sha"]:
            raise ValidationError(
                "INTEGRATION -> DONE requires a persisted MARK_DONE action for the integrated SHA"
            )

    def _close_active_claim_if_needed(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        source: TaskState,
        target: TaskState,
        now: str,
    ) -> None:
        if source is not TaskState.RUNNING:
            return
        status_for_target = {
            TaskState.SELF_TEST: "COMPLETED",
            TaskState.PROVIDER_WAIT: "PROVIDER_WAIT",
            TaskState.RETRYABLE: "RETRYABLE",
            TaskState.BLOCKED: "BLOCKED",
            TaskState.ESCALATED: "ESCALATED",
            TaskState.CANCELLED: "CANCELLED",
        }.get(target)
        if status_for_target is None:
            return
        conn.execute(
            """
            UPDATE task_attempts
               SET status = ?, finished_at = ?
             WHERE task_id = ? AND status = 'RUNNING'
            """,
            (status_for_target, now, task_id),
        )
        conn.execute(
            """
            UPDATE locks
               SET released_at = ?, release_reason = ?
             WHERE task_id = ? AND released_at IS NULL
            """,
            (now, f"task_transition:{target.value}", task_id),
        )

    def _append_event(
        self,
        conn: sqlite3.Connection,
        *,
        task_id: str | None,
        event_type: str,
        from_state: TaskState | None,
        to_state: TaskState | None,
        actor: str,
        evidence: Iterable[Mapping[str, Any]],
        details: Mapping[str, Any],
    ) -> None:
        self._require_non_empty("event_type", event_type)
        self._require_non_empty("actor", actor)
        validated_evidence = self._validate_evidence(evidence)
        if not isinstance(details, Mapping):
            raise ValidationError("event details must be a JSON object")
        conn.execute(
            """
            INSERT INTO events(
                id, task_id, event_type, from_state, to_state, actor, evidence_json,
                details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _new_id("event"),
                task_id,
                event_type,
                from_state.value if from_state else None,
                to_state.value if to_state else None,
                actor,
                _json(validated_evidence),
                _json(details),
                _utc_now(),
            ),
        )

    @staticmethod
    def _task_evidence(task: sqlite3.Row) -> list[dict[str, Any]]:
        return [
            {
                "kind": "commit",
                "id": "base_sha",
                "sha256": None,
                "git_sha": task["base_sha"],
                "path": None,
            }
        ]

    @staticmethod
    def _validate_evidence(evidence: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
        if isinstance(evidence, (str, bytes)):
            raise ValidationError("evidence must be a non-empty list of evidence references")
        try:
            references = list(evidence)
        except TypeError as exc:
            raise ValidationError("evidence must be a non-empty list of evidence references") from exc
        if not references:
            raise ValidationError("a material state action requires at least one evidence reference")
        normalized: list[dict[str, Any]] = []
        for reference in references:
            if not isinstance(reference, Mapping):
                raise ValidationError("each evidence reference must be a JSON object")
            kind = reference.get("kind")
            identifier = reference.get("id")
            sha256 = reference.get("sha256")
            git_sha = reference.get("git_sha")
            path = reference.get("path")
            if kind not in _EVIDENCE_KINDS:
                raise ValidationError(f"unknown evidence kind {kind!r}")
            if not isinstance(identifier, str) or not identifier.strip():
                raise ValidationError("evidence id must be a non-empty string")
            if sha256 is not None and (not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256)):
                raise ValidationError("evidence sha256 must be lowercase 64-character hexadecimal or null")
            if git_sha is not None and (
                not isinstance(git_sha, str) or not _GIT_SHA_RE.fullmatch(git_sha)
            ):
                raise ValidationError("evidence git_sha must be a full hexadecimal git object id or null")
            if sha256 is None and git_sha is None:
                raise ValidationError("evidence requires at least one of sha256 or git_sha")
            if path is not None and not isinstance(path, str):
                raise ValidationError("evidence path must be a string or null")
            normalized.append(
                {
                    "kind": kind,
                    "id": identifier,
                    "sha256": sha256,
                    "git_sha": git_sha,
                    "path": path,
                }
            )
        return normalized

    @staticmethod
    def _project_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "repo_path": row["repo_path"],
            "default_branch": row["default_branch"],
            "metadata": _json_from_db(row["metadata_json"]),
            "created_at": row["created_at"],
        }

    @staticmethod
    def _task_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "title": row["title"],
            "contract": _json_from_db(row["contract_json"]),
            "base_sha": row["base_sha"],
            "state": row["state"],
            "state_reason": row["state_reason"],
            "retry_count": row["retry_count"],
            "max_retries": row["max_retries"],
            "claimed_by": row["claimed_by"],
            "claimed_at": row["claimed_at"],
            "version": row["version"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _attempt_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "attempt_number": row["attempt_number"],
            "worker_id": row["worker_id"],
            "status": row["status"],
            "retry_number": row["retry_number"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    @staticmethod
    def _execution_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "task_attempt_id": row["task_attempt_id"],
            "execution_number": row["execution_number"],
            "role": row["role"],
            "status": row["status"],
            "provider": row["provider"],
            "provider_org": row["provider_org"],
            "model": row["model"],
            "external_id": row["external_id"],
            "input_sha": row["input_sha"],
            "output_sha": row["output_sha"],
            "metadata": _json_from_db(row["metadata_json"]),
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    @staticmethod
    def _review_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "execution_id": row["execution_id"],
            "candidate_sha": row["candidate_sha"],
            "verdict": row["verdict"],
            "blocking_count": row["blocking_count"],
            "findings": _json_from_db(row["findings_json"]),
            "reviewer_org": row["reviewer_org"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _event_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "sequence": row["sequence"],
            "id": row["id"],
            "task_id": row["task_id"],
            "event_type": row["event_type"],
            "from_state": row["from_state"],
            "to_state": row["to_state"],
            "actor": row["actor"],
            "evidence": _json_from_db(row["evidence_json"]),
            "details": _json_from_db(row["details_json"]),
            "created_at": row["created_at"],
        }

    @staticmethod
    def _action_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "idempotency_key": row["idempotency_key"],
            "task_id": row["task_id"],
            "kind": row["kind"],
            "from_state": row["from_state"],
            "to_state": row["to_state"],
            "candidate_sha": row["candidate_sha"],
            "reason_code": row["reason_code"],
            "evidence": _json_from_db(row["evidence_json"]),
            "details": _json_from_db(row["details_json"]),
            "status": row["status"],
            "created_at": row["created_at"],
            "applied_at": row["applied_at"],
        }

    @staticmethod
    def _artifact_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "kind": row["kind"],
            "stage": row["stage"],
            "git_sha": row["git_sha"],
            "sha256": row["sha256"],
            "path": row["path"],
            "payload": _json_from_db(row["payload_json"]),
            "created_at": row["created_at"],
        }

    @staticmethod
    def _worktree_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "execution_id": row["execution_id"],
            "task_id": row["task_id"],
            "role": row["role"],
            "branch": row["branch"],
            "path": row["path"],
            "base_sha": row["base_sha"],
            "status": row["status"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _test_result_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "stage": row["stage"],
            "candidate_sha": row["candidate_sha"],
            "test_id": row["test_id"],
            "command": _json_from_db(row["command_json"]),
            "status": row["status"],
            "exit_code": row["exit_code"],
            "duration_seconds": row["duration_seconds"],
            "stdout_path": row["stdout_path"],
            "stdout_sha256": row["stdout_sha256"],
            "stderr_path": row["stderr_path"],
            "stderr_sha256": row["stderr_sha256"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _integration_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "candidate_sha": row["candidate_sha"],
            "previous_default_sha": row["previous_default_sha"],
            "integrated_sha": row["integrated_sha"],
            "rebase_status": row["rebase_status"],
            "tests_passed": bool(row["tests_passed"]),
            "fast_forwarded": bool(row["fast_forwarded"]),
            "default_head_verified": bool(row["default_head_verified"]),
            "details": _json_from_db(row["details_json"]),
            "created_at": row["created_at"],
        }
