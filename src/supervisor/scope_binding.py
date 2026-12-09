"""Whether a scope amendment is still bound to its candidate (docs/SCOPE_AMENDMENTS.md).

One rule, shared by the supervisor (when it commits an owner's answer, or looks at a waiting gate) and start-up recovery
(which re-checks every waiting gate, because ``serve --loop`` never drives a task that only waits for its owner): the
amendment's execution must have a worktree whose ``HEAD`` is still the ``candidate_sha`` the amendment was recorded for.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .verification import DeterministicVerifier


def candidate_problem(store: Any, row: Mapping[str, Any]) -> str | None:
    """``None`` while the amendment's candidate is still its worktree's commit, else the ``void:...`` rule that closes it."""

    candidate = row.get("candidate_sha")
    record = store.get_worktree(str(row["execution_id"]))
    if not candidate or record is None:
        return "void:candidate_unbound"
    try:
        head = DeterministicVerifier._git(Path(record["path"]), "rev-parse", "HEAD").strip()
    except (RuntimeError, OSError):  # the checkout is gone (a reboot, a cleanup) or is no repository any more
        return "void:candidate_unavailable"
    return None if head == candidate else "void:candidate_drift"
