"""Frozen, provider-neutral worker gateway contracts (v1).

The contracts deliberately contain no provider SDK, CLI, or native model fields.  They are
plain dataclasses so a future Claude Code, OpenCode, or Codex adapter can be added without
changing a supervisor-facing request or result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
from pathlib import Path
from threading import Event
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .limits import LimitSignal
from .review_report import ReviewReportPathError, validate_review_report_path

CONTRACT_VERSION = "1"
WORKER_OUTPUT_SCHEMA = "worker_output/v1"
# ``plan`` (additive, docs/PLANNER.md): a read-only run whose report carries a ``plan`` object (``plan.v1.json``
# ``plan_draft``); it changes nothing in the repository.
WORKER_ROLES = frozenset({"implement", "revise", "review", "plan"})


class ContractValidationError(ValueError):
    """A serialized provider contract did not satisfy the frozen schema."""


class NormalizedOutcome(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    RATE_LIMITED = "RATE_LIMITED"
    SESSION_LIMIT = "SESSION_LIMIT"
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    NEEDS_HUMAN = "NEEDS_HUMAN"


def _frozen(value: Mapping[str, Any]) -> Mapping[str, Any]:
    def freeze(item: Any) -> Any:
        if isinstance(item, Mapping):
            return MappingProxyType({key: freeze(child) for key, child in item.items()})
        if isinstance(item, list):
            return tuple(freeze(child) for child in item)
        if isinstance(item, tuple):
            return tuple(freeze(child) for child in item)
        return item
    return freeze(value)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class CancellationToken:
    """Cooperative cancellation passed to adapters; adapters must check it promptly."""

    _event: Event = field(default_factory=Event, compare=False, repr=False)

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


@dataclass(frozen=True)
class WorkerInput:
    """Complete, immutable authority given to one worker execution."""

    execution_id: str
    task: Mapping[str, Any]
    repository_path: Path
    worktree_path: Path
    context_packet: Mapping[str, Any]
    permitted_tools: tuple[str, ...]
    timeout_seconds: float
    maximum_attempts: int
    output_schema: str = WORKER_OUTPUT_SCHEMA
    role: str = "implement"
    attempt: int = 1
    input_sha: str | None = None
    candidate_sha: str | None = None
    deadline_at: str | None = None
    branch: str | None = None
    accepted_findings: tuple[Mapping[str, Any], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "task", _frozen(self.task))
        object.__setattr__(self, "context_packet", _frozen(self.context_packet))
        object.__setattr__(self, "repository_path", Path(self.repository_path).resolve())
        object.__setattr__(self, "worktree_path", Path(self.worktree_path).resolve())
        object.__setattr__(self, "permitted_tools", tuple(self.permitted_tools))
        object.__setattr__(self, "accepted_findings", tuple(_frozen(item) for item in self.accepted_findings))
        if not self.execution_id or not self.task.get("task_id"):
            raise ContractValidationError("execution_id and immutable task.task_id are required")
        if self.timeout_seconds <= 0 or self.maximum_attempts < 1:
            raise ContractValidationError("timeout_seconds must be positive and maximum_attempts >= 1")
        if self.output_schema != WORKER_OUTPUT_SCHEMA:
            raise ContractValidationError("unsupported worker output schema")
        if self.role not in WORKER_ROLES:
            raise ContractValidationError("worker role must be implement, revise, review, or plan")
        if self.role == "review" and not self.candidate_sha:
            raise ContractValidationError("review worker input requires candidate_sha")
        if self.role == "plan" and not self.input_sha:
            # The planner (docs/PLANNER.md) reads a checkout of the plan's base and writes nothing.
            raise ContractValidationError("plan worker input requires input_sha")

    @property
    def task_id(self) -> str:
        return str(self.task["task_id"])


@dataclass(frozen=True)
class ProviderRequest:
    """The supervisor-facing gateway request; providers receive no extra authority."""

    invocation_id: str
    worker: WorkerInput
    provider_name: str
    model_class: str = "cheap"
    output_path: Path | None = None

    def __post_init__(self) -> None:
        if not self.invocation_id or not self.provider_name:
            raise ContractValidationError("invocation_id and provider_name are required")
        if self.model_class not in {"cheap", "strong"}:
            raise ContractValidationError("model_class must be cheap or strong")
        output = self.output_path or self.worker.worktree_path / ".orchid" / "worker-output.json"
        resolved_output = Path(output).resolve()
        worktree = self.worker.worktree_path
        if resolved_output == worktree or worktree not in resolved_output.parents:
            # A review report may (and when the supervisor dispatches one, does) go to a supervisor-owned directory
            # outside every worktree (``contracts.review_report``); nothing else may leave the worktree.
            if self.worker.role != "review" or self.output_path is None:
                raise ContractValidationError("provider output_path must stay inside the assigned worktree")
            try:
                resolved_output = validate_review_report_path(Path(self.output_path))
            except (ReviewReportPathError, OSError):
                raise ContractValidationError(
                    "a review output_path outside the worktree must be a supervisor-owned review report path"
                ) from None
        object.__setattr__(self, "output_path", resolved_output)


@dataclass(frozen=True)
class AdapterIdentity:
    provider: str
    provider_org: str
    adapter_version: str
    qualified_model_classes: frozenset[str]
    model_by_class: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "qualified_model_classes", frozenset(self.qualified_model_classes))
        object.__setattr__(self, "model_by_class", _frozen(self.model_by_class))


@dataclass(frozen=True)
class ProviderUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    provider_reported: bool = False


@dataclass(frozen=True)
class WorkerOutput:
    """Schema-validated worker report. Claims are handoff evidence, not test authority."""

    execution_id: str
    task_id: str
    role: str
    status: str
    summary: str
    files_changed: tuple[str, ...] = ()
    commands_executed: tuple[Mapping[str, Any], ...] = ()
    test_results: tuple[Mapping[str, Any], ...] = ()
    assumptions: tuple[str, ...] = ()
    unresolved_risks: tuple[str, ...] = ()
    acceptance_status: str = "not_verified"
    logs_artifacts: Mapping[str, str] = field(default_factory=dict)
    provider_metadata: Mapping[str, Any] = field(default_factory=dict)
    input_sha: str | None = None
    head_sha: str | None = None
    commit_shas: tuple[str, ...] = ()
    requirements_addressed: tuple[str, ...] = ()
    findings: tuple[Mapping[str, Any], ...] = ()
    blockers: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    contract_version: str = CONTRACT_VERSION
    schema: str = WORKER_OUTPUT_SCHEMA
    # Optional, additive (docs/SCOPE_AMENDMENTS.md): ``{"paths": [...], "reason": "..."}``, a request to add paths to the
    # task's ``owned_files``. A request, never a grant: the supervisor decides (policy or owner) and records it.
    scope_amendment: Mapping[str, Any] | None = None
    # Optional, additive (docs/PLANNER.md): the ``plan`` role's plan, validated by the planner against
    # ``contracts/plan.v1.json``. Absent for every other role.
    plan: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        def plain(value: Any) -> Any:
            if isinstance(value, Mapping):
                return {key: plain(child) for key, child in value.items()}
            if isinstance(value, tuple):
                return [plain(child) for child in value]
            return value
        document = {
            "contract_version": self.contract_version, "schema": self.schema,
            "execution_id": self.execution_id, "task_id": self.task_id, "role": self.role,
            "status": self.status, "input_sha": self.input_sha, "head_sha": self.head_sha,
            "commit_shas": plain(self.commit_shas), "changed_files": plain(self.files_changed),
            "summary": self.summary, "requirements_addressed": list(self.requirements_addressed),
            "tests_claimed": plain(self.test_results),
            "findings": plain(self.findings), "blockers": plain(self.blockers), "open_questions": plain(self.open_questions),
        }
        if self.scope_amendment is not None:  # absent when unused, so existing reports and their hashes do not change
            document["scope_amendment"] = plain(self.scope_amendment)
        if self.plan is not None:  # likewise absent for every role but ``plan``
            document["plan"] = plain(self.plan)
        return document


def validate_worker_output(payload: Mapping[str, Any], request: ProviderRequest | None = None) -> WorkerOutput:
    """Validate untrusted report JSON and return the normalized immutable form."""
    required = {
        "contract_version", "schema", "execution_id", "task_id", "role", "status", "summary",
        "input_sha", "head_sha", "commit_shas", "changed_files", "requirements_addressed",
        "tests_claimed", "findings", "blockers", "open_questions",
    }
    missing = required - set(payload)
    if missing:
        raise ContractValidationError(f"worker output missing fields: {', '.join(sorted(missing))}")
    if payload["contract_version"] != CONTRACT_VERSION or payload["schema"] != WORKER_OUTPUT_SCHEMA:
        raise ContractValidationError("unsupported worker output contract version or schema")
    if payload["status"] not in {"completed", "blocked", "failed"}:
        raise ContractValidationError("worker output has an unknown status")
    if payload["role"] not in WORKER_ROLES:
        raise ContractValidationError("worker output has an unknown role")
    if not isinstance(payload["summary"], str) or not payload["summary"].strip():
        raise ContractValidationError("worker output summary must be non-empty")
    if payload["status"] == "blocked" and not payload.get("blockers"):
        raise ContractValidationError("blocked worker output requires blockers")
    if request and (payload["execution_id"] != request.worker.execution_id or payload["task_id"] != request.worker.task_id):
        raise ContractValidationError("worker output identity does not match gateway request")
    if request and payload["role"] != request.worker.role:
        raise ContractValidationError("worker output role does not match gateway request")
    sequence_fields = ("changed_files", "tests_claimed", "assumptions", "unresolved_risks", "commit_shas", "requirements_addressed", "findings", "blockers", "open_questions")
    for name in sequence_fields:
        if name in payload and not isinstance(payload[name], list):
            raise ContractValidationError(f"worker output {name} must be a list")
    full_sha = lambda value: isinstance(value, str) and len(value) in range(40, 65) and all(character in "0123456789abcdef" for character in value)
    if not full_sha(payload["input_sha"]):
        raise ContractValidationError("worker output input_sha must be a full git SHA")
    if payload["status"] == "completed":
        if not full_sha(payload["head_sha"]):
            raise ContractValidationError("completed worker output requires a full head_sha")
        if payload["role"] in {"implement", "revise"} and not payload["commit_shas"]:
            raise ContractValidationError("completed implementation output requires commit_shas")
        if not all(full_sha(commit) for commit in payload["commit_shas"]):
            raise ContractValidationError("worker output commit_shas must contain full git SHAs")
    if payload["role"] != "review" and payload["findings"]:
        raise ContractValidationError("findings are permitted only in review output")
    amendment = _validate_scope_amendment(payload.get("scope_amendment"), payload["role"])
    if request and payload["role"] == "review" and payload["head_sha"] != request.worker.candidate_sha:
        raise ContractValidationError("review output head_sha must match candidate_sha")
    plan = payload.get("plan")
    if payload["role"] == "plan":
        # Read-only: no commit, no changed file, the head is the input; the plan itself is checked by the planner.
        if payload["commit_shas"] or payload["changed_files"]:
            raise ContractValidationError("plan output must not report commits or changed files")
        if payload["status"] == "completed":
            if payload["head_sha"] != payload["input_sha"]:
                raise ContractValidationError("plan output head_sha must equal input_sha")
            if not isinstance(plan, Mapping):
                raise ContractValidationError("completed plan output requires a plan object")
        elif plan is not None and not isinstance(plan, Mapping):
            raise ContractValidationError("plan output plan must be an object")
    elif plan is not None:
        raise ContractValidationError("plan is permitted only in plan output")
    return WorkerOutput(
        execution_id=payload["execution_id"], task_id=payload["task_id"], role=payload["role"], status=payload["status"], summary=payload["summary"],
        files_changed=tuple(payload["changed_files"]), commands_executed=tuple(payload.get("commands_executed", [])), test_results=tuple(payload["tests_claimed"]),
        assumptions=tuple(payload.get("assumptions", [])), unresolved_risks=tuple(payload.get("unresolved_risks", [])), acceptance_status=payload.get("acceptance_status", "not_verified"),
        logs_artifacts=_frozen(payload.get("logs_artifacts", {})), provider_metadata=_frozen(payload.get("provider_metadata", {})), input_sha=payload.get("input_sha"), head_sha=payload.get("head_sha"),
        commit_shas=tuple(payload.get("commit_shas", [])), requirements_addressed=tuple(payload.get("requirements_addressed", [])), findings=tuple(payload.get("findings", [])),
        blockers=tuple(payload.get("blockers", [])), open_questions=tuple(payload.get("open_questions", [])),
        scope_amendment=amendment,
        plan=_frozen(dict(plan)) if isinstance(plan, Mapping) else None,
    )


MAX_AMENDMENT_PATHS = 50
MAX_AMENDMENT_REASON = 500


def _validate_scope_amendment(value: Any, role: str) -> Mapping[str, Any] | None:
    """The optional ``scope_amendment`` of a worker report: ``{"paths": [safe repo-relative paths or globs], "reason"}``."""

    if value is None:
        return None
    if role not in {"implement", "revise"}:
        raise ContractValidationError("scope_amendment is permitted only in implement or revise output")
    if not isinstance(value, Mapping) or set(value) - {"paths", "reason"}:
        raise ContractValidationError("scope_amendment must be an object with only paths and reason")
    paths, reason = value.get("paths"), value.get("reason")
    if not isinstance(paths, list) or not paths or len(paths) > MAX_AMENDMENT_PATHS:
        raise ContractValidationError(f"scope_amendment paths must be a list of 1 to {MAX_AMENDMENT_PATHS} entries")
    from .task import _safe_relative_pattern

    safe = [_safe_relative_pattern("scope_amendment path", item) for item in paths]
    if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_AMENDMENT_REASON:
        raise ContractValidationError(f"scope_amendment reason must be 1 to {MAX_AMENDMENT_REASON} characters")
    return _frozen({"paths": list(dict.fromkeys(safe)), "reason": reason.strip()})


@dataclass(frozen=True)
class AuditMetadata:
    invocation_id: str
    execution_id: str
    provider: str
    provider_org: str
    model: str
    model_class: str
    adapter_version: str
    started_at: str = field(default_factory=_utcnow)
    finished_at: str | None = None
    request_sha256: str | None = None

    @classmethod
    def for_request(cls, request: ProviderRequest, identity: AdapterIdentity) -> "AuditMetadata":
        digest = sha256(repr(request).encode()).hexdigest()
        return cls(request.invocation_id, request.worker.execution_id, identity.provider, identity.provider_org,
                   identity.model_by_class.get(request.model_class, request.model_class), request.model_class,
                   identity.adapter_version, request_sha256=digest)


@dataclass(frozen=True)
class ProviderExecutionResult:
    outcome: NormalizedOutcome
    audit: AuditMetadata
    worker_output: WorkerOutput | None = None
    failure_reason: str | None = None
    exit_code: int | None = None
    stdout_path: Path | None = None
    stderr_path: Path | None = None
    usage: ProviderUsage = field(default_factory=ProviderUsage)
    limit_signal: LimitSignal | None = None
    # The adapter's safe failure code and its bounded ``(key, value)`` facts (``RawAdapterOutcome.safe_error_detail``), set
    # only when the adapter opts in (``surface_safe_error``): the execution result and the BLOCKED reason then carry them.
    # ``None`` for every other result, whose records and reasons stay exactly as before.
    failure_code: str | None = None
    failure_detail: tuple[tuple[str, str], ...] = ()

    @property
    def succeeded(self) -> bool:
        return self.outcome is NormalizedOutcome.SUCCESS
