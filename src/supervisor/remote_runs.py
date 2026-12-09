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
# Stamped on every stop record written from here on: the engine confirmed the stop by its strict reading (for T3: every run
# terminal and nothing pending, confirmed by a second full snapshot after a quiet interval). A ``remote_run_stopped`` record
# without it was written by an earlier Orchid, which concluded from weaker reads, so for a T3 run it is not evidence: the run
# is confirmed again. Artifacts are immutable and the old record keeps its id, so a stamped record has its own id.
REMOTE_STOP_BASIS = "engine_strict_settled_stop/2"
_STOPPED_ID = "remote-run-stopped-v2-"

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
    stopped: set[str] = set()  # confirmed by the current, strict confirmation
    legacy: set[str] = set()  # recorded without a basis (an earlier Orchid)
    for item in artifacts:
        if item["kind"] != REMOTE_RUN_STOPPED_KIND:
            continue
        execution_id = str(item["payload"].get("execution_id"))
        (stopped if item["payload"].get("basis") == REMOTE_STOP_BASIS else legacy).add(execution_id)
    unresolved = []
    for item in artifacts:
        payload = item["payload"]
        execution_id = str(payload.get("execution_id"))
        if item["kind"] != REMOTE_RUN_KIND or (wanted is not None and execution_id not in wanted):
            continue
        if execution_id in stopped:
            continue
        if execution_id in legacy and payload.get("engine") != "t3":
            continue  # only T3's earlier stop records are distrusted
        unresolved.append(dict(payload))
    return unresolved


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
    "REMOTE_STOP_BASIS",
    "RemoteRunProber",
    "confirm_remote_runs_stopped",
    "record_remote_run",
    "record_remote_run_stopped",
    "unresolved_remote_runs",
]


def record_remote_run_stopped(store: Any, *, task_id: str, stage: str, payload: Mapping[str, Any]) -> None:
    """The engine itself saw the run finish, or interrupted it and confirmed the stop."""

    artifact_id = f"{_STOPPED_ID}{payload['execution_id']}"
    if store.get_artifact(artifact_id) is not None:
        return
    record = {
        "execution_id": payload["execution_id"], "thread_id": payload.get("thread_id"), "engine": payload.get("engine"),
        "basis": REMOTE_STOP_BASIS,
    }
    store.record_artifact(
        artifact_id=artifact_id, task_id=task_id, kind=REMOTE_RUN_STOPPED_KIND,
        stage=stage, sha256=_digest(record), payload=record,
    )
