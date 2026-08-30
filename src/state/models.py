"""State values and pure transition rules for the persistent state layer."""

from __future__ import annotations

from enum import StrEnum


class TaskState(StrEnum):
    DRAFT = "DRAFT"
    READY = "READY"
    RUNNING = "RUNNING"
    SELF_TEST = "SELF_TEST"
    REVIEW = "REVIEW"
    INTEGRATION = "INTEGRATION"
    DONE = "DONE"
    PROVIDER_WAIT = "PROVIDER_WAIT"
    RETRYABLE = "RETRYABLE"
    BLOCKED = "BLOCKED"
    ESCALATED = "ESCALATED"
    CANCELLED = "CANCELLED"


TERMINAL_STATES = frozenset({TaskState.DONE, TaskState.CANCELLED})

# RUNNING is deliberately only reachable through StateStore.claim_task(), which makes
# the READY check, dependency check, lock insertion, attempt creation, and event one
# SQLite transaction.
ALLOWED_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.DRAFT: frozenset(
        {TaskState.READY, TaskState.BLOCKED, TaskState.ESCALATED, TaskState.CANCELLED}
    ),
    TaskState.READY: frozenset(
        {TaskState.RUNNING, TaskState.BLOCKED, TaskState.ESCALATED, TaskState.CANCELLED}
    ),
    TaskState.RUNNING: frozenset(
        {
            TaskState.SELF_TEST,
            TaskState.PROVIDER_WAIT,
            TaskState.RETRYABLE,
            TaskState.BLOCKED,
            TaskState.ESCALATED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.SELF_TEST: frozenset(
        {
            TaskState.REVIEW,
            TaskState.RETRYABLE,
            TaskState.BLOCKED,
            TaskState.ESCALATED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.REVIEW: frozenset(
        {
            TaskState.INTEGRATION,
            TaskState.RETRYABLE,
            TaskState.BLOCKED,
            TaskState.ESCALATED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.INTEGRATION: frozenset(
        {
            TaskState.DONE,
            TaskState.RETRYABLE,
            TaskState.BLOCKED,
            TaskState.ESCALATED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.PROVIDER_WAIT: frozenset(
        {
            TaskState.READY,
            TaskState.RETRYABLE,
            TaskState.BLOCKED,
            TaskState.ESCALATED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.RETRYABLE: frozenset(
        {TaskState.READY, TaskState.BLOCKED, TaskState.ESCALATED, TaskState.CANCELLED}
    ),
    TaskState.BLOCKED: frozenset(
        {TaskState.READY, TaskState.ESCALATED, TaskState.CANCELLED}
    ),
    TaskState.ESCALATED: frozenset(
        {TaskState.READY, TaskState.BLOCKED, TaskState.CANCELLED}
    ),
    TaskState.DONE: frozenset(),
    TaskState.CANCELLED: frozenset(),
}


def parse_task_state(value: TaskState | str) -> TaskState:
    """Parse a public state value without accepting an unknown enum member."""

    if isinstance(value, TaskState):
        return value
    try:
        return TaskState(value)
    except ValueError as exc:
        allowed = ", ".join(state.value for state in TaskState)
        raise ValueError(f"unknown task state {value!r}; expected one of: {allowed}") from exc


def is_legal_transition(source: TaskState | str, target: TaskState | str) -> bool:
    """Return whether the state graph permits the requested edge."""

    return parse_task_state(target) in ALLOWED_TRANSITIONS[parse_task_state(source)]
