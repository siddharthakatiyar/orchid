"""Worker runs that live outside this host (a T3 Code thread), as durable facts recovery and retry can check.

A process adapter leaves a process journal, so restart recovery can tell whether its worker is still alive. A remote
engine has no local process: its worker keeps running on the remote server when Orchid stops. So the engine records
every remote run it starts (``remote_run`` artifact, before the worker gets its prompt), and nothing may clean up
that attempt's checkout or start another worker for the task until the run is *confirmed* stopped
(``remote_run_stopped`` artifact). Confirming needs the engine (``RemoteRunProber``); without one, or when the
engine cannot confirm, the answer is "not stopped" and the task stays blocked for a human.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from typing import Any

REMOTE_RUN_KIND = "remote_run"
REMOTE_RUN_STOPPED_KIND = "remote_run_stopped"

# ``prober(remote_run_payload) -> True`` only when the remote run is confirmed finished or stopped (interrupting it if
# it was still going). Any exception, ``False`` or a missing prober means: not confirmed.
RemoteRunProber = Callable[[Mapping[str, Any]], bool]


def _digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(dict(payload), sort_keys=True).encode()).hexdigest()


def record_remote_run(store: Any, *, task_id: str, stage: str, payload: Mapping[str, Any]) -> None:
    """Idempotent per execution id (the same thread is recorded once, whatever restarts happen)."""

    execution_id = str(payload["execution_id"])
    if store.get_artifact(f"remote-run-{execution_id}") is not None:
        return  # the first record of this execution's thread stands
    store.record_artifact(
        artifact_id=f"remote-run-{execution_id}", task_id=task_id, kind=REMOTE_RUN_KIND, stage=stage,
        sha256=_digest(payload), payload=dict(payload),
    )


def unresolved_remote_runs(
    store: Any, task_id: str, execution_ids: Iterable[str] | None = None
) -> list[dict[str, Any]]:
    """Remote runs of ``task_id`` (optionally only these executions) not yet confirmed stopped."""

    wanted = set(execution_ids) if execution_ids is not None else None
    artifacts = store.list_artifacts(task_id)
    stopped = {
        str(item["payload"].get("execution_id"))
        for item in artifacts
        if item["kind"] == REMOTE_RUN_STOPPED_KIND
    }
    return [
        dict(item["payload"])
        for item in artifacts
        if item["kind"] == REMOTE_RUN_KIND
        and str(item["payload"].get("execution_id")) not in stopped
        and (wanted is None or str(item["payload"].get("execution_id")) in wanted)
    ]


def confirm_remote_runs_stopped(
    store: Any,
    task_id: str,
    prober: RemoteRunProber | None,
    *,
    stage: str,
    execution_ids: Iterable[str] | None = None,
) -> bool:
    """True when every unresolved remote run of the task is confirmed stopped (recording each confirmation)."""

    for run in unresolved_remote_runs(store, task_id, execution_ids):
        if prober is None:
            return False
        try:
            confirmed = prober(run) is True
        except Exception:
            confirmed = False
        if not confirmed:
            return False
        record_remote_run_stopped(store, task_id=task_id, stage=stage, payload=run)
    return True


__all__ = [
    "REMOTE_RUN_KIND",
    "REMOTE_RUN_STOPPED_KIND",
    "RemoteRunProber",
    "confirm_remote_runs_stopped",
    "record_remote_run",
    "record_remote_run_stopped",
    "unresolved_remote_runs",
]


def record_remote_run_stopped(store: Any, *, task_id: str, stage: str, payload: Mapping[str, Any]) -> None:
    """The engine itself saw the run finish, or interrupted it and confirmed the stop."""

    if store.get_artifact(f"remote-run-stopped-{payload['execution_id']}") is not None:
        return
    record = {"execution_id": payload["execution_id"], "thread_id": payload.get("thread_id"), "engine": payload.get("engine")}
    store.record_artifact(
        artifact_id=f"remote-run-stopped-{payload['execution_id']}", task_id=task_id, kind=REMOTE_RUN_STOPPED_KIND,
        stage=stage, sha256=_digest(record), payload=record,
    )
