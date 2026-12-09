"""Scored implementer routing with checkpoint-and-reroute (docs/T3_ENGINE.md, "Implementer routing").

An engine that can implement on more than one provider gives the supervisor an ``ImplementerSelector``: the ranked
candidates, whether each may be used for a task right now (``refusal``: adapter preflight, the submission's provider
constraints, the project's standing policy) and whether the task may switch provider mid-attempt (``allow_switch``).

Selection is deterministic (same inputs, same choice):

1. **Filter.** A candidate already tried in this attempt, one whose availability record is out of credit
   (``credits_exhausted``, until the owner confirms a top-up) or limited until a time still in the future, an API-billed one
   (never auto-selected: owner decision 12, the standing policy must cover paid spend), or one ``refusal`` names, is skipped.
2. **Score.** ``prior + risk[task risk] + size[task size]`` from the owner's static priors in config; ties keep the
   configured order. ``task size`` is derived from the ticket (``small`` up to 3 owned files, ``medium`` up to 10, else
   ``large``).

The choice is recorded before dispatch (``implementation-selection-<slot execution id>``, kind
``implementation_selection``) and journalled as ``implementer_selected``. Slot 0 uses the attempt's execution id, so an
attempt that never reroutes looks exactly as before; a reroute slot is ``<execution id>-r<n>`` in the same worktree.

**Checkpoint and reroute.** When an implementer ends in a provider limit or credit exhaustion and switching is allowed,
the supervisor checkpoints the worktree (``checkpoint_worktree``: the commits since the base plus every uncommitted change,
captured as a commit object under ``refs/orchid/checkpoints/...`` without touching the branch, the index or the files) and
records it (``implementation-checkpoint-<slot>``, with the partial diff as a file); then the same attempt continues on the
next ready candidate in a new thread, told what is already done. No task retry is spent. With switching not allowed, or
no other candidate ready, the task waits in ``PROVIDER_WAIT`` as before.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .review_fallback import credits_exhausted, limited_until

SELECTION_KIND = "implementation_selection"
CHECKPOINT_KIND = "implementation_checkpoint"
# Bounded by the candidates anyway (each at most once per attempt); a hard stop against a broken selector.
MAX_IMPLEMENTATION_SLOTS = 16
# The partial diff kept with a checkpoint is cut here (the checkpoint commit holds everything).
MAX_CHECKPOINT_DIFF_BYTES = 4 * 1024 * 1024
CHECKPOINT_REF_PREFIX = "refs/orchid/checkpoints/"
_REF_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


@dataclass(frozen=True)
class ImplementerCandidate:
    """One ranked implementer. ``provider`` is the registered provider alias the request is sent to."""

    provider: str
    instance_id: str
    model: str
    independence_group: str
    availability_key: tuple[str, str] | None = None
    billing_mode: str = "subscription"
    prior: float = 0.0
    risk: tuple[tuple[str, float], ...] = ()
    size: tuple[tuple[str, float], ...] = ()
    rank: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "instance_id": self.instance_id,
            "model": self.model,
            "independence_group": self.independence_group,
            "billing_mode": self.billing_mode,
            "availability_key": "/".join(self.availability_key) if self.availability_key else None,
            "rank": self.rank,
        }

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"


class ImplementerSelector(Protocol):
    def candidates(self) -> Sequence[ImplementerCandidate]:
        """The configured implementers, in the owner's order."""

    def refusal(self, candidate: ImplementerCandidate, task: Mapping[str, Any]) -> str | None:
        """``None`` when the candidate may be dispatched for ``task`` now (preflight, constraints, policy)."""

    def allow_switch(self, task: Mapping[str, Any]) -> bool:
        """Whether ``task`` may continue on another implementer after a provider limit mid-attempt."""


def task_size(task: Mapping[str, Any]) -> str:
    owned = task.get("owned_files")
    count = len(owned) if isinstance(owned, (list, tuple)) else 0
    return "small" if count <= 3 else "medium" if count <= 10 else "large"


def score(candidate: ImplementerCandidate, task: Mapping[str, Any]) -> float:
    return (
        candidate.prior
        + dict(candidate.risk).get(str(task.get("risk", "")), 0.0)
        + dict(candidate.size).get(task_size(task), 0.0)
    )


def ranked(candidates: Sequence[ImplementerCandidate], task: Mapping[str, Any]) -> list[tuple[ImplementerCandidate, float]]:
    """Highest score first; equal scores keep the configured order."""

    scored = [(candidate, score(candidate, task)) for candidate in candidates]
    return sorted(scored, key=lambda item: (-item[1], item[0].rank))


def unavailable(availability: Any, candidate: Any, now: datetime) -> tuple[str, datetime | None] | None:
    """Why the live tracker says ``candidate`` cannot run now: ``("credits_exhausted", None)`` (until a confirmed
    top-up) or ``("usage_limited", until)``; ``None`` when it may run."""

    if credits_exhausted(availability, candidate):
        return "credits_exhausted", None
    until = limited_until(availability, candidate, now)
    return ("usage_limited", until) if until is not None else None


def checkpoint_ref(slot_execution_id: str) -> str:
    digest = hashlib.sha256(slot_execution_id.encode("utf-8")).hexdigest()[:12]
    return f"{CHECKPOINT_REF_PREFIX}{_REF_UNSAFE.sub('_', slot_execution_id)[:100]}-{digest}"


def _git_env(**extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="Orchid", GIT_AUTHOR_EMAIL="orchid@localhost",
        GIT_COMMITTER_NAME="Orchid", GIT_COMMITTER_EMAIL="orchid@localhost",
        GIT_TERMINAL_PROMPT="0", **extra,
    )
    return env


def _git(worktree: Path, *args: str, env: Mapping[str, str] | None = None, text: bool = True) -> Any:
    result = subprocess.run(
        ["git", "-C", str(worktree), *args], check=False, capture_output=True, text=text,
        env=dict(env) if env is not None else _git_env(), timeout=120,
    )
    if result.returncode != 0:
        stderr = result.stderr if text else result.stderr.decode("utf-8", "replace")
        raise RuntimeError(f"git {args[0]} failed ({result.returncode}): {stderr.strip()[:300]}")
    return result.stdout


@dataclass
class Checkpoint:
    base_sha: str
    head_sha: str
    checkpoint_sha: str
    checkpoint_ref: str
    commits: list[str] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    uncommitted_files: list[str] = field(default_factory=list)
    diff: bytes = b""
    diff_truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_sha": self.base_sha,
            "head_sha": self.head_sha,
            "checkpoint_sha": self.checkpoint_sha,
            "checkpoint_ref": self.checkpoint_ref,
            "commits": list(self.commits),
            "changed_files": list(self.changed_files),
            "uncommitted_files": list(self.uncommitted_files),
            "diff_truncated": self.diff_truncated,
        }


def checkpoint_worktree(worktree: Path, *, base_sha: str, ref: str) -> Checkpoint:
    """Capture everything an interrupted worker left in ``worktree`` without changing it.

    The commits since ``base_sha`` stay as they are on the branch; uncommitted and untracked changes (not ignored ones,
    never ``.orchid``) are written into a commit object on top of ``HEAD`` through a private index, and ``ref`` is set to
    it, so the work survives even if the worktree is later removed. The branch, the index and the files are untouched:
    the next worker finds the worktree exactly as it was left."""

    head = _git(worktree, "rev-parse", "--verify", "HEAD^{commit}").strip()
    commits = _git(worktree, "rev-list", "--reverse", f"{base_sha}..{head}").split()
    with tempfile.TemporaryDirectory(prefix="orchid-checkpoint-") as scratch:
        env = _git_env(GIT_INDEX_FILE=str(Path(scratch) / "index"))
        _git(worktree, "read-tree", head, env=env)
        _git(worktree, "add", "-A", "--", ".", ":(exclude).orchid", env=env)
        tree = _git(worktree, "write-tree", env=env).strip()
    if tree == _git(worktree, "rev-parse", f"{head}^{{tree}}").strip():
        snapshot, uncommitted = head, []
    else:
        # Pinned dates (the head commit's committer date): the same worktree always gives the same checkpoint SHA, so a
        # restart that retakes a checkpoint it wrote but never recorded finds exactly the files it left.
        when = _git(worktree, "show", "-s", "--format=%ct", head).strip() + " +0000"
        snapshot = _git(
            worktree, "commit-tree", tree, "-p", head, "-m", "orchid checkpoint: uncommitted work of an interrupted worker",
            env=_git_env(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when),
        ).strip()
        uncommitted = _git(worktree, "diff", "--name-only", "--no-renames", head, snapshot).split("\n")
    _git(worktree, "update-ref", ref, snapshot)
    changed = _git(worktree, "diff", "--name-only", "--no-renames", base_sha, snapshot).split("\n")
    diff = _git(worktree, "diff", "--binary", "--no-renames", base_sha, snapshot, text=False)
    return Checkpoint(
        base_sha=base_sha, head_sha=head, checkpoint_sha=snapshot, checkpoint_ref=ref, commits=commits,
        changed_files=[name for name in changed if name], uncommitted_files=[name for name in uncommitted if name],
        diff=diff[:MAX_CHECKPOINT_DIFF_BYTES], diff_truncated=len(diff) > MAX_CHECKPOINT_DIFF_BYTES,
    )


__all__ = [
    "CHECKPOINT_KIND",
    "CHECKPOINT_REF_PREFIX",
    "Checkpoint",
    "ImplementerCandidate",
    "ImplementerSelector",
    "MAX_IMPLEMENTATION_SLOTS",
    "SELECTION_KIND",
    "checkpoint_ref",
    "checkpoint_worktree",
    "ranked",
    "score",
    "task_size",
    "unavailable",
]
