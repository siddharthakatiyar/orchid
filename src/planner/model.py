"""Plan documents: validation of a draft and its translation into task submissions (docs/PLANNER.md).

Pure functions, no I/O. A draft is accepted only when every check here passes, so approving it can never fail half
way: each node already is a valid ``task_submission`` (execution-api.v1) when the owner sees it.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

PLAN_SCHEMA = "orchid.plan/v1"
MAX_NODES = 12
MAX_SCOPE_ENTRIES = 20
PLAN_ID_PREFIX = "plan-"
_PLAN_SLUG_MAX = 80
_GLOB_CHARS = set("*?[")
# Paths a plan node may never own: Orchid's own report directory and git metadata.
_RESERVED_PREFIXES = (".orchid", ".git")

STATUSES = ("GENERATING", "DRAFT", "REJECTED", "FAILED", "APPROVED", "RUNNING", "BLOCKED", "DONE")
# Plans whose tasks exist and are rolled up by the executor.
EXECUTING_STATUSES = frozenset({"APPROVED", "RUNNING", "BLOCKED", "DONE"})
# A revise is accepted from these (a new revision is generated or written); anything approved has tasks and is not
# revised: cancel what is left and create a new plan instead.
REVISABLE_STATUSES = frozenset({"DRAFT", "REJECTED", "FAILED"})

# Why a held task (DRAFT, not released) cannot be released yet: a dependency failed or is itself held, or the
# dependencies' integrated work is not on the integration branch (pull-request integration).
DEPENDENCY_BLOCKED = "dependency_blocked"
DEPENDENCY_NOT_INTEGRATED = "dependency_not_integrated"


def plain(value: Any) -> Any:
    """A JSON-plain copy of a (possibly frozen: MappingProxyType, tuples) value."""

    if isinstance(value, Mapping):
        return {str(key): plain(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(child) for child in value]
    return value


def sha256_json(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def derive_plan_id(correlation_id: str) -> str:
    """Deterministic plan id for the idempotency key ``correlation_id`` (``plan-<slug>``)."""

    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", correlation_id).strip("-._")
    if slug != correlation_id or not slug or len(slug) > _PLAN_SLUG_MAX or ".." in slug:
        digest = hashlib.sha256(correlation_id.encode("utf-8", "surrogatepass")).hexdigest()[:12]
        prefix = slug[:60].strip("-._").replace("..", ".")
        slug = f"{prefix}-{digest}" if prefix else digest
    return PLAN_ID_PREFIX + slug


def child_task_id(plan_id: str, node_id: str) -> str:
    return f"{plan_id}-{node_id}"


@dataclass
class DraftCheck:
    """The outcome of :func:`check_draft`: the normalised draft, its topological order, and what is wrong with it."""

    draft: dict[str, Any] | None
    order: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    submissions: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors and self.draft is not None


def topological_order(nodes: Sequence[Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """Kahn's algorithm, stable in declaration order. Returns ``(order, nodes left on a cycle)``."""

    ids = [str(node["id"]) for node in nodes]
    deps = {str(node["id"]): [str(d) for d in node.get("depends_on", [])] for node in nodes}
    remaining = {node_id: len(set(deps[node_id])) for node_id in ids}
    dependents: dict[str, list[str]] = {node_id: [] for node_id in ids}
    for node_id in ids:
        for dep in set(deps[node_id]):
            dependents.setdefault(dep, []).append(node_id)
    order: list[str] = []
    ready = [node_id for node_id in ids if remaining[node_id] == 0]
    while ready:
        current = ready.pop(0)
        order.append(current)
        for child in sorted(dependents.get(current, []), key=ids.index):
            remaining[child] -= 1
            if remaining[child] == 0:
                ready.append(child)
    return order, [node_id for node_id in ids if node_id not in order]


def _find_cycle(nodes: Sequence[Mapping[str, Any]], stuck: Sequence[str]) -> list[str]:
    """One concrete cycle among the nodes Kahn could not order, for the error message."""

    deps = {str(node["id"]): [str(d) for d in node.get("depends_on", [])] for node in nodes}
    stuck_set = set(stuck)
    start = stuck[0]
    path: list[str] = []
    seen: dict[str, int] = {}
    current = start
    while current not in seen:
        seen[current] = len(path)
        path.append(current)
        current = next(dep for dep in deps[current] if dep in stuck_set)
    return path[seen[current]:] + [current]


def _too_broad(pattern: str) -> bool:
    first = PurePosixPath(pattern).parts[0] if PurePosixPath(pattern).parts else pattern
    return pattern in {".", "./"} or first in {"*", "**"}


def _scope_errors(node_id: str, scope: Sequence[str], prohibited: Sequence[str]) -> list[str]:
    errors: list[str] = []
    if len(scope) != len(set(scope)):
        errors.append(f"node {node_id}: scope lists a path twice")
    for entry in scope:
        if not isinstance(entry, str):
            continue
        parts = PurePosixPath(entry).parts
        if not parts or entry.startswith("/") or ".." in parts or "\\" in entry or entry.startswith("!"):
            errors.append(f"node {node_id}: scope {entry!r} is not a safe repository-relative path or glob")
            continue
        if parts[0] in _RESERVED_PREFIXES or any(parts[0].startswith(prefix + "/") for prefix in _RESERVED_PREFIXES):
            errors.append(f"node {node_id}: scope {entry!r} is reserved (.git, .orchid)")
            continue
        if _too_broad(entry):
            errors.append(
                f"node {node_id}: scope {entry!r} is too broad: name the directories or files the ticket changes"
            )
            continue
        if entry in prohibited:
            errors.append(f"node {node_id}: scope {entry!r} is a prohibited_files entry")
    return errors


def _directory_glob(pattern: str) -> str | None:
    """``src/pkg`` for ``src/pkg/*`` or ``src/pkg/**``; ``None`` for anything else."""

    for suffix in ("/**", "/*"):
        if pattern.endswith(suffix) and not _GLOB_CHARS & set(pattern[: -len(suffix)]):
            return pattern[: -len(suffix)]
    return None


def _pair_overlaps(a: str, b: str) -> bool:
    if a == b:
        return True
    if not _GLOB_CHARS & set(a) and fnmatch.fnmatchcase(a, b):
        return True
    if not _GLOB_CHARS & set(b) and fnmatch.fnmatchcase(b, a):
        return True
    for glob, other in ((a, b), (b, a)):
        directory = _directory_glob(glob)
        if directory is not None and (other == directory or other.startswith(directory + "/")):
            return True
    return False


def _overlaps(left: Sequence[str], right: Sequence[str]) -> list[str]:
    """Scope entries two nodes share (exactly, or one path inside the other's glob)."""

    return [a if a == b else f"{a} ~ {b}" for a in left for b in right if _pair_overlaps(a, b)]


def _ancestors(deps: Mapping[str, Sequence[str]]) -> dict[str, set[str]]:
    memo: dict[str, set[str]] = {}

    def visit(node_id: str) -> set[str]:
        if node_id not in memo:
            memo[node_id] = set()
            result: set[str] = set()
            for dep in deps.get(node_id, ()):
                result.add(dep)
                result |= visit(dep)
            memo[node_id] = result
        return memo[node_id]

    for node_id in deps:
        visit(node_id)
    return memo


def substitute_task_id(value: Any, task_id: str) -> Any:
    if isinstance(value, str):
        return value.replace("${task_id}", task_id)
    if isinstance(value, Mapping):
        return {key: substitute_task_id(child, task_id) for key, child in value.items()}
    if isinstance(value, list):
        return [substitute_task_id(child, task_id) for child in value]
    return value


def child_submission(submission: Mapping[str, Any], *, plan_id: str, node: Mapping[str, Any]) -> dict[str, Any]:
    """The ``task_submission`` (execution-api.v1) a node becomes when its plan is approved. Its ``revision`` is the
    task's own (1: a new task); the plan revision it came from is ``task.plan.revision``."""

    defaults = submission["task_defaults"]
    task_id = child_task_id(plan_id, str(node["id"]))
    repo = {key: submission["repo"][key] for key in ("url", "base_ref", "default_branch") if key in submission["repo"]}
    objective = f"{node['title']}\n\n{node['description']}\n\nPart of {plan_id}: {submission['objective']}"
    requirements = list(node.get("requirements") or [node["description"]])
    if len(objective) > 20000:
        requirements.append(f"Plan objective for {plan_id}: {submission['objective']}")
        objective = f"{node['title']}\n\n{node['description']}"
    if submission.get("owner_notes"):
        requirements.append(f"Owner constraints for this plan:\n{submission['owner_notes']}")
    document: dict[str, Any] = {
        "schema_version": "orchid.execution-api/v1",
        "kind": "task_submission",
        "correlation_id": f"{plan_id}/{node['id']}",
        "revision": 1,
        "repo": repo,
        "task": {
            "contract_version": "1",
            "risk": defaults.get("risk", "ordinary"),
            "objective": objective,
            "requirements": requirements,
            "owned_files": list(node["scope"]),
            "prohibited_files": list(defaults["prohibited_files"]),
            "frozen_interfaces": plain(defaults["frozen_interfaces"]),
            "non_goals": list(defaults["non_goals"]),
            "acceptance_criteria": list(node["acceptance"]),
            "required_tests": plain(defaults["required_tests"]),
            "required_commit": substitute_task_id(plain(defaults["required_commit"]), task_id),
            "required_report": plain(defaults["required_report"]),
        },
        "provider": plain(submission["provider"]),
        "budget": plain(submission["budget"]),
    }
    if "publication" in submission:
        document["publication"] = submission["publication"]
    if submission.get("requested_by"):
        document["requested_by"] = submission["requested_by"]
    return document


def check_draft(
    draft: Any, submission: Mapping[str, Any], *, plan_id: str, revision: int,
    schema_errors: Any, submission_errors: Any,
) -> DraftCheck:
    """Every check a draft must pass before an owner sees it.

    ``schema_errors(document, definition, contract)`` and ``submission_errors(task_submission)`` are injected so this
    module stays free of the transport (``orchidctl.schema`` and ``orchidctl.service`` provide them).
    """

    errors = schema_errors(draft, "plan_draft", "plan") if isinstance(draft, Mapping) else ["$: plan must be an object"]
    if errors:
        return DraftCheck(None, errors=[f"plan{error[1:]}" if error.startswith("$") else error for error in errors])
    draft = plain(draft)
    nodes: list[dict[str, Any]] = draft["nodes"]
    limit = min(int(submission.get("max_nodes") or MAX_NODES), MAX_NODES)
    result = DraftCheck(draft)
    if len(nodes) > limit:
        result.errors.append(f"plan has {len(nodes)} nodes; at most {limit} are allowed")
    ids = [node["id"] for node in nodes]
    duplicates = sorted({node_id for node_id in ids if ids.count(node_id) > 1})
    for node_id in duplicates:
        result.errors.append(f"node id {node_id!r} is used more than once")
    known = set(ids)
    for node in nodes:
        deps = node["depends_on"]
        if node["id"] in deps:
            result.errors.append(f"node {node['id']} depends on itself")
        if len(deps) != len(set(deps)):
            result.errors.append(f"node {node['id']}: depends_on lists a node twice")
        for dep in deps:
            if dep not in known:
                result.errors.append(f"node {node['id']} depends on {dep!r}, which is not a node of this plan")
    if result.errors:
        return result
    order, stuck = topological_order(nodes)
    if stuck:
        cycle = _find_cycle(nodes, stuck)
        result.errors.append("dependency cycle: " + " -> ".join(cycle))
        return result
    result.order = order
    prohibited = list(submission["task_defaults"].get("prohibited_files", []))
    for node in nodes:
        result.errors.extend(_scope_errors(node["id"], node["scope"], prohibited))
    for node in nodes:
        document = child_submission(submission, plan_id=plan_id, node=node)
        problems = submission_errors(document)
        if problems:
            result.errors.extend(f"node {node['id']}: {problem}" for problem in problems)
        else:
            result.submissions[node["id"]] = document
    if result.errors:
        return result
    deps = {node["id"]: list(node["depends_on"]) for node in nodes}
    ancestors = _ancestors(deps)
    for index, left in enumerate(nodes):
        for right in nodes[index + 1:]:
            if left["id"] in ancestors[right["id"]] or right["id"] in ancestors[left["id"]]:
                continue
            shared = _overlaps(left["scope"], right["scope"])
            if shared:
                result.warnings.append(
                    f"nodes {left['id']} and {right['id']} are independent but share scope ({', '.join(shared[:3])}); "
                    "their integrations may conflict: consider making one depend on the other"
                )
    return result


def node_order(draft: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The draft's nodes in topological order (declaration order among peers)."""

    nodes = {node["id"]: node for node in draft["nodes"]}
    order, _ = topological_order(list(draft["nodes"]))
    return [nodes[node_id] for node_id in order]
