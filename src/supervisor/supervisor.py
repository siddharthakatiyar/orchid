"""The first complete, deterministic autonomous control-plane vertical slice."""

from __future__ import annotations

from execution.candidate import CandidateError

import hashlib
import json
import fcntl
import math
import os
import re
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from dataclasses import replace as _replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from collections.abc import Callable, Sequence
from typing import Any, Mapping

from config import (
    ContributorIdentity,
    LifecycleRole,
    PriorFailure,
    RetryContext,
    RouteExhaustedDecision,
    RoutingReasonCode,
    canonical_json_bytes,
    sha256_hex,
    to_primitive,
)
from config.schema import IntegrationMode
from contracts import (
    ContractValidationError,
    path_matches,
    AuditMetadata,
    CancellationToken,
    NormalizedOutcome,
    ProviderExecutionResult,
    ProviderRequest,
    WorkerInput,
    WorkerOutput,
    submission_branch,
    validate_task_contract,
    validate_task_repository,
    validate_worker_output,
)
from contracts.limits import LimitKind, LimitSignal
from contracts.review_report import (
    ReviewReportDestinationError,
    is_review_report_path,
    reserve_review_report,
    review_report_root,
    unreserved_review_report_path,
)
from execution.process import LocalProcessRunner
from git.worktree import WorktreeManager
from policy import gate as policy_gate
from policy.budget import BudgetStop, remaining_seconds
from . import suites
from policy.scope_amendment import ScopeAmendmentPolicy, decide as decide_scope_amendment, widen_owned_files
from providers import DeterministicMockProvider, ProviderGateway, ProviderRegistry
from state import ClaimUnavailableError, InvalidTransitionError, NotFoundError, StateStore, TaskState
from state.availability import DEFAULT_ACCOUNT, AvailabilityStore
from state.store import HIGH_RISK_BLOCK_REASON, PULL_REQUEST_FAILURE_PREFIX, REPOSITORY_CHECK_FAILED

from .context import ContextBuildError, ContextBuilder, scope_amendment_context, wrap_operator_feedback
from .remote_runs import confirm_remote_runs_stopped, unresolved_remote_runs
from .scope_binding import candidate_problem
from .configured_execution import (
    ConfiguredExecutionService,
    PreparedInvocation,
    selected_target_from_snapshot,
)
from .integration import DeterministicIntegrator
from .provider_wait import build_live_availability_view
from .implementation_routing import (
    CHECKPOINT_KIND,
    MAX_IMPLEMENTATION_SLOTS,
    SELECTION_KIND as IMPLEMENTATION_SELECTION_KIND,
    ImplementerCandidate,
    checkpoint_ref,
    checkpoint_worktree,
    ranked,
    unavailable,
)
from .review_fallback import (
    DIFFERENT_FAMILY,
    MAX_REVIEW_SLOTS,
    SAME_FAMILY_LAST_RESORT,
    SELECTION_KIND,
    ReviewerCandidate,
    credits_exhausted,
    is_provider_outage,
    limited_until,
    slot_execution_id,
    stamp,
)
from .pull_request import PullRequestError, publish, worker_environment
from .verification import DeterministicVerifier, GO_SUITE


def _regressions_covered(scenarios, summary, paths):
    tests = [path for path in paths if re.search(r"(^|/)(tests?/|test_)|_test\.|\.(spec|test)\.", path)]
    lines = summary.splitlines()
    return all(any(re.search(r"(?<![\w-])" + re.escape(str(item["finding_id"])) + r"(?![\w-])", line)
                   and any(path in line for path in tests) for line in lines) for item in scenarios)


def _review_context(review):
    """Keep all current blockers. Do not silently drop a required change to fit a worker prompt."""
    findings = review["findings"]
    if len(json.dumps(findings).encode()) > 16384:
        findings = [{k: f[k] for k in ("finding_id", "file", "line", "summary", "blocking", "required_change", "acceptance_test")}
                    for f in findings if f["blocking"]]
    if len(json.dumps(findings).encode()) > 16384:
        raise ContextBuildError("active review findings exceed 16 KiB. Split this task before retrying")
    return {"candidate_sha": review["candidate_sha"], "findings": findings}


def _behavioral_command(command: Sequence[str]) -> bool:
    return suites.runner(command) is not None


def _org_key(value: Any) -> str:
    """Independence groups compare trimmed and case-folded: "Anthropic" and "anthropic" are one organisation."""

    return str(value).strip().casefold()


# A legacy-path provider result that needs a human (authentication, misconfiguration, a policy refusal, or an outcome the
# adapter could not confirm, such as a remote run that may still be going) is blocked, never retried automatically.
_NEEDS_HUMAN_FAILURE = "provider_unavailable"
_NOTE_TEXT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$")
REPOSITORY_CHECK_CAUSE_CHARS = 200
REPOSITORY_CHECK_GIT_ATTEMPTS = 3
REPOSITORY_CHECK_GIT_RETRY_SECONDS = 0.2


def _owner_allowed_same_family(selection: Mapping[str, Any] | None, normalized: Mapping[str, Any]) -> bool:
    """The one exception to reviewer independence: the owner's ``same_model_last_resort`` chose this reviewer, durably
    recorded before dispatch, and the result came from exactly that provider."""

    return (
        selection is not None
        and selection.get("recorded") is True
        and selection.get("independence") == SAME_FAMILY_LAST_RESORT
        and selection.get("provider") == normalized.get("provider")
    )


def _selection_evidence(selection: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: selection[key]
        for key in ("provider", "instance_id", "model", "independence", "independence_group", "slot", "execution_id")
        if key in selection
    }


def _failure_note(normalized: Mapping[str, Any]) -> str:
    """``:<adapter code>`` plus ``key=value`` detail for a BLOCKED reason, so ``orchidctl events`` says why a provider
    attempt needs a human (``provider_provider_failed:needs_human:t3_version_not_pinned server_version=0.1.15``).
    Only identifier-like values recorded in the execution result are used; anything else is left out."""

    code = normalized.get("failure_reason")
    if not isinstance(code, str) or not _NOTE_TEXT.fullmatch(code) or code == normalized.get("failure_kind"):
        return ""
    detail = normalized.get("failure_detail")
    facts = [
        f"{key}={value}"
        for key, value in (detail.items() if isinstance(detail, Mapping) else ())
        if isinstance(key, str) and isinstance(value, str) and _NOTE_TEXT.fullmatch(key) and _NOTE_TEXT.fullmatch(value)
    ]
    return ":" + " ".join([code, *facts])


@dataclass(frozen=True, kw_only=True)
class _StageToken(CancellationToken):
    """Cooperative control for a test process running between supervisor checkpoints."""
    check: Callable[[], bool]

    @property
    def cancelled(self):
        return super().cancelled or self.check()


class SupervisorCrash(RuntimeError):
    """Deterministic test hook that simulates termination after a durable stage."""


class SupervisorAlreadyRunning(RuntimeError):
    """Raised when a second writer tries to drive the same durable store."""


@dataclass(frozen=True)
class SupervisorOutcome:
    task_id: str
    state: str
    candidate_sha: str | None
    integrated_sha: str | None
    reason: str | None
    events: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _ConfiguredCallOutcome:
    normalized: dict[str, Any] | None
    worker_output: WorkerOutput | None
    artifact: dict[str, Any] | None
    exhausted: RouteExhaustedDecision | None = None
    uncertain: bool = False
    # Set when a standing policy covers the project, the call is outside it and no per-call grant exists.
    policy_blocked: str | None = None
    budget_stop: str | None = None


def _implementer_refusal(selector: Any, candidate: ImplementerCandidate, task: Mapping[str, Any], supervisor: Any = None) -> str | None:
    """Why ``candidate`` may not implement ``task`` whatever its availability (``None`` when it may): the selector's
    refusal (preflight, constraints, policy), or an API-billed candidate the policy does not allow to spend."""

    try:
        refusal = selector.refusal(candidate, task)
    except Exception:
        refusal = "selector_error"
    if refusal is None and candidate.billing_mode != "subscription":
        if (candidate.billing_mode == "api" and getattr(supervisor, "budget_guard", None) is not None
                and supervisor.gateway.approved_estimate(candidate.provider, supervisor.store, task["project_id"])):
            return None
        return "api_billing_needs_approval"  # a selector that forgot the policy check: never spend unasked
    if refusal and candidate.billing_mode != "subscription" and not str(refusal).startswith("api_billing"):
        return f"api_billing_needs_approval:{refusal}"
    return str(refusal) if refusal else None


class TruthSliceSupervisor:
    """Drive exactly one supplied ticket using only durable stage evidence."""

    def __init__(
        self,
        store: StateStore,
        repo_path: str | Path,
        artifact_root: str | Path,
        *,
        implementation_plan: Mapping[str, Any] | None = None,
        review_plan: Mapping[str, Any] | None = None,
        gateway: ProviderGateway | None = None,
        implementation_provider: str | None = None,
        review_provider: str | None = None,
        configured_execution: ConfiguredExecutionService | None = None,
        offline_candidate=None,
        context_max_bytes: int = 64 * 1024,
        context_provider=None,
        project_id: str | None = None,
        provider_timeout_seconds: float | None = None,
        crash_after_state: str | None = None,
        mirror_refresh: Callable[[], object] | None = None,
        budget_guard=None,
        scope_amendment_policy: ScopeAmendmentPolicy | None = None,
        scope_amendment_policy_source: Callable[[], ScopeAmendmentPolicy | None] | None = None,
        integration_mode: IntegrationMode | None = None,
        remote_run_prober=None,
        review_selector=None,
        review_enabled: Callable[[], bool] | None = None,
        dependency_cache_root: str | Path | None = None,
        implementation_selector=None,
    ) -> None:
        if configured_execution is not None and any(
            value is not None
            for value in (
                implementation_plan,
                review_plan,
                gateway,
                implementation_provider,
                review_provider,
                provider_timeout_seconds,
                review_selector,
                implementation_selector,
            )
        ):
            raise ValueError(
                "configured execution cannot be mixed with legacy plans, gateway, providers, or timeout"
            )
        if configured_execution is None and implementation_plan is None:
            raise ValueError("legacy supervisor construction requires an implementation plan")
        if configured_execution is not None and configured_execution.store is not store:
            raise ValueError("configured execution service must use the supervisor StateStore")
        self.store = store
        # When set, this supervisor serves exactly one project (its standing policy and ContextOS provider were
        # chosen for it): a ticket naming another project is refused before any state is written.
        self.project_id = project_id
        # For repo_url tasks: fetch the bare mirror and re-verify base_sha before each dispatch.
        self._mirror_refresh = mirror_refresh
        self.repo_path = Path(repo_path).resolve()
        self.artifact_root = Path(artifact_root).resolve()
        self.artifact_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Review reports go here, outside every worktree (``contracts.review_report``): one fresh private directory per
        # review dispatch, written only by Orchid's adapters and never named to a worker as a writable path.
        self.review_report_root = review_report_root(self.artifact_root)
        runtime_limits = (
            configured_execution.runtime_limits if configured_execution is not None else None
        )
        self.runner = LocalProcessRunner(
            self.artifact_root / "process-logs",
            cancellation_grace_seconds=(
                runtime_limits.cancellation_grace_seconds
                if runtime_limits is not None
                else 0.1
            ),
        )
        self.worktrees = WorktreeManager(self.repo_path)
        self.verifier = DeterministicVerifier(
            store,
            self.runner,
            context_provider=context_provider,
            dependency_cache_root=dependency_cache_root,
        )
        self.configured_execution = configured_execution
        self.integration_mode = None if integration_mode is None else IntegrationMode(integration_mode)
        self.integrator = DeterministicIntegrator(
            store,
            self.worktrees,
            self.runner,
            self.verifier,
            git_timeout_seconds=(
                runtime_limits.integration_git_timeout_seconds
                if runtime_limits is not None
                else 60
            ),
        )
        self.context_builder = ContextBuilder(
            max_bytes=(
                runtime_limits.context_max_bytes
                if runtime_limits is not None
                else context_max_bytes
            ),
            # Opt-in ContextOS retrieval (a ContextOSProvider, or None = exactly the pre-existing behaviour).
            provider=context_provider,
        )
        self.implementation_plan = dict(implementation_plan or {})
        self.review_plan = dict(review_plan or {"summary": "No blocking findings.", "findings": []})
        # Opt-in dollar budget (policy.BudgetGuard, built from the standing policy by orchidctl.service.build_supervisor).
        self.budget_guard = budget_guard
        # Opt-in scope amendments (policy.ScopeAmendmentPolicy from the standing policy; None = off, scope failures fail
        # exactly as before; docs/SCOPE_AMENDMENTS.md).
        self.scope_amendment_policy = scope_amendment_policy
        # When given, the policy is read through this on every decision instead of being fixed at construction (the
        # service passes a reader of the durable standing policy): an owner's approval is judged against the policy of the
        # moment it is committed, never against the one this process started with.
        self.scope_amendment_policy_source = scope_amendment_policy_source
        # Confirms a remote worker (T3 thread) of this task stopped before another worker may start (supervisor.remote_runs).
        self.remote_run_prober = remote_run_prober
        # Live provider availability. The clock is replaceable (``self.availability.clock``).
        self.availability = AvailabilityStore(store)
        if configured_execution is not None and configured_execution.availability_overlay is None:
            configured_execution.availability_overlay = (
                lambda base: build_live_availability_view(base, self.availability)
            )
        self.offline_candidate = offline_candidate
        self._owned_thread = None
        if offline_candidate is not None:
            if configured_execution is None:
                raise ValueError('offline candidate route requires configured execution')
            offline_candidate.attach(self)
        self.implementation_provider = implementation_provider or "mock-worker"
        self.review_provider = review_provider or "mock-reviewer"
        # Optional ranked reviewer chain (supervisor.review_fallback): when set, each review step picks the first ready
        # candidate and falls over on a provider limit instead of using ``review_provider`` alone.
        self.review_selector = review_selector
        self.review_enabled = review_enabled
        # Optional ranked implementers (supervisor.implementation_routing): when set, each attempt picks the best ready
        # candidate and, if the task may switch, continues on the next one from a checkpoint after a provider limit.
        self.implementation_selector = implementation_selector
        self.provider_timeout_seconds = provider_timeout_seconds or 30
        self.crash_after_state = crash_after_state
        self._crash_raised = False
        self._active_tokens: dict[str, CancellationToken] = {}
        # The report destination reserved for the current dispatch of each review execution (``review_report_path``).
        self._review_reports: dict[str, Path] = {}
        self._token_lock = threading.Lock()
        if configured_execution is None and gateway is None:
            child_environment = worker_environment() if self.integration_mode is IntegrationMode.PULL_REQUEST else None
            registry = ProviderRegistry()
            registry.register(
                self.implementation_provider,
                DeterministicMockProvider(
                    self.implementation_provider,
                    "mock-worker-org",
                    process_runner=self.runner,
                    child_environment=child_environment,
                ),
            )
            registry.register(
                self.review_provider,
                DeterministicMockProvider(
                    self.review_provider,
                    "mock-review-org",
                    process_runner=self.runner,
                    child_environment=child_environment,
                ),
            )
            gateway = ProviderGateway(registry)
        self.gateway = gateway

    def run(self, ticket: Mapping[str, Any]) -> SupervisorOutcome:
        """Create/load and advance one ticket until success or a safe stopping state."""

        lock_path = self.store.database_path.resolve().with_name(
            f"{self.store.database_path.name}.supervisor.lock"
        )
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        descriptor = os.open(lock_path, flags, 0o600)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise SupervisorAlreadyRunning(
                    f"another supervisor is already driving {self.store.database_path}"
                ) from exc
            try:
                self._owned_thread = threading.get_ident()
                return self._run_owned(ticket)
            except BudgetStop as stop:
                reason = self._block(ticket, evidence=[self._commit_evidence("base", ticket["base_sha"])], reason=str(stop))
                return self._outcome(str(ticket["task_id"]), reason=reason)
            except ClaimUnavailableError:
                if self.store.get_control_mode()['mode'] != 'STOPPED':
                    raise
                return self._outcome(str(ticket['task_id']), reason='STOP_ALL')
            except CandidateError as exc:
                if self.offline_candidate is None:
                    raise
                task = self.store.get_task(str(ticket['task_id']))
                if task['state'] == 'CANCELLED':
                    return self._outcome(str(ticket['task_id']), reason='STOP_ALL')
                reason = self._block(ticket, evidence=[self._commit_evidence('base', str(ticket['base_sha']))], reason=str(exc))
                return self._outcome(str(ticket['task_id']), reason=reason)
        finally:
            self._owned_thread = None
            os.close(descriptor)

    def _run_owned(self, ticket: Mapping[str, Any]) -> SupervisorOutcome:
        """Advance a ticket while holding the process-level single-writer lease."""

        task = contract_task = validate_task_contract(ticket)
        if Path(task["repo_path"]).resolve() != self.repo_path:
            raise ValueError("ticket repo_path does not match the supervisor repository")
        if self.project_id is not None and task["project_id"] != self.project_id:
            raise ValueError(
                f"ticket project_id {task['project_id']!r} does not match the project this supervisor is bound to"
            )
        self._create_or_load(task)
        pull_request = self._pull_request_mode(task["project_id"])
        self.verifier.child_environment = worker_environment() if pull_request else None

        while True:
            # Level-triggered cancel intake: the API only records a pending cancellation; applying or refusing
            # it (through the transition table) is the supervisor's job. Honoured even while paused.
            self.store.reconcile_cancellations(str(task["task_id"]))
            if self.store.get_task(str(task["task_id"]))["state"] == TaskState.CANCELLED.value:
                # Best effort: a cancelled task's remote worker (T3 thread) is interrupted too. Unconfirmed, its
                # checkout is kept by recovery until it is.
                confirm_remote_runs_stopped(self.store, str(task["task_id"]), self.remote_run_prober, stage="cancel")
            if not self._checkpoint():
                return self._outcome(str(task["task_id"]), reason="STOP_ALL")
            durable = self.store.get_task(str(task["task_id"]))
            if self.store.is_task_paused(str(task["task_id"])) and durable["state"] not in {
                TaskState.DONE.value, TaskState.CANCELLED.value
            }:
                # Per-task pause: stop at the stage boundary; durable state is untouched (docs/EXECUTION_API.md).
                return self._outcome(str(task["task_id"]), reason="task_paused")
            refuse = None
            if any(r["status"] == "pending" for r in self.store.list_retries(str(task["task_id"]))) and not (
                confirm_remote_runs_stopped(self.store, str(task["task_id"]), self.remote_run_prober, stage="retry")
            ):
                refuse = "a remote worker of this task (T3 thread) is not confirmed stopped; stop it, then retry"
            retries = self.store.reconcile_retries(
                str(task["task_id"]), resume_pull_request=pull_request, refuse_reason=refuse
            )
            if any(r["status"] == "applied" for r in retries):
                durable = self.store.get_task(str(task["task_id"]))
                self._after_transition(TaskState(durable["state"]))
            revision_blocked = self.store.get_task(str(task["task_id"]))["state"] in {
                TaskState.DONE.value, TaskState.BLOCKED.value, TaskState.ESCALATED.value
            } and any(
                r["status"] == "pending" for r in self.store.list_revisions(str(task["task_id"]))
            ) and not confirm_remote_runs_stopped(
                self.store, str(task["task_id"]), self.remote_run_prober, stage="revise"
            )
            # A revision waits (stays pending, its feedback unconsumed) while a remote worker of the task may still run.
            if not revision_blocked and self.store.begin_revision(str(task["task_id"])) is not None:
                # Level-triggered intake: a pending `revise` row becomes READY plus a new attempt.
                self._after_transition(TaskState.READY)
                durable = self.store.get_task(str(task["task_id"]))
            # Level-triggered intake: an owner's queued answer to a scope amendment becomes approved or denied, and the
            # task's effective owned_files are always the contract's plus what has been approved so far (durable).
            self._reconcile_amendments(contract_task)
            task = self._effective_task(contract_task)
            state = TaskState(durable["state"])
            if state is TaskState.REVIEW and self.review_enabled and not self.review_enabled():
                return self._outcome(str(task["task_id"]), reason="automatic_review_disabled")
            if state in {TaskState.READY, TaskState.RUNNING, TaskState.SELF_TEST, TaskState.RETRYABLE}:
                from supervisor.review_continuation import enforce_review_only
                enforce_review_only(self, task, role='implement')
            if self.budget_guard is not None and state in {TaskState.SELF_TEST, TaskState.INTEGRATION}:
                if remaining_seconds(durable, self.budget_guard.now()) == 0:
                    raise BudgetStop("budget_exhausted: wall clock expired since first attempt")
            if self.budget_guard is not None and state in {TaskState.READY, TaskState.RUNNING, TaskState.REVIEW}:
                if state is TaskState.REVIEW:
                    role = "review"
                else:
                    prior_attempts = len(durable["attempts"]) - (1 if state is TaskState.RUNNING else 0)
                    role = "revise" if prior_attempts > 0 else "implement"
                reason = self._block_for_budget(task, role, durable)
                if reason is not None:
                    return self._outcome(str(task["task_id"]), reason=reason)
            if state is TaskState.DRAFT:
                self._accept(task)
            elif state is TaskState.READY:
                if (not durable["attempts"] and self.store.get_artifact(f"ticket-{task['task_id']}") is None
                        and self._accept_checks(task) is None):
                    continue
                if problem := self._handoff_problem(task, durable):
                    self._block(task, evidence=[self._commit_evidence("base", task["base_sha"])], reason=problem)
                    continue
                self._dispatch_implementation(task, durable)
            elif state is TaskState.RUNNING:
                terminal = self._execute_implementation(task)
                if terminal:
                    return self._outcome(str(task["task_id"]), reason=terminal)
            elif state is TaskState.SELF_TEST:
                terminal = self._verify(task)
                if terminal:
                    return self._outcome(str(task["task_id"]), reason=terminal)
            elif state is TaskState.REVIEW:
                terminal = self._review(task)
                if terminal:
                    return self._outcome(str(task["task_id"]), reason=terminal)
            elif state is TaskState.INTEGRATION:
                terminal = self._integrate(task)
                if terminal and terminal != "done":
                    return self._outcome(str(task["task_id"]), reason=terminal)
            elif state in {
                TaskState.RETRYABLE,
                TaskState.BLOCKED,
                TaskState.ESCALATED,
                TaskState.CANCELLED,
                TaskState.PROVIDER_WAIT,
            }:
                return self._outcome(str(task["task_id"]), reason=durable["state_reason"])
            elif state is TaskState.DONE:
                return self._outcome(str(task["task_id"]), reason=None)
            else:  # pragma: no cover - every current enum is handled above.
                raise RuntimeError(f"unsupported supervisor state {state.value}")

    def pause(self, *, reason: str = "operator_pause") -> dict[str, Any]:
        """Prevent new stage advancement while retaining active durable state."""

        return self.store.set_control_mode("PAUSED", reason=reason)

    def resume(self, *, reason: str = "operator_resume") -> dict[str, Any]:
        """Allow a paused supervisor to continue from its durable stage."""

        return self.store.set_control_mode("RUNNING", reason=reason)

    def stop_all(self, *, reason: str = "operator_stop_all") -> dict[str, Any]:
        """Cancel live invocations and terminally stop every active task."""

        control = self.store.set_control_mode("STOPPED", reason=reason)
        with self._token_lock:
            tokens = tuple(self._active_tokens.values())
        for token in tokens:
            token.cancel()
        for task in self.store.list_tasks():
            state = TaskState(task["state"])
            if state in {TaskState.DONE, TaskState.CANCELLED}:
                continue
            try:
                self.store.transition_task(
                    task["id"],
                    TaskState.CANCELLED,
                    evidence=[self._commit_evidence("stop-all-base", task["base_sha"])],
                    reason=reason,
                    actor="operator",
                )
            except InvalidTransitionError:
                # A concurrent stage transition wins atomically; inspect and
                # cancel it on the next pass if it remains non-terminal.
                current = self.store.get_task(task["id"])
                if current["state"] not in {TaskState.DONE.value, TaskState.CANCELLED.value}:
                    self.store.transition_task(
                        task["id"],
                        TaskState.CANCELLED,
                        evidence=[self._commit_evidence("stop-all-base", task["base_sha"])],
                        reason=reason,
                        actor="operator",
                    )
        return control

    def _create_or_load(self, task: Mapping[str, Any]) -> None:
        try:
            project = self.store.get_project(str(task["project_id"]))
        except NotFoundError:
            project = self.store.create_project(
                str(task["project_id"]),
                str(self.repo_path),
                str(task["default_branch"]),
            )
        # The project is the repository (one per remote, its mirror); the branch belongs to the task. Two tasks of one
        # project may integrate into different branches, so only the path is the project's authority here: the
        # ticket's branch is checked against the task's own durable contract below.
        if Path(project["repo_path"]).resolve() != self.repo_path:
            raise ValueError("registered project does not match ticket repository authority")
        try:
            durable = self.store.get_task(str(task["task_id"]))
        except NotFoundError:
            self.store.create_task(
                str(task["task_id"]),
                str(task["project_id"]),
                str(task["objective"]),
                str(task["base_sha"]),
                contract=task,
                max_retries=int(task.get("max_retries", 1)),
            )
            durable = self.store.get_task(str(task["task_id"]))
        stored = durable["contract"]
        if "execution_api" in stored:
            # Submitted through the Execution API: the stored contract is the wire submission. The ticket must be
            # exactly its task contract plus server-supplied identity (orchidctl.loop.ticket_for builds it), with the
            # branch the submission named.
            expected = {
                **stored["execution_api"]["task"],
                "task_id": durable["id"],
                "project_id": durable["project_id"],
                "repo_path": str(self.repo_path),
                "default_branch": submission_branch(stored["execution_api"]["repo"]),
                "base_sha": durable["base_sha"],
                "max_retries": durable["max_retries"],
            }
            same = dict(task) == expected
        else:
            same = stored == dict(task)
        if not same or durable["base_sha"] != task["base_sha"]:
            raise ValueError("existing task contract differs from the supplied ticket")

    def _stage_token(self, task_id: str) -> CancellationToken:
        durable = self.store.get_task(task_id)
        if not durable["contract"].get("execution_api"):
            return CancellationToken()
        next_read = 0.0
        stopped = False
        guard = self.budget_guard

        def check():
            nonlocal next_read, stopped
            if guard is not None and remaining_seconds(durable, guard.now()) == 0:
                return True
            now = time.monotonic()
            if now >= next_read:
                stopped = self.store.cancel_pending(task_id)
                next_read = now + 0.25
            return stopped

        return _StageToken(check=check)

    def _stage_current(self, task_id: str) -> bool:
        """Check again at every publication boundary, including after a long test."""
        if self.store.cancel_pending(task_id):
            self.store.reconcile_cancellations(task_id)
        durable = self.store.get_task(task_id)
        if durable["state"] == TaskState.CANCELLED.value:
            return False
        if self.budget_guard is not None and remaining_seconds(durable, self.budget_guard.now()) == 0:
            raise BudgetStop("budget_exhausted: wall clock expired since first attempt")
        return True

    def _admit_provider(self, task_id, role, invocation, billing, token, provider=None):
        if self.budget_guard is None:
            if billing == "api":
                raise BudgetStop("budget_exhausted: metered T3 routes require budget accounting")
            return None
        durable = self.store.get_task(task_id)
        estimate = None
        if billing == "api" and provider:
            estimate = self.gateway.approved_estimate(provider, self.store, durable["project_id"])
        denied = self.budget_guard.reserve(durable, role, invocation, billing_mode=billing, approved_estimate=estimate)
        if denied:
            raise BudgetStop(denied.reason)
        remaining = remaining_seconds(durable, self.budget_guard.now())
        if remaining is None:
            return None
        if remaining <= 0:
            raise BudgetStop("budget_exhausted: wall clock expired since first attempt")
        timer = threading.Timer(remaining, token.cancel)
        timer.daemon = True
        timer.start()
        return timer

    def _block_for_budget(
        self, task: Mapping[str, Any], role: str, durable: Mapping[str, Any] | None = None
    ) -> str | None:
        if self.budget_guard is None:
            return None
        if durable is None:
            durable = self.store.get_task(str(task["task_id"]))
        verdict = self.budget_guard.check(durable, role, billing_mode="precheck")
        if verdict is None:
            return None
        return self._block(
            task, evidence=[self._commit_evidence("base", str(task["base_sha"]))], reason=verdict.reason
        )

    @staticmethod
    def _validate_repository(task: Mapping[str, Any]) -> None:
        for remaining in reversed(range(REPOSITORY_CHECK_GIT_ATTEMPTS)):
            try:
                validate_task_repository(task)
                return
            except ContractValidationError as error:
                if not remaining or not str(error).startswith("git "):
                    raise
                time.sleep(REPOSITORY_CHECK_GIT_RETRY_SECONDS)

    def _accept_checks(self, task: Mapping[str, Any]) -> str | None:
        """The accept step's checks: repository, ticket, the ``high_risk`` gate. Returns the ticket's sha256, or
        ``None`` when the task was BLOCKED (``repository_check_failed: <cause>`` or ``HIGH_RISK_BLOCK_REASON``)."""

        task_id = str(task["task_id"])
        try:
            self._validate_repository(task)
        except ContractValidationError as error:
            cause = " ".join(str(error).split())[:REPOSITORY_CHECK_CAUSE_CHARS] or type(error).__name__
            self._block(
                task,
                evidence=[self._commit_evidence("base", str(task["base_sha"]))],
                reason=f"{REPOSITORY_CHECK_FAILED}: {cause}",
            )
            return None
        ticket_path, ticket_hash = self._write_json_immutable(
            self._task_artifacts(task_id) / "ticket.json", task
        )
        self.store.record_artifact(
            artifact_id=f"ticket-{task_id}",
            task_id=task_id,
            kind="task_contract",
            stage="accept",
            git_sha=str(task["base_sha"]),
            sha256=ticket_hash,
            path=str(ticket_path),
            payload={"risk": task["risk"]},
        )
        if task["risk"] != "ordinary":
            self.store.transition_task(
                task_id,
                TaskState.BLOCKED,
                evidence=[self._file_evidence("ticket", ticket_path, ticket_hash, kind="diff")],
                reason=HIGH_RISK_BLOCK_REASON,
            )
            self._after_transition(TaskState.BLOCKED)
            return None
        return ticket_hash

    def _accept(self, task: Mapping[str, Any]) -> None:
        task_id = str(task["task_id"])
        ticket_hash = self._accept_checks(task)
        if ticket_hash is None:
            return
        action = self._plan_action(
            task_id,
            kind="ACCEPT_TASK",
            from_state="DRAFT",
            to_state="READY",
            input_key=str(task["base_sha"]),
            reason_code="ticket_validated",
            evidence=[self._commit_evidence("base", str(task["base_sha"]))],
        )
        self.store.transition_task(
            task_id,
            TaskState.READY,
            evidence=[self._commit_evidence("base", str(task["base_sha"]))],
        )
        self.store.finish_action(action["idempotency_key"], details={"ticket_sha256": ticket_hash})
        self._after_transition(TaskState.READY)

    def _dispatch_implementation(
        self, task: Mapping[str, Any], durable: Mapping[str, Any]
    ) -> None:
        from supervisor.review_continuation import enforce_review_only
        enforce_review_only(self, task, role='implement')
        task_id = str(task["task_id"])
        attempt_number = len(durable["attempts"]) + 1
        execution_id = self._implementation_execution_id(task_id, attempt_number)
        action = self._plan_action(
            task_id,
            kind="DISPATCH_IMPLEMENTER",
            from_state="READY",
            to_state="RUNNING",
            input_key=f"{task['base_sha']}:{attempt_number}",
            reason_code="ticket_ready",
            evidence=[self._commit_evidence("base", str(task["base_sha"]))],
            details={"execution_id": execution_id, "attempt": attempt_number},
        )
        claim = self.store.claim_task(task_id, execution_id)
        self._ensure_implementation_dispatch(task, claim["claim"])
        self.store.finish_action(
            action["idempotency_key"],
            details={
                "execution_id": execution_id,
                "attempt_id": claim["claim"]["attempt_id"],
            },
        )
        self._after_transition(TaskState.RUNNING)

    def _ensure_implementation_dispatch(
        self, task: Mapping[str, Any], claim: Mapping[str, Any]
    ) -> tuple[str, Path, dict[str, Any]]:
        task_id = str(task["task_id"])
        attempt_number = int(claim["attempt_number"])
        execution_id = self._implementation_execution_id(task_id, attempt_number)
        role = "implement" if attempt_number == 1 else "revise"
        if self._mirror_refresh is not None:
            self._mirror_refresh()
        reviews = self.store.list_reviews(task_id) if role == "revise" else []
        previous = self.store.get_worktree(execution_id)
        start = previous["base_sha"] if previous else str(task["base_sha"])
        if not previous and reviews and reviews[-1]["verdict"] == "CHANGES_REQUESTED" and self.offline_candidate is None:
            # Only an independently reviewed commit that already passed our own gate may seed a revision.
            candidate = reviews[-1]["candidate_sha"]
            proof = next((a for a in self.store.list_artifacts(task_id)
                          if a["kind"] == "test_result" and a["stage"] == "candidate"
                          and a["git_sha"] == candidate and a["payload"].get("passed") is True), None)
            if proof is None or self._git(self.repo_path, "merge-base", task["base_sha"], candidate).strip() != task["base_sha"]:
                raise ContextBuildError("reviewed candidate lacks a verified base")
            start = candidate
        record = self.worktrees.create_execution_worktree(
            task_id=task_id,
            execution_id=execution_id,
            role=role,
            base_sha=start,
        )
        self.store.record_worktree(
            execution_id=execution_id,
            task_id=task_id,
            role=role,
            branch=record.branch,
            path=str(record.path),
            base_sha=record.base_sha,
        )
        extra: dict[str, Any] = (
            {"mock_plan": self.implementation_plan} if self.configured_execution is None else {}
        )
        if attempt_number > 1:
            previous_id = self._implementation_execution_id(task_id, attempt_number - 1)
            failed = self.store.get_artifact(f"verification-{previous_id}")
            if failed and failed["payload"].get("passed") is False:
                extra["failed_verification"] = {
                    "candidate_sha": failed["git_sha"],
                    "checks": failed["payload"].get("failed_checks", [])[:12],
                    "commit_errors": failed["payload"].get("commit_errors", []),
                    "tests": failed["payload"].get("failed_tests", [])[:12],
                    "changed_files": failed["payload"].get("changed_files", [])[:12],
                }
        if reviews and reviews[-1]["verdict"] == "CHANGES_REQUESTED":
            review = reviews[-1]
            extra["prior_review"] = _review_context(review)
            extra["review_history"] = [
                {"candidate_sha": r["candidate_sha"], "findings": [
                    {k: f[k] for k in ("file", "line", "summary", "blocking", "required_change", "acceptance_test")}
                    for f in r["findings"][:4]]}
                for r in reviews[-3:-1] if r["verdict"] == "CHANGES_REQUESTED"
            ]
            while len(json.dumps(extra["review_history"]).encode()) > 8192:
                extra["review_history"].pop(0)
        revision = next(
            (r for r in self.store.list_revisions(task_id) if r["attempt_number"] == attempt_number), None
        )
        if revision is not None:
            extra["operator_feedback"] = wrap_operator_feedback(revision)
        amendments = self.store.list_scope_amendments(task_id)
        enabled = self._scope_policy() is not None
        if amendments or enabled:
            # With the feature on, the packet always says so (the worker prompt keys off it); off, nothing changes.
            extra["scope_amendments"] = scope_amendment_context(amendments, enabled=enabled)
        context_target = self._task_artifacts(task_id) / execution_id / "context.json"
        recorded = self.store.get_artifact(f"context-{execution_id}")
        reuse = False
        provider = self.context_builder.provider
        if recorded is not None and context_target.exists():
            # Recovery re-runs dispatch with the same execution id. Reuse the packet when its bytes are exactly the
            # recorded ones (a swapped file must never be adopted, and a different ContextOS answer must not change
            # what the worker already saw). This holds whether or not the provider is still enabled: disabling it
            # after dispatch must not strand the task, it only stops affecting new dispatches.
            intact = (
                not context_target.is_symlink()
                and hashlib.sha256(context_target.read_bytes()).hexdigest() == recorded["sha256"]
            )
            if intact:
                reuse = True
            elif provider is not None:
                raise ContextBuildError(
                    f"context artifact {context_target} does not match its recorded hash; refusing to reuse it"
                )
        elif provider is not None and recorded is None and (context_target.exists() or context_target.is_symlink()):
            context_target.unlink()  # unrecorded: never authoritative, so rebuild it from scratch
        if reuse:
            packet = json.loads(context_target.read_text(encoding="utf-8"))
            if provider is None and "contextos" in packet:
                # Visible, not silent: the policy was disabled after this packet was built; it is reused as recorded.
                self.store.append_event_once(
                    task_id=task_id,
                    event_type="context_provider_disabled",
                    dedup_key=execution_id,
                    details={"execution_id": execution_id,
                             "reason": "context provider disabled after dispatch; recorded context reused"},
                    evidence=[self._commit_evidence("base", str(task["base_sha"]))],
                )
        else:
            # The worker must see the same exact policy opt-in as the verifier. Keep the
            # immutable ticket and recovery packets unchanged. Approval still runs per call.
            checks = self._verification_task(task)["required_tests"]
            supplemental = checks[len(task["required_tests"]):]
            if supplemental:
                extra["supplemental_tests"] = supplemental
            packet = self.context_builder.build(
                task,
                manifest_id=f"ctx-{execution_id}",
                extra=extra,
                role="implement",
            )
        context_path, context_hash = self.context_builder.write(packet, context_target)
        if recorded is not None and self.context_builder.provider is not None and recorded["sha256"] != context_hash:
            raise ContextBuildError("rebuilt context differs from the recorded one the worker already saw")
        self.store.record_artifact(
            artifact_id=f"context-{execution_id}",
            task_id=task_id,
            kind="context_manifest",
            stage="implementation",
            sha256=context_hash,
            path=str(context_path),
            payload={
                "manifest": packet["context_manifest"],
                "context_bytes": packet["context_bytes"],
            },
        )
        if "contextos" in packet:
            # Explicit, durable record of what the ContextOS provider did (ok, or why it gave no context).
            diagnostic = packet["contextos"]
            self.store.record_artifact(
                artifact_id=f"context-provider-{execution_id}",
                task_id=task_id,
                kind="context_provider",
                stage="implementation",
                sha256=hashlib.sha256(
                    json.dumps(diagnostic, sort_keys=True, separators=(",", ":")).encode("utf-8")
                ).hexdigest(),
                payload=diagnostic,
            )
        return execution_id, context_path, packet

    def _execute_implementation(self, task: Mapping[str, Any]) -> str | None:
        task_id = str(task["task_id"])
        durable = self.store.get_task(task_id)
        attempt = durable["attempts"][-1]
        execution_id, context_path, packet = self._ensure_implementation_dispatch(task, attempt)
        dispatch_key = self._action_key(
            task_id,
            "DISPATCH_IMPLEMENTER",
            f"{task['base_sha']}:{attempt['attempt_number']}",
        )
        actions = {action["idempotency_key"]: action for action in self.store.list_actions(task_id)}
        if dispatch_key not in actions:
            self._plan_action(
                task_id,
                kind="DISPATCH_IMPLEMENTER",
                from_state="READY",
                to_state="RUNNING",
                input_key=f"{task['base_sha']}:{attempt['attempt_number']}",
                reason_code="restart_reconciliation",
                evidence=[self._commit_evidence("base", str(task["base_sha"]))],
                details={"execution_id": execution_id, "attempt": attempt["attempt_number"]},
            )
        self.store.finish_action(dispatch_key, details={"reconciled": True})
        worktree = Path(self.store.get_worktree(execution_id)["path"])
        role = "implement" if attempt["attempt_number"] == 1 else "revise"
        if self.configured_execution is not None:
            configured = self._invoke_configured_or_recover(
                task,
                attempt_id=attempt["id"],
                execution_id=execution_id,
                role=role,
                attempt=int(attempt["attempt_number"]),
                branch=self.store.get_worktree(execution_id)["branch"],
                worktree=worktree,
                input_sha=str(self.store.get_worktree(execution_id)["base_sha"]),
                candidate_sha=None,
                context_path=context_path,
                packet=packet,
                contributors=(),
            )
            if configured.budget_stop is not None:
                return configured.budget_stop
            if configured.policy_blocked is not None:
                assert configured.artifact is not None
                return self._block(
                    task, evidence=[self._artifact_evidence(configured.artifact, "execution_result")],
                    reason=configured.policy_blocked,
                )
            if configured.exhausted is not None:
                return self._handle_route_exhaustion(task, configured.exhausted)
            if configured.uncertain:
                assert configured.artifact is not None
                return self._handle_uncertain_invocation(task, configured.artifact)
            assert configured.normalized is not None and configured.artifact is not None
            normalized, worker_output, artifact = (
                configured.normalized,
                configured.worker_output,
                configured.artifact,
            )
        elif self.implementation_selector is not None:
            chained = self._invoke_implementation_chain(
                task, attempt, execution_id, worktree, self.store.get_worktree(execution_id)["branch"],
                context_path, packet, role,
            )
            if isinstance(chained, str):
                return chained
            normalized, worker_output, artifact = chained
        else:
            request = self._provider_request(
                task,
                execution_id=execution_id,
                role=role,
                attempt=int(attempt["attempt_number"]),
                branch=self.store.get_worktree(execution_id)["branch"],
                worktree=worktree,
                input_sha=str(self.store.get_worktree(execution_id)["base_sha"]),
                candidate_sha=None,
                context_path=context_path,
                packet=packet,
                provider=self.implementation_provider,
            )
            normalized, worker_output, artifact = self._invoke_or_recover(
                task,
                attempt_id=attempt["id"],
                request=request,
            )
        if self.store.get_task(task_id)["state"] == TaskState.CANCELLED.value:
            return "STOP_ALL"
        if normalized["status"] != "succeeded" or worker_output is None:
            parked = self._park_for_provider_limit(task, normalized, artifact)
            if parked is not None:
                return parked
            if self.configured_execution is not None:
                return self._block(
                    task,
                    evidence=[self._artifact_evidence(artifact, "execution_result")],
                    reason=f"configured_provider_{normalized['status']}{_failure_note(normalized)}",
                )
            if normalized.get("failure_kind") == _NEEDS_HUMAN_FAILURE:
                return self._block(
                    task,
                    evidence=[self._artifact_evidence(artifact, "execution_result")],
                    reason=f"provider_{normalized['status']}:needs_human{_failure_note(normalized)}",
                )
            return self._retry_or_block(
                task,
                evidence=[self._artifact_evidence(artifact, "execution_result")],
                reason=f"provider_{normalized['status']}",
                block_note=_failure_note(normalized),
            )
        candidate_sha = str(worker_output.head_sha)
        action = self._plan_action(
            task_id,
            kind="RUN_VERIFICATION",
            from_state="RUNNING",
            to_state="SELF_TEST",
            input_key=candidate_sha,
            reason_code="candidate_reported",
            candidate_sha=candidate_sha,
            evidence=[
                self._artifact_evidence(artifact, "execution_result"),
                self._commit_evidence("candidate", candidate_sha),
            ],
        )
        transitioned = self.store.transition_task(
            task_id,
            TaskState.SELF_TEST,
            evidence=[
                self._artifact_evidence(artifact, "execution_result"),
                self._commit_evidence("candidate", candidate_sha),
            ],
            unless_stopped=True,
        )
        if transitioned["state"] != TaskState.SELF_TEST.value:
            return "STOP_ALL"
        self._after_transition(TaskState.SELF_TEST)
        # RUN_VERIFICATION remains planned until deterministic tests finish.
        assert action["status"] in {"planned", "applied"}
        return None

    def _verify(self, task: Mapping[str, Any]) -> str | None:
        task_id = str(task["task_id"])
        implementation = self._latest_execution(task_id, roles={"implement", "revise"})
        snapshot = implementation["metadata"].get("configuration_snapshot")
        execution_id = (
            str(snapshot["execution_id"])
            if isinstance(snapshot, Mapping)
            else self._attempt_execution_id(task_id, str(implementation["external_id"]).removeprefix("invoke-"))
        )
        worktree_record = self.store.get_worktree(execution_id)
        if worktree_record is None:
            raise RuntimeError("candidate worktree record is missing")
        task = self._verification_task(task)
        blocked = self._policy_gate_tests(task, execution_id)
        if blocked is not None:
            return blocked
        report_path = Path(implementation["metadata"]["worker_report_path"])
        worker_output = validate_worker_output(json.loads(report_path.read_text(encoding="utf-8")))
        stopped = self._scope_amendment_gate(
            task, execution_id=execution_id, worktree=Path(worktree_record["path"]), worker_output=worker_output
        )
        if stopped is not None:
            return stopped
        task = self._effective_task(task)  # an approved amendment widens owned_files for this very verification
        token = self._stage_token(task_id)
        self._register_token(execution_id, token)
        try:
            result = self.verifier.verify_candidate(
                task,
                execution_id=execution_id,
                worktree=Path(worktree_record["path"]),
                revision_base=worktree_record["base_sha"],
                worker_output=worker_output,
                cancellation=token,
                **(
                    {"execution_ids": slots, "report_execution_id": self._settling_slot(implementation, slots)}
                    if (slots := self._reroute_slot_ids(task_id, execution_id)) else {}
                ),
            )
        finally:
            self._unregister_token(execution_id)
        if not self._stage_current(task_id):
            return "STOP_ALL"
        submission = (self.store.get_task(task_id)["contract"].get("execution_api") or {})
        summary = None
        if submission.get("publication") in {"pull_request", "none"} and result.tests:
            summary = suites.gate(task["required_tests"], result.tests)
            result = _replace(result, passed=result.passed and summary["passed"], checks=(*result.checks, summary))
        verification_path, verification_hash = self.verifier.write_result(
            result,
            self._task_artifacts(task_id) / execution_id / "verification.json",
        )
        commit_errors = sorted({field for check in result.checks if check["name"] == "required_commits"
                                for commit in check["details"] for field in ("subject_ok", "trailers_ok") if not commit[field]})
        artifact = self.store.record_artifact(
            artifact_id=f"verification-{execution_id}",
            task_id=task_id,
            kind="test_result",
            stage="candidate",
            git_sha=result.candidate_sha,
            sha256=verification_hash,
            path=str(verification_path),
            payload={"passed": result.passed, "changed_files": list(result.changed_files),
                     **({"suite_summary": summary["details"]} if summary else {}),
                     "commit_errors": commit_errors,
                     "failed_checks": [c["name"] for c in result.checks if not c["passed"]],
                     "failed_tests": [t["test_id"] for t in result.tests if t["status"] != "succeeded"]},
        )
        # The action planned for this candidate is keyed by the commit the worker *reported*. The verifier judges the
        # commit it observes, which differs when the worktree moved after the report: that candidate fails the report
        # check below, but must finish the action that exists, never one for a commit nothing planned.
        verification_key = self._action_key(task_id, "RUN_VERIFICATION", str(worker_output.head_sha))
        if result.passed:
            self.store.finish_action(
                verification_key,
                details={"verification_artifact_id": artifact["id"]},
            )
            if self.review_enabled and not self.review_enabled():
                held = self.store.transition_task(
                    task_id, TaskState.REVIEW, reason="automatic_review_disabled",
                    evidence=[self._artifact_evidence(artifact, "test_result"),
                              self._commit_evidence("candidate", result.candidate_sha)],
                    unless_stopped=True,
                )
                if held["state"] == TaskState.REVIEW.value:
                    self._after_transition(TaskState.REVIEW)
                return None
            self._prepare_review(task, result.to_dict(), artifact)
            return None
        self.store.finish_action(
            verification_key,
            status="failed",
            details={"verification_artifact_id": artifact["id"]},
        )
        action = self._plan_action(
            task_id,
            kind="REQUEST_REVISION",
            from_state="SELF_TEST",
            to_state="RETRYABLE",
            input_key=result.candidate_sha,
            reason_code="deterministic_verification_failed",
            candidate_sha=result.candidate_sha,
            evidence=[self._artifact_evidence(artifact, "test_result")],
        )
        failed = artifact["payload"]["failed_checks"]
        tests = artifact["payload"]["failed_tests"]
        evidence = [self._artifact_evidence(artifact, "test_result")]
        durable = self.store.get_task(task_id)
        remaining = durable["max_retries"] - durable["retry_count"]
        note = ": " + ", ".join([*failed, *commit_errors, *tests])[:200] if failed or tests else ""
        metadata = failed and set(failed) <= {"required_commits", "worker_report"}
        if metadata and remaining == 1 and durable["max_retries"] > 1:
            outcome = self._block(task, evidence=evidence, reason="report_repair_limit" + note
                                  + ". Review retry reserved. Correct the commit or report before resuming.")
        else:
            outcome = self._retry_or_block(task, evidence=evidence,
                                           reason="deterministic_verification_failed", block_note=note)
        self.store.finish_action(action["idempotency_key"], details={"outcome": outcome})
        return outcome

    def _scope_policy(self) -> ScopeAmendmentPolicy | None:
        """The scope-amendment policy in force *now* (``None``: the feature is off)."""

        if self.scope_amendment_policy_source is not None:
            return self.scope_amendment_policy_source()
        return self.scope_amendment_policy

    def _effective_task(self, task: Mapping[str, Any]) -> Mapping[str, Any]:
        """The contract's task with its ``owned_files`` widened by every approved scope amendment (durable, idempotent).
        The stored contract itself never changes."""

        paths = self.store.approved_amendment_paths(str(task["task_id"]))
        if not paths:
            return task
        return {**task, "owned_files": widen_owned_files(task["owned_files"], paths)}

    def _reconcile_amendments(self, task: Mapping[str, Any]) -> None:
        """Apply the owner's queued answers to scope amendments, re-checking at the moment of commitment (the answer may
        be old). The checks run *inside* the store's write transaction (``reconcile_scope_amendments``), on the row being
        approved: the feature must still be on, the task still waiting in ``SELF_TEST``, the *current* standing policy
        (read fresh, not the one this supervisor was built with) must still not deny the paths, caps included, and the
        candidate the amendment was bound to must still be the worktree's commit. A failed re-check denies the amendment
        (``decided_by: policy``) instead of widening scope; an unanswered amendment whose candidate moved is denied too."""

        task_id = str(task["task_id"])

        def veto(row: Mapping[str, Any], earlier: Sequence[Mapping[str, Any]]) -> str | None:
            try:
                policy = self._scope_policy()
            except Exception:  # a policy that cannot be read is never an approval
                return "void:scope_policy_unreadable"
            if policy is None:
                return "void:scope_amendment_disabled"
            approved = [path for a in earlier if a["status"] == "approved" for path in a["paths"]]
            decision = decide_scope_amendment(
                policy, {**task, "owned_files": widen_owned_files(task["owned_files"], approved)},
                list(row["paths"]), amendments_so_far=len(earlier), approved_paths_so_far=len(set(approved)),
            )
            return str(decision.rule or decision.reason) if decision.outcome == "denied" else None

        def stale(row: Mapping[str, Any]) -> str | None:
            return candidate_problem(self.store, row)

        self.store.reconcile_scope_amendments(task_id, veto=veto, stale=stale)

    def _scope_amendment_gate(
        self, task: Mapping[str, Any], *, execution_id: str, worktree: Path, worker_output: WorkerOutput
    ) -> str | None:
        """Scope amendments (docs/SCOPE_AMENDMENTS.md), decided before the candidate's gates run.

        ``None``: carry on and verify (nothing to amend, the feature is off, or the amendment is approved and the task's
        effective ``owned_files`` now cover it). A string: stop this run with that reason, the amendment waits for the
        owner (task stays ``SELF_TEST``) or was denied (task ``BLOCKED``). Every step is durable and idempotent, so a
        restart between any two of them resumes from the amendment row.

        The amendment is bound to the candidate: the paths come from the diff of the *reported* ``head_sha`` against the
        base, and only while the worktree's ``HEAD`` is that same commit. A worktree that drifted after the worker
        finished records nothing here: verification then fails the report against the observed commit.
        """

        task_id = str(task["task_id"])
        candidate = worker_output.head_sha
        amendment = self.store.get_scope_amendment(task_id, execution_id)
        if amendment is None:
            policy = self._scope_policy()
            if policy is None or not candidate:
                return None
            if self.verifier._git(worktree, "rev-parse", "HEAD").strip() != candidate:
                return None  # drift: the verifier fails the worker report; nothing is recorded for a different commit
            owned = list(task["owned_files"])
            outside = [
                path for path in self.verifier.changed_files(worktree, str(task["base_sha"]), candidate)
                if not path_matches(path, owned)
            ]
            asked = worker_output.scope_amendment
            patterns = list(asked["paths"]) if asked else []
            matched = [path for path in outside if path_matches(path, patterns)]
            unmatched = [pattern for pattern in patterns if not any(path_matches(path, [pattern]) for path in outside)]
            requested = list(outside) if policy.implicit_requests else matched
            if not requested:
                return None  # nothing to amend (or implicit requests are off): the scope check judges the candidate
            def judge(current: ScopeAmendmentPolicy, earlier: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
                approved = {path for row in earlier if row["status"] == "approved" for path in row["paths"]}
                decided = decide_scope_amendment(
                    current, task, requested, amendments_so_far=len(earlier), approved_paths_so_far=len(approved),
                )
                owner = decided.outcome == "owner"
                return {"outcome": "pending" if owner else decided.outcome, "decided_by": None if owner else "policy",
                        "rule": decided.rule, "decision_reason": decided.reason, "path_decisions": decided.per_path()}

            def recheck(earlier: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
                # Runs inside the write transaction that records the amendment: the policy may have been tightened or
                # switched off since the decision below, and an auto-approval must not land under the old one.
                try:
                    current = self._scope_policy()
                except Exception:  # a policy that cannot be read is never an approval
                    current, rule = None, "void:scope_policy_unreadable"
                else:
                    rule = "void:scope_amendment_disabled"
                if current is None:
                    return {"outcome": "denied", "decided_by": "policy", "rule": rule,
                            "decision_reason": "the scope amendment policy changed before the decision was recorded",
                            "path_decisions": {}}
                return judge(current, earlier)

            decision = decide_scope_amendment(
                policy, task, requested, amendments_so_far=len(self.store.list_scope_amendments(task_id)),
                approved_paths_so_far=len(self.store.approved_amendment_paths(task_id)),
            )
            amendment, _ = self.store.create_scope_amendment(
                task_id, execution_id=execution_id, candidate_sha=candidate,
                source="explicit" if matched else "implicit", paths=requested, unmatched=unmatched,
                reason=asked["reason"] if asked else "the candidate edits files outside owned_files",
                outcome="pending" if decision.outcome == "owner" else decision.outcome,
                decided_by=None if decision.outcome == "owner" else "policy", rule=decision.rule,
                decision_reason=decision.reason, path_decisions=decision.per_path(), recheck=recheck,
            )
            if amendment is None:
                # The task left SELF_TEST while the gate decided (stop_all, an operator): nothing was recorded, and
                # this pass stops here; the next one reads the task's new state.
                return "scope_amendment_gate_closed"
        if amendment["status"] == "pending":
            # An answer may have been queued after this pass began; apply it now rather than waiting for the next one.
            self._reconcile_amendments(task)
            amendment = self.store.get_scope_amendment(task_id, execution_id) or amendment
        if amendment["status"] == "pending":
            return "scope_amendment_pending"
        if amendment["status"] == "approved":
            return None
        shown = ", ".join(amendment["paths"][:5]) + (f" (+{len(amendment['paths']) - 5} more)" if len(amendment["paths"]) > 5 else "")
        by = "owner" if amendment["decided_by"] == "operator" else f"policy {amendment['decision_rule']}"
        self.store.finish_action(
            self._action_key(task_id, "RUN_VERIFICATION", str(worker_output.head_sha)), status="failed",
            details={"scope_amendment_id": amendment["id"], "outcome": "denied"},
        )
        return self._block(
            task, evidence=[self._commit_evidence("candidate", str(worker_output.head_sha))],
            reason=f"scope_amendment_denied: {shown} ({by})",
        )

    def _verification_task(self, task):
        """Supplement format-only Go tickets when the project explicitly authorizes the full suite."""
        tests = task["required_tests"]
        if not any(t["command"][0] == "gofmt" for t in tests):
            return task
        policy = self.verifier._project_policy(task)
        if not policy or GO_SUITE not in policy.policy.test_commands:
            return task
        if any(t["required"] and tuple(t["command"]) == GO_SUITE for t in tests):
            return task
        name = "orchid-go-suite"
        while any(t["test_id"] == name for t in tests):
            name += "-required"
        return {**task, "required_tests": [*tests, {"test_id": name, "required": True,
                "command": list(GO_SUITE), "timeout_seconds": min(600, policy.policy.max_runtime_seconds)}]}

    def _policy_gate_tests(self, task: Mapping[str, Any], execution_id: str) -> str | None:
        """With a standing policy, every required test command must be one the policy lists.

        There is no per-call grant for test commands, so one outside the policy blocks the task until the
        policy is changed (``orchidctl policy set``) and the task is unblocked. No policy: unchanged."""

        task_id = str(task["task_id"])
        for test in task["required_tests"]:
            request = policy_gate.ActionRequest(
                kind="test_command", command=tuple(test["command"]), runtime_seconds=test.get("timeout_seconds"),
            )
            result = policy_gate.authorize(self.store, str(task["project_id"]), request)
            if not result.needs_artifact:
                return None
            artifact = policy_gate.record_authorization(
                self.store, task_id=task_id, artifact_id=f"policy-authorization-{execution_id}-{test['test_id']}-{(result.policy_sha256 or '')[:12]}",
                stage="verification", result=result,
                subject={"kind": "test_command", "test_id": test["test_id"], "command": list(test["command"])},
            )
            if not result.permitted:
                return self._block(
                    task, evidence=[self._artifact_evidence(artifact, "execution_result")],
                    reason="policy_grant_required:" + ",".join(result.decision.reasons),
                )
        return None

    def _review_execution_id(self, task_id):
        continuation = self.store.review_continuation(task_id)
        if continuation is not None:
            if continuation['status'] != 'applied':
                raise CandidateError('review_continuation_not_applied')
            return continuation['details']['review_execution_id']
        return f"review-{task_id}-{len(self.store.get_task(task_id)['attempts'])}"

    def _prepare_review(
        self,
        task: Mapping[str, Any],
        verification: Mapping[str, Any],
        verification_artifact: Mapping[str, Any],
    ) -> None:
        task_id = str(task["task_id"])
        candidate_sha = str(verification["candidate_sha"])
        attempt_number = len(self.store.get_task(task_id)["attempts"])
        execution_id = self._review_execution_id(task_id)
        record = self.worktrees.create_execution_worktree(
            task_id=task_id,
            execution_id=execution_id,
            role="review",
            base_sha=candidate_sha,
        )
        # The checkout's one writable place (never the review report's: that is outside the checkout). A repository
        # entry already at ``.orchid`` (a file, or a symlink to anywhere) is left alone and never followed.
        if not os.path.lexists(record.path / ".orchid"):
            (record.path / ".orchid").mkdir(mode=0o700)
        diff_text = self._git(
            self.repo_path, "diff", "--binary", "--ignore-submodules=none", str(task["base_sha"]), candidate_sha
        )
        review_dir = self._task_artifacts(task_id) / execution_id
        diff_path, diff_hash = self._write_bytes_immutable(
            review_dir / "candidate.patch", diff_text.encode("utf-8")
        )
        review_request = {
            "contract_version": "1",
            "review_execution_id": execution_id,
            "task": dict(task),
            "candidate_sha": candidate_sha,
            "diff": {"path": str(diff_path), "sha256": diff_hash},
            "verification": verification,
        }
        # Give the independent reviewer the counterexamples, not the previous verdict,
        # worker narrative or proposed fix. Bind them to the actual revision parent.
        implementation = self.store.get_worktree(self._implementation_execution_id(task_id, attempt_number))
        if implementation and implementation["base_sha"] != task["base_sha"]:
            prior = next((r for r in reversed(self.store.list_reviews(task_id))
                          if r["candidate_sha"] == implementation["base_sha"]
                          and r["verdict"] == "CHANGES_REQUESTED"), None)
            if prior:
                review_request["regression_scenarios"] = [
                    {"finding_id": f["finding_id"], "acceptance_test": f["acceptance_test"]}
                    for f in prior["findings"] if f["blocking"]
                ]
        request_path, request_hash = self._write_json_immutable(
            review_dir / "review-request.json", review_request
        )
        review_packet = {
            "contract_version": "1",
            "task": dict(task),
            "review_request": review_request,
            "mock_plan": self.review_plan,
            "context_manifest": {
                "manifest_id": f"ctx-{execution_id}",
                "sha256": request_hash,
                "items": [
                    {"source": f"artifact:{request_path}", "sha256": request_hash, "purpose": "exact review request"},
                    {"source": f"artifact:{diff_path}", "sha256": diff_hash, "purpose": "exact candidate diff"},
                ],
                "omissions": [],
            },
        }
        context_path, context_hash = self.context_builder.write(
            review_packet, review_dir / "context.json"
        )
        self.store.record_worktree(
            execution_id=execution_id,
            task_id=task_id,
            role="review",
            branch=record.branch,
            path=str(record.path),
            base_sha=record.base_sha,
        )
        self.store.record_artifact(
            artifact_id=f"review-request-{execution_id}",
            task_id=task_id,
            kind="review_request",
            stage="review",
            git_sha=candidate_sha,
            sha256=request_hash,
            path=str(request_path),
            payload={"diff_path": str(diff_path), "diff_sha256": diff_hash, "context_path": str(context_path), "context_sha256": context_hash},
        )
        self.worktrees.make_execution_read_only(task_id, execution_id)
        resuming = self.store.get_task(task_id)["state"] == TaskState.REVIEW.value
        action = self._plan_action(
            task_id,
            kind="DISPATCH_REVIEWER",
            from_state="REVIEW" if resuming else "SELF_TEST",
            to_state="REVIEW",
            input_key=(candidate_sha + ':' + execution_id if self.store.review_continuation(task_id) else candidate_sha),
            reason_code="candidate_verified",
            candidate_sha=candidate_sha,
            evidence=[
                self._artifact_evidence(verification_artifact, "test_result"),
                self._commit_evidence("candidate", candidate_sha),
            ],
            details={"review_execution_id": execution_id},
        )
        if resuming:
            self.store.finish_action(action['idempotency_key'], details={'review_request_sha256': request_hash})
            return
        transitioned = self.store.transition_task(
            task_id,
            TaskState.REVIEW,
            evidence=[
                self._artifact_evidence(verification_artifact, "test_result"),
                self._commit_evidence("candidate", candidate_sha),
            ],
            unless_stopped=True,
        )
        if transitioned["state"] != TaskState.REVIEW.value:
            return None
        self.store.finish_action(
            action["idempotency_key"], details={"review_request_sha256": request_hash}
        )
        self._after_transition(TaskState.REVIEW)

    def _review(self, task: Mapping[str, Any]) -> str | None:
        task_id = str(task["task_id"])
        attempt = self.store.get_task(task_id)["attempts"][-1]
        candidate = self._latest_execution(task_id, roles={"implement", "revise"})["output_sha"]
        execution_id = self._review_execution_id(task_id)
        review_worktree = self.store.get_worktree(execution_id)
        if review_worktree is None or (self.store.review_continuation(task_id) is not None
                and self.store.get_artifact(f'review-request-{execution_id}') is None):
            verification_artifact = self.store.get_artifact(
                f"verification-{self._implementation_execution_id(task_id, attempt['attempt_number'])}"
            )
            if verification_artifact is None:
                raise RuntimeError("verified candidate artifact is missing")
            verification = json.loads(Path(verification_artifact["path"]).read_text(encoding="utf-8"))
            self._prepare_review(task, verification, verification_artifact)
            review_worktree = self.store.get_worktree(execution_id)
        review_request_artifact = self.store.get_artifact(f"review-request-{execution_id}")
        assert review_request_artifact is not None and review_worktree is not None
        packet = json.loads(
            Path(review_request_artifact["payload"]["context_path"]).read_text(encoding="utf-8")
        )
        try:
            return self._dispatch_review(task, attempt, candidate, execution_id, review_worktree,
                                         review_request_artifact, packet)
        except ReviewReportDestinationError:
            # The checkout offers no supervisor-controlled place for the report (a repository entry occupies ``.orchid``):
            # nothing was dispatched, and a human decides.
            return self._block(
                task,
                evidence=[self._artifact_evidence(review_request_artifact, "artifact")],
                reason=ReviewReportDestinationError.code,
            )
        finally:
            self._review_reports.pop(execution_id, None)

    def _dispatch_review(
        self,
        task: Mapping[str, Any],
        attempt: Mapping[str, Any],
        candidate: Any,
        execution_id: str,
        review_worktree: Mapping[str, Any],
        review_request_artifact: Mapping[str, Any],
        packet: Mapping[str, Any],
    ) -> str | None:
        task_id = str(task["task_id"])
        selection: dict[str, Any] | None = None
        if self.configured_execution is not None:
            implementation_executions = tuple(
                execution
                for execution in self.store.list_executions(task_id)
                if execution["role"] in {"implement", "revise"}
                and execution["status"] == "succeeded"
            )
            contributors = tuple(
                self.configured_execution.contributor_from_execution(execution)
                for execution in implementation_executions
            )
            configured = self._invoke_configured_or_recover(
                task,
                attempt_id=attempt["id"],
                execution_id=execution_id,
                role="review",
                attempt=int(attempt["attempt_number"]),
                branch=review_worktree["branch"],
                worktree=Path(review_worktree["path"]),
                input_sha=str(candidate),
                candidate_sha=str(candidate),
                context_path=Path(review_request_artifact["payload"]["context_path"]),
                packet=packet,
                contributors=contributors,
            )
            if configured.budget_stop is not None:
                return configured.budget_stop
            if configured.policy_blocked is not None:
                assert configured.artifact is not None
                return self._block(
                    task, evidence=[self._artifact_evidence(configured.artifact, "execution_result")],
                    reason=configured.policy_blocked,
                )
            if configured.exhausted is not None:
                return self._handle_route_exhaustion(task, configured.exhausted)
            if configured.uncertain:
                assert configured.artifact is not None
                return self._handle_uncertain_invocation(task, configured.artifact)
            assert configured.normalized is not None and configured.artifact is not None
            normalized, worker_output, result_artifact = (
                configured.normalized,
                configured.worker_output,
                configured.artifact,
            )
            request_invocation_id = normalized["invocation_id"]
        elif self.review_selector is not None:
            terminal, chained = self._invoke_review_chain(
                task, attempt, str(candidate), execution_id, review_worktree, review_request_artifact, packet
            )
            if chained is None:
                return terminal
            normalized, worker_output, result_artifact, request_invocation_id, selection = chained
        else:
            request = self._provider_request(
                task,
                execution_id=execution_id,
                role="review",
                attempt=int(attempt["attempt_number"]),
                branch=review_worktree["branch"],
                worktree=Path(review_worktree["path"]),
                input_sha=str(candidate),
                candidate_sha=str(candidate),
                context_path=Path(review_request_artifact["payload"]["context_path"]),
                packet=packet,
                provider=self.review_provider,
            )
            normalized, worker_output, result_artifact = self._invoke_or_recover(
                task,
                attempt_id=attempt["id"],
                request=request,
            )
            request_invocation_id = request.invocation_id
        if self.store.get_task(task_id)["state"] == TaskState.CANCELLED.value:
            return "STOP_ALL"
        if normalized["status"] != "succeeded" or worker_output is None:
            if self.configured_execution is not None:
                return self._block(
                    task,
                    evidence=[self._artifact_evidence(result_artifact, "execution_result")],
                    reason=f"configured_review_provider_{normalized['status']}{_failure_note(normalized)}",
                )
            if normalized.get("failure_kind") == _NEEDS_HUMAN_FAILURE:
                return self._block(
                    task,
                    evidence=[self._artifact_evidence(result_artifact, "execution_result")],
                    reason=f"review_provider_{normalized['status']}:needs_human{_failure_note(normalized)}",
                )
            return self._retry_or_block(
                task,
                evidence=[self._artifact_evidence(result_artifact, "execution_result")],
                reason=f"review_provider_{normalized['status']}",
                block_note=_failure_note(normalized),
            )
        try:
            findings = self._validate_findings(task, execution_id, str(candidate), worker_output.findings,
                                               legacy_t3=str(normalized.get("provider", "")).startswith("t3-"))
        except (ValueError, TypeError):
            # A persisted successful invocation will be replayed verbatim on every tick.
            return self._block(task, evidence=[self._artifact_evidence(result_artifact, "execution_result")],
                               reason="invalid_review_findings")
        scenarios = packet.get("review_request", {}).get("regression_scenarios", [])
        if scenarios and not any(f["blocking"] for f in findings) and str(normalized.get("provider", "")).startswith("t3-"):
            paths = self._git(self.repo_path, "ls-tree", "-r", "--name-only", str(candidate)).splitlines()
            if not _regressions_covered(scenarios, worker_output.summary, paths):
                return self._block(task, evidence=[self._artifact_evidence(result_artifact, "execution_result")],
                                   reason="review_missing_regression_evidence: map each prior finding ID to its covering test file")
        implementation_orgs = {
            _org_key(execution["provider_org"])
            for execution in self.store.list_executions(task_id)
            if execution["role"] in {"implement", "revise"}
        }
        if _org_key(normalized["provider_org"]) in implementation_orgs and not _owner_allowed_same_family(
            selection, normalized
        ):
            return self._block(
                task,
                evidence=[self._artifact_evidence(result_artifact, "review")],
                reason="reviewer_not_independent",
            )
        review_execution = self._execution_by_external_id(task_id, request_invocation_id)
        blocking_count = sum(1 for finding in findings if finding["blocking"])
        verdict = "APPROVED" if blocking_count == 0 else "CHANGES_REQUESTED"
        previous_reviews = [r for r in self.store.list_reviews(task_id)
                            if r['execution_id'] == review_execution['id']]
        if previous_reviews:
            expected_review = dict(verdict=verdict, candidate_sha=str(candidate),
                findings=findings, blocking_count=blocking_count, reviewer_org=normalized['provider_org'])
            if len(previous_reviews) != 1 or any(previous_reviews[0][k] != v for k,v in expected_review.items()):
                raise RuntimeError('persisted review differs from verified reviewer output')
            review = previous_reviews[0]
        else:
            review = self.store.record_review(
                task_id,
                verdict=verdict,
                execution_id=review_execution["id"],
                candidate_sha=str(candidate),
                findings=findings,
                blocking_count=blocking_count,
                reviewer_org=normalized["provider_org"],
                require_active=True,
            )
        review_path, review_hash = self._write_json_immutable(
            self._task_artifacts(task_id) / execution_id / "review.json",
            {
                "contract_version": "1",
                "review_id": review["id"],
                "task_id": task_id,
                "review_execution_id": execution_id,
                "candidate_sha": candidate,
                "verdict": verdict,
                "findings": findings,
                "provider_org": normalized["provider_org"],
                # Only for a step chosen from a reviewer chain, so a review written before the chain existed is unchanged.
                **({"reviewer_selection": _selection_evidence(selection)} if selection and selection.get("recorded") else {}),
            },
        )
        review_artifact = self.store.record_artifact(
            artifact_id=f"review-{execution_id}",
            task_id=task_id,
            kind="review",
            stage="review",
            git_sha=str(candidate),
            sha256=review_hash,
            path=str(review_path),
            payload={"verdict": verdict, "blocking_count": blocking_count},
        )
        if blocking_count:
            action = self._plan_action(
                task_id,
                kind="REQUEST_REVISION",
                from_state="REVIEW",
                to_state="RETRYABLE",
                input_key=(str(candidate) + ':' + execution_id if self.store.review_continuation(task_id) else str(candidate)),
                reason_code="blocking_review_finding",
                candidate_sha=str(candidate),
                evidence=[self._artifact_evidence(review_artifact, "review")],
            )
            history = self.store.list_reviews(task_id)
            blockers = [f for f in findings if f["blocking"]]
            evidence = [self._artifact_evidence(review_artifact, "review")]
            note = " ".join(str(blockers[0]["summary"]).split())[:180]
            stop = self._scope_question(task, history)
            if stop:
                outcome = self._block(task, evidence=evidence, reason=f"{stop}: {note}. Narrow scope or revise requirements?")
            else:
                outcome = self._retry_or_block(task, evidence=evidence, reason="reviewer_rejected",
                                               block_note=f": {note}")
            self.store.finish_action(action["idempotency_key"], details={"outcome": outcome})
            return outcome
        verification = self.store.get_artifact(
            f"verification-{self._implementation_execution_id(task_id, attempt['attempt_number'])}"
        )
        assert verification is not None
        action = self._plan_action(
            task_id,
            kind="APPROVE_INTEGRATION",
            from_state="REVIEW",
            to_state="INTEGRATION",
            input_key=(str(candidate) + ':' + execution_id if self.store.review_continuation(task_id) else str(candidate)),
            reason_code="independent_review_approved",
            candidate_sha=str(candidate),
            evidence=[
                self._artifact_evidence(review_artifact, "review"),
                self._artifact_evidence(verification, "test_result"),
                self._commit_evidence("candidate", str(candidate)),
            ],
            details={"supervisor_diff_validated": True},
        )
        transitioned = self.store.transition_task(
            task_id,
            TaskState.INTEGRATION,
            evidence=[
                self._artifact_evidence(review_artifact, "review"),
                self._artifact_evidence(verification, "test_result"),
                self._commit_evidence("candidate", str(candidate)),
            ],
            unless_stopped=True,
        )
        if transitioned["state"] != TaskState.INTEGRATION.value:
            return "STOP_ALL"
        self.store.finish_action(action["idempotency_key"], details={"review_id": review["id"]})
        self._after_transition(TaskState.INTEGRATION)
        return None

    def _scope_question(self, task, history):
        if len(history) < 2 or history[-2]["verdict"] != "CHANGES_REQUESTED":
            return None

        def issues(review):
            return {(str(f["file"]), " ".join(str(f[k]).lower().split()))
                    for f in review["findings"] if f["blocking"]
                    for k in ("acceptance_test", "summary") if f.get(k) and
                    f[k] != "Add a regression test for the reported behavior."}

        if issues(history[-2]) & issues(history[-1]):
            return "repeated_review_finding"

        def additions(review):
            stats = self._git(self.repo_path, "diff", "--numstat", task["base_sha"], review["candidate_sha"])
            return sum(int(n) for line in stats.splitlines() if (n := line.split("\t")[0]).isdigit())

        size = additions(history[-1])
        if size >= 500 and size >= 2 * max(1, additions(history[0])):
            return f"scope_growth_{size}_additions"
        return None

    def _handoff_problem(self, task, durable):
        submission = durable["contract"].get("execution_api")
        if submission is None:
            return None
        mode = submission.get("publication")
        pr = self._pull_request_mode(task["project_id"])
        if (pr and mode not in ("pull_request", "none")) or (mode == "pull_request" and not pr):
            return "publication_not_authorized: confirm PR permission and project mode or keep local"
        if pr or mode == "none":
            tests = self._verification_task(task)["required_tests"]
            policy = self.verifier._project_policy(task)
            return suites.eligibility(tests, policy.policy if policy else None, require_policy=pr)
        return None

    def _pull_request_mode(self, project_id: str | None) -> bool:
        if self.integration_mode is not None:
            return self.integration_mode is IntegrationMode.PULL_REQUEST
        if self.configured_execution is None or project_id is None:
            return False
        project = self.configured_execution.resolved.config.projects.entries.get(project_id)
        return project is not None and project.integration_mode is IntegrationMode.PULL_REQUEST

    def _publish_pull_request(self, task: Mapping[str, Any]) -> str | None:
        task_id = str(task["task_id"])
        candidate = str(self._latest_execution(task_id, roles={"implement", "revise"})["output_sha"])
        evidence = [self._commit_evidence("candidate", candidate)]
        if self.offline_candidate is not None:
            return self._block(task, evidence=evidence, reason="pull_request_requires_online_execution")
        reviews = self.store.list_reviews(task_id)
        implementation = self._latest_execution(task_id, roles={"implement", "revise"})
        executed = {e["id"] for e in self.store.list_executions(task_id)
                    if e["task_attempt_id"] == implementation["task_attempt_id"] and e["role"] == "review" and e["status"] == "succeeded"}
        if (not reviews or reviews[-1]["candidate_sha"] != candidate or reviews[-1]["execution_id"] not in executed
                or reviews[-1]["verdict"] != "APPROVED"):
            return self._block(task, evidence=evidence, reason="pull_request_candidate_not_reviewed")

        execution_id = f"integrate-{task_id}-{candidate[:12]}"
        token = self._stage_token(task_id)
        self.store.acquire_integration_lock(task_id, execution_id)
        self._register_token(execution_id, token)

        def active() -> bool:
            return (
                self._stage_current(task_id)
                and not token.cancelled
                and self.store.get_control_mode()["mode"] == "RUNNING"
                and self.store.get_task(task_id)["state"] == "INTEGRATION"
                and not self.store.is_task_paused(task_id)
            )

        def interrupted() -> str:
            return "STOP_ALL" if self.store.get_task(task_id)["state"] == "CANCELLED" else "publication_paused"

        try:
            record = self.integrator.prepare_worktree(task_id, execution_id, candidate)
            if self._git(record.path, "rev-parse", "HEAD").strip() != candidate:
                return self._block(task, evidence=evidence, reason="pull_request_candidate_changed")
            tests = self.verifier.run_required_tests(
                task, stage="integration", candidate_sha=candidate, worktree=record.path, cancellation=token,
            )
            if not active():
                return interrupted()
            if not tests or any(test["status"] != "succeeded" for test in tests):
                return self._retry_or_block(task, evidence=evidence, reason="integration_failed")
            summary = suites.gate(task["required_tests"], tests)
            # A publication retry reuses the same test results. Keep a separate proof for this writer,
            # even when another attempt produced the same candidate SHA.
            key = f"integration-suite-{implementation['task_attempt_id']}"
            path, digest = self._write_json_immutable(self._task_artifacts(task_id) / key / "summary.json", summary)
            self.store.record_artifact(artifact_id=key, task_id=task_id, kind="test_result", stage="integration",
                                       git_sha=candidate, path=str(path), sha256=digest, payload=summary)
            if not summary["passed"]:
                return self._block(task, evidence=evidence, reason="verification_unavailable: no exercised integration suite")
            try:
                pr = publish(
                    self.repo_path, task, candidate=candidate, previous=self.store.get_pull_request(task_id),
                    timeout=self.integrator.git_timeout_seconds, active=active,
                )
            except PullRequestError as error:
                if not active():
                    return interrupted()
                return self._block(task, evidence=evidence, reason=f"{PULL_REQUEST_FAILURE_PREFIX}{error}")
            if pr is None:
                return interrupted()
            # A returned PR is already externally visible. Commit its verified evidence
            # even if a concurrent stop suppresses the final DONE transition.
            result = self.store.transition_task(
                task_id, TaskState.DONE, evidence=evidence, unless_stopped=True, pull_request=pr,
                reason="pull request published",
            )
            if result["state"] != TaskState.DONE.value:
                return "STOP_ALL"
            self._after_transition(TaskState.DONE)
            return "done"
        finally:
            self._unregister_token(execution_id)
            self.store.release_integration_lock(task_id, execution_id)

    def _integrate(self, task: Mapping[str, Any]) -> str | None:
        task = self._verification_task(task)
        durable = self.store.get_task(task["task_id"])
        if durable["contract"].get("execution_api", {}).get("publication") == "none":
            candidate = self._latest_execution(task["task_id"], roles={"implement", "revise"})["output_sha"]
            return self._block(task, evidence=[self._commit_evidence("candidate", candidate)],
                               reason="review_complete_without_publication")
        if problem := self._handoff_problem(task, durable):
            return self._block(task, evidence=[self._commit_evidence("base", task["base_sha"])], reason=problem)
        if self._pull_request_mode(task["project_id"]):
            return self._publish_pull_request(task)
        if self.offline_candidate is not None:
            self.offline_candidate.verify(task)
            self.offline_candidate.authorize_integration(task)
        task_id = str(task["task_id"])
        candidate = str(self._latest_execution(task_id, roles={"implement", "revise"})["output_sha"])
        execution_id = f"integrate-{task_id}-{candidate[:12]}"
        current_default = self._git(
            self.repo_path, "rev-parse", f"refs/heads/{task['default_branch']}"
        ).strip()
        action = self._plan_action(
            task_id,
            kind="INTEGRATE",
            from_state="INTEGRATION",
            to_state="INTEGRATION",
            input_key=candidate,
            reason_code="candidate_approved",
            candidate_sha=candidate,
            evidence=[self._commit_evidence("candidate", candidate)],
            details={"previous_default_sha": current_default, "execution_id": execution_id},
        )
        expected_default = str(action["details"].get("previous_default_sha", current_default))
        token = self._stage_token(task_id)
        self._register_token(execution_id, token)
        try:
            result = self.integrator.integrate(
                task,
                candidate_sha=candidate,
                execution_id=execution_id,
                expected_default_sha=expected_default,
                cancellation=token,
            )
        finally:
            self._unregister_token(execution_id)
        if not self._stage_current(task_id):
            return "STOP_ALL"
        integration_artifact = self.store.record_artifact(
            artifact_id=f"integration-result-{task_id}-{candidate[:12]}",
            task_id=task_id,
            kind="integration_result",
            stage="integration",
            git_sha=result["integrated_sha"] or candidate,
            path=None,
            payload=result,
        )
        success = (
            result["tests_passed"]
            and result["fast_forwarded"]
            and result["default_head_verified"]
            and result["integrated_sha"] is not None
            and (self.offline_candidate is None or result["integrated_sha"] == candidate)
        )
        if not success:
            self.store.finish_action(
                action["idempotency_key"], status="failed", details={"integration_result_id": result["id"]}
            )
            if result["rebase_status"] in {"default_moved", "default_worktree_dirty", "not_fast_forward"}:
                return self._block(
                    task,
                    evidence=[self._artifact_evidence(integration_artifact, "integration_result")],
                    reason=result["rebase_status"],
                )
            return self._retry_or_block(
                task,
                evidence=[self._artifact_evidence(integration_artifact, "integration_result")],
                reason="integration_failed",
            )
        if self.offline_candidate is not None:
            self.offline_candidate.verify_integration_result(task, result)
        self.store.finish_action(
            action["idempotency_key"], details={"integration_result_id": result["id"]}
        )
        integrated_sha = str(result["integrated_sha"])
        attempt_number = len(self.store.get_task(task_id)["attempts"])
        mark = self._plan_action(
            task_id,
            kind="MARK_DONE",
            from_state="INTEGRATION",
            to_state="DONE",
            # A revision can integrate to the SHA an earlier attempt already reached (identical patch dropped by
            # the rebase), so later attempts get their own decision key.
            input_key=integrated_sha if attempt_number == 1 else f"{integrated_sha}:a{attempt_number}",
            reason_code="integration_verified",
            candidate_sha=integrated_sha,
            evidence=[
                self._artifact_evidence(integration_artifact, "integration_result"),
                self._commit_evidence("integrated", integrated_sha),
            ],
        )
        observed_default = self._git(
            self.repo_path, "rev-parse", f"refs/heads/{task['default_branch']}"
        ).strip()
        if observed_default != integrated_sha:
            self.store.finish_action(mark["idempotency_key"], status="failed")
            return self._block(
                task,
                evidence=[self._commit_evidence("observed-default", observed_default)],
                reason="default_head_mismatch",
            )
        transitioned = self.store.transition_task(
            task_id,
            TaskState.DONE,
            evidence=[
                self._artifact_evidence(integration_artifact, "integration_result"),
                self._commit_evidence("integrated", integrated_sha),
            ],
            unless_stopped=True,
        )
        if transitioned["state"] != TaskState.DONE.value:
            return "STOP_ALL"
        self.store.finish_action(mark["idempotency_key"], details={"integrated_sha": integrated_sha})
        self._after_transition(TaskState.DONE)
        return "done"

    # -- implementer routing (supervisor.implementation_routing) ------------------------------------------------------

    def _invoke_implementation_chain(
        self,
        task: Mapping[str, Any],
        attempt: Mapping[str, Any],
        execution_id: str,
        worktree: Path,
        branch: str,
        context_path: Path,
        packet: Mapping[str, Any],
        role: str,
    ) -> str | tuple[dict[str, Any], WorkerOutput | None, dict[str, Any]]:
        """Run one implementation attempt on the best ready implementer, rerouting from a checkpoint on a provider limit.

        Returns a terminal reason (parked or blocked here) or ``(normalized, output, result artifact)`` of the slot that
        settled the attempt, which the caller handles exactly as before (a success, any failure that is not a provider
        limit, or a provider limit the task may not switch away from: ``PROVIDER_WAIT`` as before). Replays durably: each
        slot's selection, result and checkpoint are recorded, so a restart walks the same slots and resumes the in-flight
        one with the same implementer."""

        task_id = str(task["task_id"])
        chain = list(self.implementation_selector.candidates())
        tried: list[dict[str, Any]] = []
        outages: list[tuple[ImplementerCandidate | None, dict[str, Any], dict[str, Any]]] = []
        slot = 0
        while slot < MAX_IMPLEMENTATION_SLOTS:
            slot_id = slot_execution_id(execution_id, slot)
            selection = self._recorded_implementation_selection(task_id, slot_id)
            if selection is None:
                selected, skipped = self._select_implementer(task, chain, {item["provider"] for item in tried})
                if selected is None:
                    if outages:
                        return self._park_after_reroutes(task, chain, outages, tried, skipped)
                    return self._no_implementer_available(task, execution_id, chain, skipped)
                selection = self._record_implementation_selection(
                    task, execution_id, slot, slot_id, selected, skipped, tried
                )
            request = self._provider_request(
                task,
                execution_id=slot_id,
                role=role,
                attempt=int(attempt["attempt_number"]),
                branch=branch,
                worktree=worktree,
                input_sha=str(self.store.get_worktree(execution_id)["base_sha"]),
                candidate_sha=None,
                context_path=context_path,
                packet=packet if slot == 0 else self._checkpoint_packet(task_id, execution_id, slot, packet),
                provider=str(selection["provider"]),
            )
            normalized, output, artifact = self._invoke_or_recover(task, attempt_id=attempt["id"], request=request)
            if (
                not is_provider_outage(normalized)
                or "limit_signal" not in normalized
                or self.store.get_task(task_id)["state"] != TaskState.RUNNING.value
                or self.store.review_continuation(task_id) is not None
            ):
                return normalized, output, artifact
            candidate = next((item for item in chain if item.provider == selection.get("provider")), None)
            self._observe_implementer_limit(candidate, normalized, artifact)
            self._announce_credits_exhausted(task_id, normalized, artifact, candidate)
            outages.append((candidate, normalized, artifact))
            next_recorded = self.store.get_artifact(
                f"implementation-selection-{slot_execution_id(execution_id, slot + 1)}"
            ) is not None
            if not next_recorded and not self._may_switch(task):
                return normalized, output, artifact  # PROVIDER_WAIT on this provider, as before
            try:
                checkpoint = self._record_checkpoint(task, execution_id, slot, slot_id, worktree, selection, normalized)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                if next_recorded:
                    raise
                # Without a durable checkpoint the work is not handed to anyone else: wait as before.
                self.availability.append_task_event(
                    task_id, "implementer_checkpoint_failed", actor="supervisor",
                    evidence=[self._artifact_evidence(artifact, "execution_result")],
                    details={"execution_id": slot_id, "error": type(error).__name__},
                )
                return normalized, output, artifact
            tried.append({
                "provider": str(selection["provider"]),
                "model": selection.get("model"),
                "execution_id": slot_id,
                "failure_reason": normalized.get("failure_reason") or normalized.get("failure_kind"),
                "limit_kind": normalized["limit_signal"].get("kind"),
                "checkpoint_ref": checkpoint.get("checkpoint_ref"),
                "checkpoint_sha": checkpoint.get("checkpoint_sha"),
            })
            slot += 1
        raise RuntimeError("implementation attempt exceeded the implementer reroute bound")

    def _may_switch(self, task: Mapping[str, Any]) -> bool:
        try:
            return bool(self.implementation_selector.allow_switch(task))
        except Exception:
            return False

    def _reroute_slot_ids(self, task_id: str, attempt_execution_id: str) -> tuple[str, ...]:
        """The reroute slots (``<id>-r<n>``) recorded for this attempt; empty when it was never rerouted."""

        selections = [
            artifact["payload"]
            for artifact in self.store.list_artifacts(task_id)
            if artifact["kind"] == IMPLEMENTATION_SELECTION_KIND
            and artifact["payload"].get("attempt_execution_id") == attempt_execution_id
            and artifact["payload"].get("execution_id") != attempt_execution_id
        ]
        return tuple(str(item["execution_id"]) for item in sorted(selections, key=lambda item: int(item.get("slot", 0))))

    @staticmethod
    def _settling_slot(implementation: Mapping[str, Any], slots: tuple[str, ...]) -> str:
        """The slot whose worker settled a rerouted attempt: the latest implementation execution's own id (the last
        reroute slot when that execution names none)."""

        return str(implementation.get("external_id") or "").removeprefix("invoke-") or slots[-1]

    def _attempt_execution_id(self, task_id: str, execution_id: str) -> str:
        """The attempt (worktree) execution id of an implementation slot: a reroute slot ``<id>-r<n>`` names its attempt
        in its durable selection record; every other id is its own attempt."""

        artifact = self.store.get_artifact(f"implementation-selection-{execution_id}")
        if artifact is not None and isinstance(artifact["payload"].get("attempt_execution_id"), str):
            return str(artifact["payload"]["attempt_execution_id"])
        return execution_id

    def _recorded_implementation_selection(self, task_id: str, slot_id: str) -> dict[str, Any] | None:
        """The implementer recorded for this slot; for an attempt dispatched before routing existed (an invocation but no
        selection record), the provider that invocation names. Never re-picked."""

        artifact = self.store.get_artifact(f"implementation-selection-{slot_id}")
        if artifact is not None:
            return {**dict(artifact["payload"]), "recorded": True}
        invocation = self.store.get_artifact(f"invocation-{slot_id}")
        if invocation is None:
            return None
        payload = self._read_json_hashed(Path(invocation["path"]), invocation["sha256"])
        return {"provider": str(payload.get("provider")), "execution_id": slot_id, "recorded": False}

    def _select_implementer(
        self, task: Mapping[str, Any], chain: list[ImplementerCandidate], used: set[str]
    ) -> tuple[tuple[ImplementerCandidate, float] | None, list[dict[str, Any]]]:
        now = self.availability.now()
        skipped: list[dict[str, Any]] = []
        for candidate, value in ranked(chain, task):
            entry = {"provider": candidate.provider, "model": candidate.model, "score": value}
            if candidate.provider in used:
                skipped.append({**entry, "reason": "already_tried_this_attempt"})
                continue
            blocked = unavailable(self.availability, candidate, now)
            if blocked is not None:
                reason, until = blocked
                skipped.append({**entry, "reason": reason, **({"retry_at": stamp(until)} if until else {})})
                continue
            refusal = _implementer_refusal(self.implementation_selector, candidate, task, self)
            if refusal:
                skipped.append({**entry, "reason": refusal})
                continue
            return (candidate, value), skipped
        return None, skipped

    def _implementer_waits(
        self, task: Mapping[str, Any], chain: list[ImplementerCandidate], exclude: set[str]
    ) -> list[tuple[int, datetime, ImplementerCandidate, LimitSignal]]:
        """The implementers worth waiting for: limited or out of credit now, but eligible once they recover (neither
        refused for ``task`` nor API-billed without the policy allowing the spend). ``(order, until, candidate, signal)``:
        a known reset (order 0) beats exhausted credits (order 1), which only a top-up ends."""

        now = self.availability.now()
        waits: list[tuple[int, datetime, ImplementerCandidate, LimitSignal]] = []
        for candidate in chain:
            if candidate.provider in exclude:
                continue
            blocked = unavailable(self.availability, candidate, now)
            if blocked is None or _implementer_refusal(self.implementation_selector, candidate, task, self) is not None:
                continue
            reason, until = blocked
            if reason == "credits_exhausted":
                waits.append((1, datetime.max.replace(tzinfo=UTC), candidate,
                              LimitSignal(LimitKind.CREDITS_EXHAUSTED, None, "implementer_routing")))
            else:
                assert until is not None
                waits.append((0, until, candidate, LimitSignal(LimitKind.USAGE_WINDOW, until, "implementer_routing")))
        return waits

    def _record_implementation_selection(
        self,
        task: Mapping[str, Any],
        attempt_execution_id: str,
        slot: int,
        slot_id: str,
        selected: tuple[ImplementerCandidate, float],
        skipped: list[dict[str, Any]],
        tried: list[dict[str, Any]],
    ) -> dict[str, Any]:
        task_id = str(task["task_id"])
        candidate, value = selected
        selection = {
            "contract_version": "1",
            "attempt_execution_id": attempt_execution_id,
            "slot": slot,
            "execution_id": slot_id,
            **candidate.to_dict(),
            "score": value,
            "skipped": skipped,
            "rerouted_from": [dict(item) for item in tried],
        }
        path, digest = self._write_json_immutable(
            self._task_artifacts(task_id) / slot_id / "implementer-selection.json", selection
        )
        artifact = self.store.record_artifact(
            artifact_id=f"implementation-selection-{slot_id}", task_id=task_id, kind=IMPLEMENTATION_SELECTION_KIND,
            stage="implementation", sha256=digest, path=str(path), payload=selection,
        )
        evidence = [self._artifact_evidence(artifact, "artifact")]
        self.availability.append_task_event(
            task_id, "implementer_selected", actor="supervisor", evidence=evidence,
            details={"reason": f"implementer {candidate.label} selected (score {value:g})", **candidate.to_dict(),
                     "score": value, "slot": slot, "execution_id": slot_id, "skipped": skipped},
        )
        if tried:
            previous = tried[-1]
            self.availability.append_task_event(
                task_id, "implementer_rerouted", actor="supervisor", evidence=evidence,
                details={
                    "reason": f"rerouted from {previous['provider']}/{previous['model']} ({previous['failure_reason']}) "
                              f"to {candidate.label}, continuing from checkpoint {previous['checkpoint_sha']}",
                    "from": {"provider": previous["provider"], "model": previous["model"]},
                    "to": {"provider": candidate.provider, "model": candidate.model},
                    "why": previous["failure_reason"],
                    "limit_kind": previous["limit_kind"],
                    "checkpoint_ref": previous["checkpoint_ref"],
                    "checkpoint_sha": previous["checkpoint_sha"],
                    "execution_id": slot_id,
                },
            )
        return {**selection, "recorded": True}

    def _record_checkpoint(
        self,
        task: Mapping[str, Any],
        attempt_execution_id: str,
        slot: int,
        slot_id: str,
        worktree: Path,
        selection: Mapping[str, Any],
        normalized: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Checkpoint what the interrupted implementer left (once per slot; a replay reuses the record)."""

        task_id = str(task["task_id"])
        existing = self.store.get_artifact(f"implementation-checkpoint-{slot_id}")
        if existing is not None:
            return dict(existing["payload"])
        adopted = self._adopt_unrecorded_checkpoint(task_id, slot_id)
        if adopted is not None:
            return adopted
        checkpoint = checkpoint_worktree(worktree, base_sha=str(task["base_sha"]), ref=checkpoint_ref(slot_id))
        diff_path, diff_digest = self._write_bytes_immutable(
            self._task_artifacts(task_id) / slot_id / "checkpoint.diff", checkpoint.diff
        )
        payload = {
            "contract_version": "1",
            "attempt_execution_id": attempt_execution_id,
            "slot": slot,
            "execution_id": slot_id,
            "provider": selection.get("provider"),
            "model": selection.get("model"),
            "failure_reason": normalized.get("failure_reason") or normalized.get("failure_kind"),
            "limit_kind": normalized["limit_signal"].get("kind"),
            **checkpoint.to_dict(),
            "diff_path": str(diff_path),
            "diff_sha256": diff_digest,
        }
        path, digest = self._write_json_immutable(self._task_artifacts(task_id) / slot_id / "checkpoint.json", payload)
        self.store.record_artifact(
            artifact_id=f"implementation-checkpoint-{slot_id}", task_id=task_id, kind=CHECKPOINT_KIND,
            stage="implementation", git_sha=checkpoint.checkpoint_sha, sha256=digest, path=str(path), payload=payload,
        )
        return payload

    def _adopt_unrecorded_checkpoint(self, task_id: str, slot_id: str) -> dict[str, Any] | None:
        """A crash between writing ``checkpoint.json`` and recording it: record the file already on disk (its checkpoint
        ref still names the commit) instead of retaking a checkpoint, which the immutable artifact would refuse if the
        worktree changed meanwhile."""

        path = (self._task_artifacts(task_id) / slot_id / "checkpoint.json").resolve()
        if not path.exists():
            return None
        content = path.read_bytes()
        payload = json.loads(content)
        if not isinstance(payload, dict) or payload.get("execution_id") != slot_id or not payload.get("checkpoint_sha"):
            raise RuntimeError(f"unrecorded checkpoint artifact does not belong to {slot_id}: {path}")
        self.store.record_artifact(
            artifact_id=f"implementation-checkpoint-{slot_id}", task_id=task_id, kind=CHECKPOINT_KIND,
            stage="implementation", git_sha=str(payload["checkpoint_sha"]), sha256=hashlib.sha256(content).hexdigest(),
            path=str(path), payload=payload,
        )
        return payload

    def _checkpoint_packet(
        self, task_id: str, attempt_execution_id: str, slot: int, packet: Mapping[str, Any]
    ) -> dict[str, Any]:
        """The worker packet of a reroute slot: the attempt's packet plus what the earlier workers left (from the durable
        checkpoint records, so a restart builds the same one)."""

        checkpoints = [
            self.store.get_artifact(f"implementation-checkpoint-{slot_execution_id(attempt_execution_id, index)}")
            for index in range(slot)
        ]
        records = [dict(item["payload"]) for item in checkpoints if item is not None]
        if not records:
            raise RuntimeError(f"reroute slot {slot} of {attempt_execution_id} has no checkpoint")
        latest = records[-1]
        return {
            **dict(packet),
            "checkpoint": {
                "previous_workers": [
                    {"provider": item.get("provider"), "model": item.get("model"), "stopped_by": item.get("limit_kind")}
                    for item in records
                ],
                "base_sha": latest["base_sha"],
                "head_sha": latest["head_sha"],
                "commits": latest["commits"],
                "changed_files": latest["changed_files"],
                "uncommitted_files": latest["uncommitted_files"],
                "checkpoint_ref": latest["checkpoint_ref"],
            },
        }

    def _observe_implementer_limit(
        self, candidate: ImplementerCandidate | None, normalized: Mapping[str, Any], artifact: Mapping[str, Any]
    ) -> None:
        """Record the limit under the candidate's tracker key (idempotent per result), unless the adapter already did."""

        if candidate is None or candidate.availability_key is None:
            return
        signal = LimitSignal.from_dict(normalized["limit_signal"])
        now = self.availability.now()
        if signal.kind is LimitKind.CREDITS_EXHAUSTED:
            if credits_exhausted(self.availability, candidate):
                return
        else:
            current = limited_until(self.availability, candidate, now)
            if current is not None and (signal.retry_at is None or current >= signal.retry_at):
                return
        self.availability.observe_limit(
            candidate.availability_key[0], signal, account=candidate.availability_key[1],
            observation_key=str(artifact["id"]),
        )

    def _announce_credits_exhausted(
        self, task_id: str, normalized: Mapping[str, Any], artifact: Mapping[str, Any], candidate: Any
    ) -> None:
        """Once per result: a provider is out of credit (or over a spend cap), with what the owner should do about it."""

        raw = normalized.get("limit_signal")
        if not isinstance(raw, Mapping) or raw.get("kind") != LimitKind.CREDITS_EXHAUSTED.value:
            return
        provider = str(normalized.get("provider"))
        model = getattr(candidate, "model", None) or normalized.get("model")
        key = getattr(candidate, "availability_key", None)
        self.store.append_event_once(
            task_id=task_id, event_type="provider_credits_exhausted", dedup_key=str(artifact["id"]),
            evidence=[self._artifact_evidence(artifact, "execution_result")],
            details={
                "reason": f"credits exhausted on {provider}/{model}: top up {provider}, then run "
                          f"`orchidctl topped-up {provider}`",
                "provider": provider,
                "model": model,
                "availability_key": "/".join(key) if key else None,
                "action": "top_up",
                "execution_id": normalized.get("execution_id"),
                "state": self.store.get_task(task_id)["state"],
            },
        )

    def _park_after_reroutes(
        self,
        task: Mapping[str, Any],
        chain: list[ImplementerCandidate],
        outages: list[tuple[ImplementerCandidate | None, dict[str, Any], dict[str, Any]]],
        tried: list[dict[str, Any]],
        skipped: list[dict[str, Any]],
    ) -> str:
        """Every implementer of the attempt is out: wait in ``PROVIDER_WAIT`` on the one that comes back first, whether it
        ran out during this attempt or was skipped before dispatch for a limit (and would be eligible once it recovers).
        A known reset beats a hint-less backoff; exhausted credits come last, since only a top-up ends them."""

        task_id = str(task["task_id"])
        now = self.availability.now()

        def comes_back(item: tuple[ImplementerCandidate | None, dict[str, Any], dict[str, Any]]) -> tuple[int, datetime]:
            candidate, normalized, _ = item
            signal = LimitSignal.from_dict(normalized["limit_signal"])
            if signal.kind is LimitKind.CREDITS_EXHAUSTED:
                return 1, datetime.max.replace(tzinfo=UTC)
            until = limited_until(self.availability, candidate, now) if candidate is not None else None
            return 0, until or signal.retry_at or datetime.max.replace(tzinfo=UTC)

        # On a tie, the implementer that ran out during this attempt (its own result is the evidence) is preferred.
        outage = min(outages, key=comes_back)
        _, normalized, artifact = outage
        evidence = [self._artifact_evidence(artifact, "execution_result")]
        waits = self._implementer_waits(task, chain, {str(item["provider"]) for item in tried})
        untried = min(waits, key=lambda item: (item[0], item[1], item[2].rank)) if waits else None
        if untried is not None and untried[:2] < comes_back(outage):
            _, _, candidate, signal = untried
            self.availability.append_task_event(
                task_id, "implementer_unavailable", actor="supervisor", evidence=evidence,
                details={"reason": f"no other implementer is ready; waiting for {candidate.label}",
                         "tried": tried, "skipped": skipped},
            )
            return self._park_waiting_on(
                task_id, candidate.provider, signal,
                observation_key=f"{artifact['id']}:unavailable:{candidate.provider}", evidence=evidence,
            )
        self.availability.append_task_event(
            task_id, "implementer_unavailable", actor="supervisor", evidence=evidence,
            details={"reason": f"no other implementer is ready; waiting for {normalized['provider']}",
                     "tried": tried, "skipped": skipped},
        )
        parked = self._park_for_provider_limit(task, normalized, artifact)
        return parked if parked is not None else "STOP_ALL"  # the task left RUNNING meanwhile (stopped)

    def _no_implementer_available(
        self,
        task: Mapping[str, Any],
        execution_id: str,
        chain: list[ImplementerCandidate],
        skipped: list[dict[str, Any]],
    ) -> str:
        """No implementer can start the attempt: wait for the eligible one whose limit ends first (``PROVIDER_WAIT``), or,
        when none is merely limited (each is refused by policy, preflight or constraints, or API-billed without the
        policy allowing the spend, whether or not it is also limited), ``BLOCKED`` for a human."""

        task_id = str(task["task_id"])
        evidence = [self._commit_evidence("base", str(task["base_sha"]))]
        # Only an implementer that may run this task once it recovers is worth waiting for.
        waits = self._implementer_waits(task, chain, set())
        state = self.store.get_task(task_id)["state"]
        if state == TaskState.CANCELLED.value:
            return "STOP_ALL"
        if not waits or state != TaskState.RUNNING.value or self.store.review_continuation(task_id) is not None:
            if state == TaskState.RUNNING.value:
                self.availability.append_task_event(
                    task_id, "implementer_unavailable", actor="supervisor", evidence=evidence,
                    details={"reason": "no implementer may run this task", "skipped": skipped},
                )
            return self._block(task, evidence=evidence, reason="no_implementer_available")
        _, _, candidate, signal = min(waits, key=lambda item: (item[0], item[1], item[2].rank))
        self.availability.append_task_event(
            task_id, "implementer_unavailable", actor="supervisor", evidence=evidence,
            details={"reason": f"no implementer is ready; waiting for {candidate.label}", "skipped": skipped},
        )
        return self._park_waiting_on(
            task_id, candidate.provider, signal, observation_key=f"{execution_id}:unavailable:{candidate.provider}",
            evidence=evidence,
        )

    # -- reviewer chain (supervisor.review_fallback) ------------------------------------------------------------------

    def _invoke_review_chain(
        self,
        task: Mapping[str, Any],
        attempt: Mapping[str, Any],
        candidate_sha: str,
        execution_id: str,
        review_worktree: Mapping[str, Any],
        review_request_artifact: Mapping[str, Any],
        packet: Mapping[str, Any],
    ) -> tuple[str | None, tuple[dict[str, Any], WorkerOutput | None, dict[str, Any], str, dict[str, Any]] | None]:
        """Run one review step on the first ready reviewer of the chain, falling over on a provider limit.

        Returns ``(terminal_reason, None)`` when no reviewer could take the step, else ``(None, (normalized, output,
        result artifact, invocation id, selection))`` for the attempt that settled it (a verdict, or any failure that is
        not a provider limit, which the caller handles exactly as before). Replays durably: each slot's selection and
        result are recorded, so a restart walks the same slots and resumes the in-flight one with the same reviewer."""

        task_id = str(task["task_id"])
        implementations = [
            execution for execution in self.store.list_executions(task_id) if execution["role"] in {"implement", "revise"}
        ]
        # Ranked implementers: the last resort is the implementer that produced the candidate, and no family that
        # implemented any part of it reviews it (other than that recorded last resort).
        candidates_for = getattr(self.review_selector, "candidates_for", None)
        succeeded = [execution for execution in implementations if execution["status"] == "succeeded"]
        chain = list(
            candidates_for(str(succeeded[-1]["provider"]))
            if callable(candidates_for) and succeeded
            else self.review_selector.candidates()
        )
        # Only ranked implementers put an implementing family into the chain on purpose; otherwise such a reviewer is a
        # misconfiguration, which the independence check below refuses visibly (``reviewer_not_independent``).
        implementer_orgs = (
            {_org_key(execution["provider_org"]) for execution in implementations}
            if self.implementation_selector is not None else set()
        )
        tried: list[dict[str, Any]] = []
        slot = 0
        try:
            while slot < MAX_REVIEW_SLOTS:
                slot_id = slot_execution_id(execution_id, slot)
                selection = self._recorded_review_selection(task_id, slot_id)
                if selection is None:
                    selected, skipped = self._select_reviewer(
                        chain, {item["provider"] for item in tried}, implementer_orgs
                    )
                    if selected is None:
                        return self._no_reviewer_available(
                            task, chain, tried, skipped, evidence=[self._artifact_evidence(review_request_artifact, "artifact")]
                        ), None
                    selection = self._record_review_selection(
                        task, execution_id, slot, slot_id, candidate_sha, selected, skipped, tried
                    )
                replay = self.store.get_artifact(f"execution-result-{slot_id}") is not None
                request = self._provider_request(
                    task,
                    execution_id=slot_id,
                    role="review",
                    attempt=int(attempt["attempt_number"]),
                    branch=review_worktree["branch"],
                    worktree=Path(review_worktree["path"]),
                    input_sha=candidate_sha,
                    candidate_sha=candidate_sha,
                    context_path=Path(review_request_artifact["payload"]["context_path"]),
                    packet=packet,
                    provider=str(selection["provider"]),
                )
                normalized, output, artifact = self._invoke_or_recover(task, attempt_id=attempt["id"], request=request)
                if not is_provider_outage(normalized) or self.store.get_task(task_id)["state"] != TaskState.REVIEW.value:
                    return None, (normalized, output, artifact, request.invocation_id, selection)
                record = self._observe_reviewer_limit(chain, selection, normalized, artifact)
                self._announce_credits_exhausted(
                    task_id, normalized, artifact,
                    next((item for item in chain if item.provider == selection.get("provider")), None),
                )
                failed = {
                    "provider": str(selection["provider"]),
                    "model": selection.get("model"),
                    "execution_id": slot_id,
                    "failure_reason": normalized.get("failure_reason") or normalized.get("failure_kind"),
                    "retry_at": record,
                }
                tried.append(failed)
                if not replay:
                    self.availability.append_task_event(
                        task_id, "reviewer_fallover", actor="supervisor",
                        evidence=[self._artifact_evidence(artifact, "execution_result")],
                        details={
                            **failed,
                            "reason": f"reviewer {selection['provider']}/{selection.get('model')} unavailable "
                                      f"({failed['failure_reason']}); trying the next reviewer",
                        },
                    )
                slot += 1
            raise RuntimeError("review step exceeded the reviewer fallback bound")
        finally:
            for index in range(slot + 1):
                self._review_reports.pop(slot_execution_id(execution_id, index), None)

    def _recorded_review_selection(self, task_id: str, slot_id: str) -> dict[str, Any] | None:
        """The reviewer recorded for this slot; for a review dispatched before the chain existed (an invocation but no
        selection record), the provider that invocation names. Never re-picked."""

        artifact = self.store.get_artifact(f"review-selection-{slot_id}")
        if artifact is not None:
            return {**dict(artifact["payload"]), "recorded": True}
        invocation = self.store.get_artifact(f"invocation-{slot_id}")
        if invocation is None:
            return None
        payload = self._read_json_hashed(Path(invocation["path"]), invocation["sha256"])
        return {"provider": str(payload.get("provider")), "execution_id": slot_id, "recorded": False}

    def _select_reviewer(
        self, chain: list[ReviewerCandidate], used: set[str], implementer_orgs: set[str] = frozenset()  # type: ignore[assignment]
    ) -> tuple[ReviewerCandidate | None, list[dict[str, Any]]]:
        now = self.availability.now()
        skipped: list[dict[str, Any]] = []
        for candidate in chain:
            entry = {"provider": candidate.provider, "model": candidate.model, "independence": candidate.independence}
            if candidate.provider in used:
                skipped.append({**entry, "reason": "already_tried_this_step"})
                continue
            if candidate.independence == DIFFERENT_FAMILY and _org_key(candidate.independence_group) in implementer_orgs:
                # With ranked implementers the chain can hold a family that implemented this candidate.
                skipped.append({**entry, "reason": "same_family_as_implementer"})
                continue
            if credits_exhausted(self.availability, candidate):
                skipped.append({**entry, "reason": "credits_exhausted"})
                continue
            until = limited_until(self.availability, candidate, now)
            if until is not None:
                skipped.append({**entry, "reason": "usage_limited", "retry_at": stamp(until)})
                continue
            try:
                refusal = self.review_selector.refusal(candidate)
            except Exception:
                refusal = "selector_error"
            if refusal:
                skipped.append({**entry, "reason": str(refusal)})
                continue
            return candidate, skipped
        return None, skipped

    def _record_review_selection(
        self,
        task: Mapping[str, Any],
        review_execution_id: str,
        slot: int,
        slot_id: str,
        candidate_sha: str,
        selected: ReviewerCandidate,
        skipped: list[dict[str, Any]],
        tried: list[dict[str, Any]],
    ) -> dict[str, Any]:
        task_id = str(task["task_id"])
        selection = {
            "contract_version": "1",
            "review_execution_id": review_execution_id,
            "slot": slot,
            "execution_id": slot_id,
            "candidate_sha": candidate_sha,
            **selected.to_dict(),
            "skipped": skipped,
            "fallover_from": [dict(item) for item in tried],
        }
        path, digest = self._write_json_immutable(
            self._task_artifacts(task_id) / slot_id / "reviewer-selection.json", selection
        )
        artifact = self.store.record_artifact(
            artifact_id=f"review-selection-{slot_id}", task_id=task_id, kind=SELECTION_KIND, stage="review",
            sha256=digest, path=str(path), payload=selection,
        )
        last_resort = selected.independence == SAME_FAMILY_LAST_RESORT
        reason = f"reviewer {selected.label} selected ({selected.independence})"
        if last_resort:
            reason += ": no independent reviewer was ready; the implementer's model reviews in a new thread"
        self.availability.append_task_event(
            task_id, "reviewer_selected", actor="supervisor",
            evidence=[self._artifact_evidence(artifact, "artifact")],
            details={"reason": reason, **selected.to_dict(), "slot": slot, "execution_id": slot_id,
                     "skipped": skipped},
        )
        return {**selection, "recorded": True}

    def _observe_reviewer_limit(
        self,
        chain: list[ReviewerCandidate],
        selection: Mapping[str, Any],
        normalized: Mapping[str, Any],
        artifact: Mapping[str, Any],
    ) -> str | None:
        """Record the reviewer's limit in the tracker (idempotent per result) and return its reset time, if known."""

        candidate = next((item for item in chain if item.provider == selection.get("provider")), None)
        if candidate is None or candidate.availability_key is None:
            return None
        raw = normalized.get("limit_signal")
        signal = LimitSignal.from_dict(raw) if isinstance(raw, Mapping) else LimitSignal(LimitKind.USAGE_WINDOW, None, "review_fallback")
        record = self.availability.get(*candidate.availability_key)
        # The adapter may have recorded this very limit already (the T3 adapter does, under the same key): observe it
        # again only when the tracker does not hold it yet, so the backoff count is not doubled.
        current = limited_until(self.availability, candidate, self.availability.now())
        if current is None or (signal.retry_at is not None and current < signal.retry_at):
            record = self.availability.observe_limit(
                candidate.availability_key[0], signal, account=candidate.availability_key[1],
                observation_key=str(artifact["id"]),
            )
        return record.to_dict()["retry_at"]

    def _no_reviewer_available(
        self,
        task: Mapping[str, Any],
        chain: list[ReviewerCandidate],
        tried: list[dict[str, Any]],
        skipped: list[dict[str, Any]],
        *,
        evidence: list[dict[str, Any]],
    ) -> str:
        """No candidate can take the step: BLOCKED (no task retry is spent) with a reason naming that, and the earliest
        known reset among the limited candidates as ``retry_at``."""

        task_id = str(task["task_id"])
        now = self.availability.now()
        resets = [
            until for until in (
                limited_until(self.availability, item, now) for item in chain
                if not credits_exhausted(self.availability, item)  # no reset: only a top-up ends it
            ) if until is not None
        ]
        retry_at = stamp(min(resets)) if resets else None
        reason = "no_reviewer_available" + (f":retry_at={retry_at}" if retry_at else "")
        if self.store.get_task(task_id)["state"] == TaskState.REVIEW.value:
            self.availability.append_task_event(
                task_id, "reviewer_unavailable", actor="supervisor", evidence=evidence,
                details={"reason": reason, "retry_at": retry_at, "skipped": skipped, "tried": tried},
            )
        return self._block(task, evidence=evidence, reason=reason)

    def _reserve_review_report(self, execution_id: str) -> Path:
        path = reserve_review_report(self.review_report_root)
        self._review_reports[execution_id] = path
        return path

    def _is_review_report(self, path: Path | str | None) -> bool:
        """``path`` is a review report destination under this supervisor's own report root."""

        if not is_review_report_path(path):
            return False
        root = self.review_report_root.resolve()
        return Path(os.path.normpath(str(path))).parent.parent == root

    def _review_request_path(self, bound: Path | str | None) -> Path:
        """The ``output_path`` of a review request rebuilt during recovery: the destination bound to the original
        invocation when it is one of this supervisor's report directories, otherwise (an earlier version's path inside
        the checkout, or no recorded invocation) a placeholder that is never written. Nothing in the checkout is resolved,
        so a repository entry at ``.orchid`` cannot make the request invalid."""

        if self._is_review_report(bound):
            return Path(os.path.normpath(str(bound)))
        return unreserved_review_report_path(self.review_report_root)

    def _check_review_report_path(self, report_path: str, bound: Path | None) -> None:
        """A persisted review result names either one of this supervisor's report directories or exactly the path its
        invocation was bound to (a result an earlier version wrote under the ticket's path)."""

        if self._is_review_report(report_path):
            return
        if bound is None or os.path.realpath(report_path) != os.path.realpath(bound):
            raise RuntimeError("persisted review report path does not match its invocation")

    def review_report_path(self, execution_id: str) -> Path:
        """The report destination reserved for the dispatch of review ``execution_id`` now in progress."""

        try:
            return self._review_reports[execution_id]
        except KeyError:
            raise RuntimeError(f"no review report destination is reserved for {execution_id!r}") from None

    def _bound_report_path(self, invocation_artifact_id: str) -> Path | None:
        """The ``output_path`` persisted with an invocation, if that invocation was recorded."""

        artifact = self.store.get_artifact(invocation_artifact_id)
        if artifact is None:
            return None
        value = self._read_json_hashed(Path(artifact["path"]), artifact["sha256"]).get("output_path")
        return Path(value) if isinstance(value, str) and value else None

    def _provider_request(
        self,
        task: Mapping[str, Any],
        *,
        execution_id: str,
        role: str,
        attempt: int,
        branch: str,
        worktree: Path,
        input_sha: str,
        candidate_sha: str | None,
        context_path: Path,
        packet: Mapping[str, Any],
        provider: str,
    ) -> ProviderRequest:
        worker = self._worker_input(
            task,
            execution_id=execution_id,
            timeout_seconds=self.provider_timeout_seconds,
            role=role,
            attempt=attempt,
            branch=branch,
            worktree=worktree,
            input_sha=input_sha,
            candidate_sha=candidate_sha,
            packet=packet,
        )
        return ProviderRequest(
            f"invoke-{execution_id}",
            worker,
            provider,
            # A review dispatch binds its own reserved destination outside the checkout (``_invoke_or_recover``); until
            # then the request names a placeholder there that is never created.
            output_path=(
                unreserved_review_report_path(self.review_report_root)
                if role == "review"
                else worktree / task["required_report"]["relative_path"]
            ),
        )

    def _worker_input(
        self,
        task: Mapping[str, Any],
        *,
        execution_id: str,
        timeout_seconds: float,
        role: str,
        attempt: int,
        branch: str,
        worktree: Path,
        input_sha: str,
        candidate_sha: str | None,
        packet: Mapping[str, Any],
    ) -> WorkerInput:
        deadline = datetime.now(UTC) + timedelta(seconds=timeout_seconds)
        return WorkerInput(
            execution_id=execution_id,
            task=task,
            repository_path=self.repo_path,
            worktree_path=worktree,
            context_packet=packet,
            permitted_tools=("filesystem.write", "process.run") if role != "review" else (),
            timeout_seconds=timeout_seconds,
            maximum_attempts=1,
            role=role,
            attempt=attempt,
            input_sha=input_sha,
            candidate_sha=candidate_sha,
            deadline_at=deadline.isoformat().replace("+00:00", "Z"),
            branch=branch,
        )

    def _invoke_configured_or_recover(
        self,
        task: Mapping[str, Any],
        *,
        attempt_id: str,
        execution_id: str,
        role: str,
        attempt: int,
        branch: str,
        worktree: Path,
        input_sha: str,
        candidate_sha: str | None,
        context_path: Path,
        packet: Mapping[str, Any],
        contributors: tuple[ContributorIdentity, ...],
    ) -> _ConfiguredCallOutcome:
        from supervisor.review_continuation import enforce_review_only
        continuation = enforce_review_only(self, task, role=role, execution=execution_id, candidate=candidate_sha)
        service = self.configured_execution
        assert service is not None
        task_id = str(task["task_id"])
        # Implementation and revision write the ticket's report path. A review report goes to a private directory the
        # supervisor reserves per dispatch outside every worktree; recovery reads the path persisted with the invocation.
        output_path: Path | None = (
            None if role == "review" else worktree / task["required_report"]["relative_path"]
        )
        artifacts = self.store.list_artifacts(task_id)
        result_artifacts = [
            artifact
            for artifact in artifacts
            if artifact["kind"] == "execution_result"
            and artifact["payload"].get("execution_id") == execution_id
        ]
        invocation_artifacts = [
            artifact
            for artifact in artifacts
            if artifact["kind"] == "provider_invocation"
            and artifact["payload"].get("execution_id") == execution_id
        ]
        snapshot_artifacts = [
            artifact
            for artifact in artifacts
            if artifact["kind"] == "configuration_snapshot"
            and artifact["payload"].get("execution_id") == execution_id
        ]
        result_invocation_ids = {
            artifact["payload"].get("invocation_id") for artifact in result_artifacts
        }
        unresolved_invocations = [
            artifact
            for artifact in invocation_artifacts
            if artifact["payload"].get("invocation_id") not in result_invocation_ids
        ]
        referenced_snapshot_ids = {
            artifact["payload"].get("snapshot_id")
            for artifact in (*invocation_artifacts, *result_artifacts)
        }
        interrupted_preparations = [
            artifact
            for artifact in snapshot_artifacts
            if artifact["id"] not in referenced_snapshot_ids
        ]
        if unresolved_invocations or interrupted_preparations:
            if self.offline_candidate is not None and role in {'implement', 'revise'}:
                recovered = self.offline_candidate.recover(self, task, execution_id)
                if recovered is not None:
                    return self._recover_configured_result(task, attempt_id=attempt_id,
                        execution_id=execution_id, role=role, attempt=attempt, branch=branch,
                        worktree=worktree, input_sha=input_sha, candidate_sha=candidate_sha,
                        packet=packet, output_path=output_path, artifact=recovered)
            preparation_artifact = (
                self.store.get_artifact(
                    unresolved_invocations[-1]["payload"]["snapshot_id"]
                )
                if unresolved_invocations
                else interrupted_preparations[-1]
            )
            if preparation_artifact is None:
                raise RuntimeError("persisted configured invocation snapshot is missing")
            snapshot = service.load_verified_snapshot(preparation_artifact["id"])
            worker = self._worker_input(
                task,
                execution_id=execution_id,
                timeout_seconds=float(snapshot.selection["timeout_seconds"]),
                role=role,
                attempt=attempt,
                branch=branch,
                worktree=worktree,
                input_sha=input_sha,
                candidate_sha=candidate_sha,
                packet=packet,
            )
            bound = (
                self._bound_report_path(f"invocation-{unresolved_invocations[-1]['payload']['invocation_id']}")
                if unresolved_invocations
                else None
            )
            request = service.provider_request_from_snapshot(
                snapshot,
                worker,
                output_path=self._review_request_path(bound) if role == "review" else bound or output_path,
            )
            target = selected_target_from_snapshot(snapshot)
            raw = ProviderExecutionResult(
                NormalizedOutcome.FAILED,
                AuditMetadata(
                    invocation_id=snapshot.invocation_id,
                    execution_id=execution_id,
                    provider=target.provider_alias,
                    provider_org=target.independence_group,
                    model=target.native_model_id,
                    model_class=request.model_class,
                    adapter_version="configured-recovery/v1",
                ),
                failure_reason=(
                    "invocation_outcome_missing_after_restart"
                    if unresolved_invocations
                    else "prepared_invocation_interrupted_before_dispatch"
                ),
            )
            normalized, result_artifact = self._persist_configured_result(
                task,
                attempt_id=attempt_id,
                request=request,
                result=raw,
                output=None,
                snapshot=snapshot,
                snapshot_artifact=preparation_artifact,
                target=target,
            )
            return _ConfiguredCallOutcome(
                normalized, None, result_artifact, uncertain=True
            )

        if result_artifacts:
            if self.offline_candidate is not None and role in {'implement', 'revise'}:
                persisted = self._read_json_hashed(Path(result_artifacts[-1]['path']), result_artifacts[-1]['sha256'])
                if persisted['status'] == 'succeeded':
                    recovered = self.offline_candidate.recover(self, task, execution_id)
                    if recovered is None or recovered['id'] != result_artifacts[-1]['id']:
                        raise CandidateError('candidate_route_recovery_completion_missing')
            recovered_result = self._recover_configured_result(
                task,
                attempt_id=attempt_id,
                execution_id=execution_id,
                role=role,
                attempt=attempt,
                branch=branch,
                worktree=worktree,
                input_sha=input_sha,
                candidate_sha=candidate_sha,
                packet=packet,
                output_path=output_path,
                artifact=result_artifacts[-1],
            )
            assert recovered_result.normalized is not None
            if (
                continuation is not None
                or recovered_result.normalized["status"] == "succeeded"
                or recovered_result.normalized["status"] == "cancelled"
                or recovered_result.normalized["failure_kind"]
                in {"worker_blocked", "worker_failed"}
            ):
                return recovered_result

        prior_failures, retry_context = self._configured_retry_history(
            task_id, execution_id
        )
        if continuation is not None:
            from supervisor.review_continuation import fresh_review_composition
            service.composition = fresh_review_composition(service.composition)
        while True:
            if not self._checkpoint():
                raise ClaimUnavailableError('provider dispatch stopped')
            # Failed invocations can report spend. Recheck before routing so a budget refusal
            # also takes precedence when the previous invocation used up the route's retries.
            budget_stop = self._block_for_budget(task, role)
            if budget_stop is not None:
                return _ConfiguredCallOutcome(None, None, None, budget_stop=budget_stop)
            if role == "review":
                # A fresh destination per dispatch, before anything of this invocation is persisted.
                output_path = self._reserve_review_report(execution_id)
            assert output_path is not None
            routing_request = service.routing_request(
                execution_id=execution_id,
                project_id=str(task["project_id"]),
                lifecycle_role=LifecycleRole(role),
                risk=str(task["risk"]),
                contributors=contributors,
                prior_failures=prior_failures,
                retry_context=retry_context,
                # A standing policy can pre-authorize escalation routes; without one this stays False.
                escalation_authorized=policy_gate.allows_escalation(self.store, str(task["project_id"])),
            )
            prepared = service.prepare_invocation(
                task_id=task_id,
                routing_request=routing_request,
                execution_local_environment={
                    "ORCHID_EXECUTION_ID": execution_id,
                    "ORCHID_INVOCATION_ROLE": role,
                },
            )
            if isinstance(prepared, RouteExhaustedDecision):
                return _ConfiguredCallOutcome(None, None, None, exhausted=prepared)
            blocked = self._policy_gate_provider_call(task, prepared, role, continuation)
            if blocked is not None:
                return blocked
            if continuation is not None:
                target = prepared.selected_target
                if (role != 'review' or self.offline_candidate is None
                        or target.provider_alias != 'deepseek_primary' or target.native_model_id != 'deepseek-flash'
                        or target.independence_group != 'deepseek_primary_organization'
                        or target.provider_family.value != 'deepseek' or target.adapter_alias != 'opencode_v1'
                        or target.billing_mode.value != 'api' or prepared.invocation_id != execution_id
                        or {c.snapshot_id for c in contributors} != {continuation['details']['contributor_snapshot_id']}
                        or any(_org_key(c.independence_group) == _org_key(target.independence_group) for c in contributors)):
                    raise CandidateError('review_continuation_selected_snapshot_invalid')
            worker = self._worker_input(
                task,
                execution_id=execution_id,
                timeout_seconds=prepared.effective_timeout,
                role=role,
                attempt=attempt,
                branch=branch,
                worktree=worktree,
                input_sha=input_sha,
                candidate_sha=candidate_sha,
                packet=packet,
            )
            if self.offline_candidate is not None:
                self.offline_candidate.validate_selection(self, task, prepared, worker)
                if role in {'implement', 'revise'}:
                    self.offline_candidate.prepare(self, task, prepared, worker)
            invocation_payload = {
                "contract_version": "1",
                "invocation_id": prepared.invocation_id,
                "execution_id": execution_id,
                "task_id": task_id,
                "role": role,
                "snapshot_id": prepared.snapshot.snapshot_id,
                "provider": prepared.selected_target.provider_alias,
                "model": prepared.selected_target.native_model_id,
                "cwd": str(worktree),
                "output_path": str(output_path),
                "deadline_at": worker.deadline_at,
                "context_path": str(context_path),
            }
            invocation_path, invocation_hash = self._write_json_immutable(
                self._task_artifacts(task_id)
                / execution_id
                / f"{prepared.invocation_id}-invocation.json",
                invocation_payload,
            )
            self.store.record_artifact(
                artifact_id=f"invocation-{prepared.invocation_id}",
                task_id=task_id,
                kind="provider_invocation",
                stage=role,
                sha256=invocation_hash,
                path=str(invocation_path),
                payload={
                    "invocation_id": prepared.invocation_id,
                    "execution_id": execution_id,
                    "snapshot_id": prepared.snapshot.snapshot_id,
                },
            )
            token = CancellationToken()
            self._register_token(execution_id, token)
            timer = None
            try:
                timer = self._admit_provider(task_id, role, prepared.invocation_id,
                                             prepared.selected_target.billing_mode.value, token)
                if token.cancelled:
                    raise ClaimUnavailableError('provider dispatch stopped')
                if self.offline_candidate is not None and role in {'implement', 'revise'}:
                    artifact = self.offline_candidate.invoke(self, task, prepared, worker, token)
                    return self._recover_configured_result(task, attempt_id=attempt_id,
                        execution_id=execution_id, role=role, attempt=attempt, branch=branch,
                        worktree=worktree, input_sha=input_sha, candidate_sha=candidate_sha,
                        packet=packet, output_path=output_path, artifact=artifact)
                invoked = service.invoke_prepared(
                    prepared,
                    worker,
                    output_path=output_path,
                    cancellation=token,
                )
            finally:
                if timer:
                    timer.cancel()
                self._unregister_token(execution_id)
            raw = invoked.provider_result
            normalized, result_artifact = self._persist_configured_result(
                task,
                attempt_id=attempt_id,
                request=invoked.provider_request,
                result=raw,
                output=raw.worker_output,
                snapshot=prepared.snapshot,
                snapshot_artifact=prepared.snapshot_artifact,
                target=prepared.selected_target,
            )
            if (
                continuation is not None
                or normalized["status"] == "succeeded"
                or normalized["status"] == "cancelled"
                or normalized["failure_kind"] in {"worker_blocked", "worker_failed"}
            ):
                return _ConfiguredCallOutcome(
                    normalized, raw.worker_output, result_artifact
                )
            prior_failures, retry_context = self._configured_retry_history(
                task_id, execution_id
            )

    def _recover_configured_result(
        self,
        task: Mapping[str, Any],
        *,
        attempt_id: str,
        execution_id: str,
        role: str,
        attempt: int,
        branch: str,
        worktree: Path,
        input_sha: str,
        candidate_sha: str | None,
        packet: Mapping[str, Any],
        output_path: Path | None,
        artifact: Mapping[str, Any],
    ) -> _ConfiguredCallOutcome:
        service = self.configured_execution
        assert service is not None
        snapshot_id = artifact["payload"].get("snapshot_id")
        if not isinstance(snapshot_id, str):
            raise RuntimeError("configured execution result has no snapshot reference")
        snapshot = service.load_verified_snapshot(snapshot_id)
        target = selected_target_from_snapshot(snapshot)
        payload = self._read_json_hashed(Path(artifact["path"]), artifact["sha256"])
        report = payload["worker_report"]
        # The report path bound to the original invocation (persisted before dispatch), so a result written by an earlier
        # version, or for a review dispatched to a reserved directory, is read where it was written.
        bound = self._bound_report_path(f"invocation-{snapshot.invocation_id}")
        if role == "review":
            self._check_review_report_path(report["path"], bound)
            output_path = self._review_request_path(report["path"])
        else:
            output_path = bound or output_path or Path(report["path"])
            if Path(report["path"]).resolve() != output_path.resolve():
                raise RuntimeError("persisted configured worker report path mismatch")
        worker = self._worker_input(
            task,
            execution_id=execution_id,
            timeout_seconds=target.timeout_seconds,
            role=role,
            attempt=attempt,
            branch=branch,
            worktree=worktree,
            input_sha=input_sha,
            candidate_sha=candidate_sha,
            packet=packet,
        )
        request = service.provider_request_from_snapshot(
            snapshot, worker, output_path=output_path
        )
        if any(
            (
                payload.get("invocation_id") != snapshot.invocation_id,
                payload.get("execution_id") != execution_id,
                payload.get("task_id") != task["task_id"],
                payload.get("role") != role,
                payload.get("provider") != target.provider_alias,
                payload.get("provider_org") != target.independence_group,
                payload.get("model") != target.native_model_id,
            )
        ):
            raise RuntimeError("persisted configured execution result identity mismatch")
        output = None
        if report["schema_valid"]:
            output = validate_worker_output(
                self._read_json_hashed(Path(report["path"]), report["sha256"]),
                request,
            )
        execution = self._execution_by_external_id(
            str(task["task_id"]), snapshot.invocation_id, required=False
        )
        if execution is None:
            execution = self.store.record_execution(
                str(task["task_id"]),
                attempt_id,
                role=role,
                status=payload["status"],
                provider=target.provider_alias,
                provider_org=target.independence_group,
                model=target.native_model_id,
                external_id=snapshot.invocation_id,
                input_sha=input_sha,
                output_sha=payload["observed_head_sha"],
                metadata={
                    "execution_result_id": payload["execution_result_id"],
                    "execution_result_path": str(artifact["path"]),
                    "execution_result_sha256": artifact["sha256"],
                    "worker_report_path": report["path"],
                    "failure_kind": payload["failure_kind"],
                },
                started_at=payload["started_at"],
                finished_at=payload["finished_at"],
                expected_state=('REVIEW' if role == 'review' else 'RUNNING') if payload['status'] == 'succeeded' else None,
            )
        # The hashed result is the source of truth: re-announce its cost if a crash lost the event (idempotent).
        self._announce_cost(
            str(task["task_id"]), invocation_id=snapshot.invocation_id, role=role,
            provider=target.provider_alias, model_alias=target.model_alias,
            usage=payload.get("usage") or {}, artifact=artifact,
        )
        snapshot_artifact = self.store.get_artifact(snapshot.snapshot_id)
        if snapshot_artifact is None:
            raise RuntimeError("configured recovery snapshot artifact is missing")
        service.attach_verified_snapshot(execution["id"], snapshot, snapshot_artifact)
        return _ConfiguredCallOutcome(dict(payload), output, dict(artifact))

    def _persist_configured_result(
        self,
        task: Mapping[str, Any],
        *,
        attempt_id: str,
        request: ProviderRequest,
        result: ProviderExecutionResult,
        output: WorkerOutput | None,
        snapshot: Any,
        snapshot_artifact: Mapping[str, Any],
        target: Any,
        candidate_completion: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        service = self.configured_execution
        assert service is not None
        task_id = str(task["task_id"])
        normalized = self._normalized_payload(
            task,
            request,
            result,
            output,
            provider=target.provider_alias,
            provider_org=target.independence_group,
            model=target.native_model_id,
            adapter_version=f"configured:{target.adapter_alias}",
        )
        if candidate_completion is not None:
            normalized['candidate_completion'] = dict(candidate_completion)
        result_path, result_hash = self._write_json_immutable(
            self._task_artifacts(task_id)
            / request.worker.execution_id
            / f"{request.invocation_id}-execution-result.json",
            normalized,
        )
        def commit_result() -> dict[str, Any]:
            # The result artifact and its cost event commit in one transaction, so a crash cannot keep the reported
            # usage in the hashed result and lose the event. Recovery also reconciles it (see _announce_cost).
            recorded = self.store.record_artifact(
                artifact_id=f"execution-result-{request.invocation_id}",
                task_id=task_id,
                kind="execution_result",
                stage=request.worker.role,
                git_sha=normalized["observed_head_sha"],
                sha256=result_hash,
                path=str(result_path),
                payload={
                    "status": normalized["status"],
                    "failure_kind": normalized["failure_kind"],
                    "execution_id": request.worker.execution_id,
                    "invocation_id": request.invocation_id,
                    "snapshot_id": snapshot.snapshot_id,
                    **(
                        {"provider": normalized["provider"], "limit_signal": normalized["limit_signal"]}
                        if "limit_signal" in normalized
                        else {}
                    ),
                },
            )
            self._announce_cost(
                task_id, invocation_id=request.invocation_id, role=request.worker.role,
                provider=target.provider_alias, model_alias=target.model_alias,
                usage=normalized["usage"], artifact=recorded,
            )
            return recorded

        artifact = self.store.atomically(commit_result)
        execution = self._execution_by_external_id(
            task_id, request.invocation_id, required=False
        )
        if execution is None:
            execution = self.store.record_execution(
                task_id,
                attempt_id,
                role=request.worker.role,
                status=normalized["status"],
                provider=target.provider_alias,
                provider_org=target.independence_group,
                model=target.native_model_id,
                external_id=request.invocation_id,
                input_sha=request.worker.input_sha,
                output_sha=normalized["observed_head_sha"],
                metadata={
                    "execution_result_id": normalized["execution_result_id"],
                    "execution_result_path": str(result_path),
                    "execution_result_sha256": result_hash,
                    "worker_report_path": normalized["worker_report"]["path"],
                    "failure_kind": normalized["failure_kind"],
                },
                started_at=normalized["started_at"],
                finished_at=normalized["finished_at"],
                expected_claim_owner=request.worker.execution_id if candidate_completion is not None else None,
                expected_state=('REVIEW' if request.worker.role == 'review' else 'RUNNING') if normalized['status'] == 'succeeded' else None,
            )
        service.attach_verified_snapshot(execution["id"], snapshot, snapshot_artifact)
        return normalized, artifact

    def _announce_cost(
        self, task_id: str, *, invocation_id: str, role: str, provider: str, model_alias: str,
        usage: Mapping[str, Any], artifact: Mapping[str, Any],
    ) -> None:
        """Append the ``cost_recorded`` event for a provider-reported dollar figure, idempotently.

        Only a figure the provider itself reported, finite and non-negative: never an estimate, never a zero standing
        in for "unknown". Configured invocations record the model alias.
        """

        usd = usage.get("cost_usd")
        if (
            not usage.get("provider_reported")
            or isinstance(usd, bool)
            or not isinstance(usd, (int, float))
            or not math.isfinite(usd)
            or usd < 0
        ):
            return
        self.store.append_event_once(
            task_id=task_id,
            event_type="cost_recorded",
            dedup_key=invocation_id,
            details={
                "usd": float(usd),
                "input_tokens": int(usage.get("input_tokens") or 0),
                "output_tokens": int(usage.get("output_tokens") or 0),
                "provider": provider,
                "model": model_alias,
                "role": role,
            },
            evidence=[self._artifact_evidence(artifact, "execution_result")],
        )

    def _configured_retry_history(
        self, task_id: str, execution_id: str
    ) -> tuple[tuple[PriorFailure, ...], RetryContext]:
        records = []
        for execution in self.store.list_executions(task_id):
            metadata = execution["metadata"]
            snapshot = metadata.get("configuration_snapshot")
            if not isinstance(snapshot, Mapping) or snapshot.get("execution_id") != execution_id:
                continue
            records.append((execution, snapshot))
        counts: dict[str, int] = {}
        failures: list[PriorFailure] = []
        selected_aliases: list[str] = []
        for execution, snapshot in records:
            selection = snapshot["selection"]
            alias = str(selection["candidate_alias"])
            counts[alias] = counts.get(alias, 0) + 1
            selected_aliases.append(alias)
            if execution["status"] == "succeeded":
                continue
            failures.append(
                PriorFailure(
                    candidate_alias=alias,
                    failure_kind=self._routing_failure_kind(
                        execution["metadata"].get("failure_kind")
                    ),
                    candidate_invocation_number=int(
                        snapshot["retry_context"]["selected_candidate_invocation_number"]
                    ),
                    candidate_index=int(selection["candidate_index"]),
                    known_terminal=True,
                )
            )
        switches = sum(
            1
            for previous, current in zip(selected_aliases, selected_aliases[1:])
            if previous != current
        )
        return tuple(failures), RetryContext(counts, switches, len(records))

    @staticmethod
    def _routing_failure_kind(failure_kind: Any) -> RoutingReasonCode:
        return {
            "timeout": RoutingReasonCode.TIMEOUT,
            "provider_quota": RoutingReasonCode.CAPACITY_EXHAUSTED,
            "provider_unavailable": RoutingReasonCode.UNAVAILABLE,
            "cancelled": RoutingReasonCode.TRANSIENT_FAILURE,
            "invalid_output": RoutingReasonCode.TRANSIENT_FAILURE,
        }.get(str(failure_kind), RoutingReasonCode.TRANSIENT_FAILURE)

    @staticmethod
    def _per_call_grant_present(offline_candidate: Any, continuation: Any) -> bool:
        """A per-call grant is attached to this run: a restricted-trial authorization or an operator
        review-continuation authorization. Those are verified by their own code paths; here they only
        decide whether a call outside the standing policy may still proceed."""

        return continuation is not None or getattr(offline_candidate, "authorization", None) is not None

    def _policy_gate_provider_call(
        self, task: Mapping[str, Any], prepared: Any, role: str, continuation: Any
    ) -> _ConfiguredCallOutcome | None:
        """Standing policy first, per-call grant as the fallback; ``None`` means go ahead."""

        project_id = str(task["project_id"])
        request = policy_gate.provider_call_request(
            prepared.selected_target, escalation=bool(prepared.routing_request.escalation_authorized)
        )
        result = policy_gate.authorize(
            self.store, project_id, request,
            per_call_grant=self._per_call_grant_present(self.offline_candidate, continuation),
        )
        if not result.needs_artifact:
            return None
        artifact = policy_gate.record_authorization(
            self.store, task_id=str(task["task_id"]), artifact_id=f"policy-authorization-{prepared.invocation_id}",
            stage=role, result=result,
            subject={"kind": "provider_call", "role": role, "engine": request.engine, "provider": request.provider,
                     "billing_mode": request.billing_mode, "invocation_id": prepared.invocation_id},
        )
        if result.permitted:
            return None
        return _ConfiguredCallOutcome(
            None, None, artifact,
            policy_blocked="policy_grant_required:" + ",".join(result.decision.reasons),
        )

    def _handle_route_exhaustion(
        self, task: Mapping[str, Any], decision: RouteExhaustedDecision
    ) -> str:
        task_id = str(task["task_id"])
        current = self.store.get_task(task_id)["state"]
        if current == TaskState.CANCELLED.value:
            return "STOP_ALL"
        action_name = decision.on_exhausted_action.value
        payload = {
            "contract_version": "1",
            "task_id": task_id,
            "logical_role": decision.logical_role.value,
            "exhausted_action": action_name,
            "candidate_trace": to_primitive(decision.candidate_evaluation),
            "reason_codes": sorted(
                {
                    reason.value
                    for evaluation in decision.candidate_evaluation
                    for reason in evaluation.reason_codes
                }
            ),
            "recovery_required": decision.recovery_required,
        }
        content = canonical_json_bytes(payload)
        artifact = self.store.record_artifact(
            artifact_id=f"routing-exhausted-{sha256_hex(content)}",
            task_id=task_id,
            kind="routing_decision",
            stage=str(self.store.get_task(task_id)["state"]).lower(),
            sha256=sha256_hex(content),
            payload=payload,
        )
        target = {
            "provider_wait": TaskState.PROVIDER_WAIT,
            "block": TaskState.BLOCKED,
            "escalate": TaskState.ESCALATED,
        }[action_name]
        action_kind = "BLOCK_TASK" if target is TaskState.BLOCKED else "FAIL_TASK"
        reason = f"route_exhausted:{decision.logical_role.value}:{action_name}"
        action = self._plan_action(
            task_id,
            kind=action_kind,
            from_state=current,
            to_state=target.value,
            input_key=artifact["id"],
            reason_code=reason,
            evidence=[self._artifact_evidence(artifact, "execution_result")],
            details=payload,
        )
        waits: list[tuple[str, str]] = []
        if target is TaskState.PROVIDER_WAIT:
            # The route is exhausted: if the tracker knows which providers are limited, the
            # reconciler can wake this task when they recover. Registered before the transition,
            # so a crash in between leaves a RUNNING task with a wait row, never the reverse.
            self._observe_attempt_limits(task_id)
            waits = self.availability.register_waits_for_unavailable(task_id)
        transitioned = self.store.transition_task(
            task_id,
            target,
            evidence=[self._artifact_evidence(artifact, "execution_result")],
            reason=reason,
            unless_stopped=True,
        )
        if transitioned['state'] != target.value:
            self.store.finish_action(action['idempotency_key'], status='failed', details={'outcome': 'STOP_ALL'})
            return 'STOP_ALL'
        self.store.finish_action(action["idempotency_key"])
        if waits:
            self.availability.append_task_event(
                task_id, "provider_wait", actor="supervisor",
                evidence=[self._artifact_evidence(artifact, "execution_result")],
                details={
                    "cause": "route_exhausted",
                    "waiting_on": [
                        {
                            "provider": p,
                            "account": a,
                            "status": record.status.value,
                            "retry_at": record.to_dict()["retry_at"],
                            "next_probe_at": record.to_dict()["next_probe_at"],
                        }
                        for p, a in waits
                        for record in [self.availability.get(p, a)]
                    ],
                },
            )
        self._after_transition(target)
        return reason

    def _observe_attempt_limits(self, task_id: str) -> None:
        """Feed the current attempt's stored provider-limit result into the availability tracker.

        In configured execution a limit is first persisted as an ordinary failed execution result
        and only then (once routing has no other candidate) surfaces as route exhaustion. Idempotent
        per result artifact. Only the current attempt's results count, so an older limit is never
        replayed over a newer observation.
        """

        attempts = self.store.get_task(task_id)["attempts"]
        if not attempts:
            return
        execution_id = self._implementation_execution_id(task_id, int(attempts[-1]["attempt_number"]))
        limited = [
            artifact
            for artifact in self.store.list_artifacts(task_id)
            if artifact["kind"] == "execution_result"
            and artifact["payload"].get("execution_id") == execution_id
            and "limit_signal" in artifact["payload"]
        ]
        if limited:
            artifact = limited[-1]
            self.availability.observe_limit(
                str(artifact["payload"]["provider"]),
                LimitSignal.from_dict(artifact["payload"]["limit_signal"]),
                account=DEFAULT_ACCOUNT,
                observation_key=str(artifact["id"]),
            )

    def _park_for_provider_limit(
        self,
        task: Mapping[str, Any],
        normalized: Mapping[str, Any],
        artifact: Mapping[str, Any],
    ) -> str | None:
        """Turn a provider limit into ``RUNNING -> PROVIDER_WAIT``; ``None`` if this is not one.

        Records the limit in the availability tracker first, then the wait, then the transition.
        Each step is idempotent for the same execution result, so a crash anywhere in between is
        repaired by the normal restart path replaying the stored result. The attempt does not
        consume a task retry. Review-only continuation never parks (no writer scheduling).
        """

        if normalized.get("failure_kind") != "provider_quota" or "limit_signal" not in normalized:
            return None
        task_id = str(task["task_id"])
        if self.store.review_continuation(task_id) is not None:
            return None
        current = self.store.get_task(task_id)["state"]
        if current == TaskState.CANCELLED.value:
            return "STOP_ALL"
        if current != TaskState.RUNNING.value:
            return None
        provider = str(normalized["provider"])
        signal = LimitSignal.from_dict(normalized["limit_signal"])
        evidence = [self._artifact_evidence(artifact, "execution_result")]
        if signal.kind is LimitKind.CREDITS_EXHAUSTED:
            self._announce_credits_exhausted(task_id, normalized, artifact, None)
        return self._park_waiting_on(task_id, provider, signal, observation_key=str(artifact["id"]), evidence=evidence)

    def _park_waiting_on(
        self, task_id: str, provider: str, signal: LimitSignal, *, observation_key: str, evidence: list[dict[str, Any]]
    ) -> str:
        """Record ``signal`` for ``provider`` (idempotent per ``observation_key``), wait on it and park the task."""

        record = self.availability.observe_limit(
            provider, signal, account=DEFAULT_ACCOUNT, observation_key=observation_key
        )
        self.availability.register_wait(task_id, provider, DEFAULT_ACCOUNT)
        reason = f"provider_wait:{provider}:{record.status.value}"
        transitioned = self.store.transition_task(
            task_id, TaskState.PROVIDER_WAIT, evidence=evidence, reason=reason, unless_stopped=True
        )
        if transitioned["state"] != TaskState.PROVIDER_WAIT.value:
            return "STOP_ALL"
        self.availability.append_task_event(
            task_id, "provider_wait", actor="supervisor", evidence=evidence,
            details={
                "provider": provider,
                "account": DEFAULT_ACCOUNT,
                "status": record.status.value,
                "limit_kind": signal.kind.value,
                "retry_at": record.to_dict()["retry_at"],
                "next_probe_at": record.to_dict()["next_probe_at"],
                "source": signal.source,
            },
        )
        self._after_transition(TaskState.PROVIDER_WAIT)
        return reason

    def _handle_uncertain_invocation(
        self, task: Mapping[str, Any], artifact: Mapping[str, Any]
    ) -> str:
        task_id = str(task["task_id"])
        current = self.store.get_task(task_id)["state"]
        if current == TaskState.CANCELLED.value:
            return "STOP_ALL"
        reason = "uncertain_provider_invocation"
        if self.store.review_continuation(task_id) is not None:
            return self._block(task, evidence=[self._artifact_evidence(artifact, 'execution_result')], reason=reason)
        action = self._plan_action(
            task_id,
            kind="FAIL_TASK",
            from_state=current,
            to_state=TaskState.ESCALATED.value,
            input_key=str(artifact["id"]),
            reason_code=reason,
            evidence=[self._artifact_evidence(artifact, "execution_result")],
        )
        transitioned = self.store.transition_task(
            task_id,
            TaskState.ESCALATED,
            evidence=[self._artifact_evidence(artifact, "execution_result")],
            reason=reason,
            unless_stopped=True,
        )
        if transitioned['state'] != TaskState.ESCALATED.value:
            self.store.finish_action(action['idempotency_key'], status='failed', details={'outcome': 'STOP_ALL'})
            return 'STOP_ALL'
        self.store.finish_action(action["idempotency_key"])
        self._after_transition(TaskState.ESCALATED)
        return reason

    def _invoke_or_recover(
        self,
        task: Mapping[str, Any],
        *,
        attempt_id: str,
        request: ProviderRequest,
    ) -> tuple[dict[str, Any], WorkerOutput | None, dict[str, Any]]:
        task_id = str(task["task_id"])

        def announce_cost(result: Mapping[str, Any], artifact: Mapping[str, Any]) -> None:
            self._announce_cost(
                task_id, invocation_id=request.invocation_id, role=request.worker.role,
                provider=result["provider"], model_alias=result["model"],
                usage=result.get("usage") or {}, artifact=artifact,
            )

        artifact_id = f"execution-result-{request.worker.execution_id}"
        existing = self.store.get_artifact(artifact_id)
        if existing is not None:
            expected_result_path = (
                self._task_artifacts(task_id)
                / request.worker.execution_id
                / "execution-result.json"
            ).resolve()
            if Path(existing["path"]).resolve() != expected_result_path:
                raise RuntimeError("persisted execution result path does not match its invocation")
            payload = self._read_json_hashed(expected_result_path, existing["sha256"])
            if (
                payload.get("invocation_id") != request.invocation_id
                or payload.get("execution_id") != request.worker.execution_id
                or payload.get("task_id") != task_id
                or payload.get("role") != request.worker.role
            ):
                raise RuntimeError("persisted execution result identity does not match recovery request")
            output = None
            report_path = payload["worker_report"]["path"]
            # Read the report where the original invocation was told to write it (an earlier version's path, or this
            # review's reserved directory), not where this request would put a new one.
            bound = self._bound_report_path(f"invocation-{request.worker.execution_id}")
            if request.worker.role == "review":
                self._check_review_report_path(report_path, bound)
                request = _replace(request, output_path=self._review_request_path(report_path))
            else:
                request = _replace(request, output_path=bound or Path(report_path))
                if Path(report_path).resolve() != Path(request.output_path):
                    raise RuntimeError("persisted worker report path does not match recovery request")
            if payload["worker_report"]["schema_valid"]:
                report_payload = self._read_json_hashed(
                    Path(report_path), payload["worker_report"]["sha256"]
                )
                output = validate_worker_output(report_payload, request)
            announce_cost(payload, existing)
            return payload, output, existing

        prior_invocation = self.store.get_artifact(f"invocation-{request.worker.execution_id}")
        if prior_invocation is not None:
            invocation_payload = self._read_json_hashed(
                Path(prior_invocation["path"]), prior_invocation["sha256"]
            )
            if invocation_payload.get("invocation_id") != request.invocation_id:
                raise RuntimeError("persisted invocation identity does not match recovery request")
            bound_output = invocation_payload.get("output_path")
            if request.worker.role == "review":
                request = _replace(request, output_path=self._review_request_path(bound_output))
            elif isinstance(bound_output, str):
                request = _replace(request, output_path=Path(bound_output))
            identity = self.gateway.identity(request.provider_name)
            audit = (
                AuditMetadata.for_request(request, identity)
                if identity is not None
                else AuditMetadata(
                    request.invocation_id,
                    request.worker.execution_id,
                    request.provider_name,
                    "unconfigured",
                    "unconfigured",
                    request.model_class,
                    "none",
                )
            )
            # A remote worker of this invocation (a T3 thread) may still be running after the restart: it is interrupted and
            # confirmed stopped before the attempt counts as failed; otherwise the attempt needs a human (BLOCKED).
            stopped = confirm_remote_runs_stopped(
                self.store, task_id, self.remote_run_prober, stage=request.worker.role,
                execution_ids=[request.worker.execution_id],
            )
            raw = ProviderExecutionResult(
                NormalizedOutcome.FAILED if stopped else NormalizedOutcome.NEEDS_HUMAN,
                audit,
                failure_reason="invocation_outcome_missing_after_restart" if stopped else "remote_run_unconfirmed",
                # Surfaced (execution result, BLOCKED reason) only when a human is needed: why the attempt is held.
                failure_code=None if stopped else "remote_run_unconfirmed",
            )
            output = None
            normalized = self._normalized_payload(task, request, raw, output)
        else:
            if request.worker.role == "review":
                request = _replace(
                    request,
                    output_path=self._reserve_review_report(request.worker.execution_id),
                )
            invocation_path, invocation_hash = self._write_json_immutable(
                self._task_artifacts(task_id) / request.worker.execution_id / "invocation.json",
                {
                    "contract_version": "1",
                    "invocation_id": request.invocation_id,
                    "execution_id": request.worker.execution_id,
                    "task_id": task_id,
                    "role": request.worker.role,
                    "provider": request.provider_name,
                    "model_class": request.model_class,
                    "cwd": str(request.worker.worktree_path),
                    "output_path": str(request.output_path),
                    "deadline_at": request.worker.deadline_at,
                },
            )
            self.store.record_artifact(
                artifact_id=f"invocation-{request.worker.execution_id}",
                task_id=task_id,
                kind="provider_invocation",
                stage=request.worker.role,
                sha256=invocation_hash,
                path=str(invocation_path),
                payload={"invocation_id": request.invocation_id},
            )
            others = {
                str(run["execution_id"]) for run in unresolved_remote_runs(self.store, task_id)
            } - {request.worker.execution_id}
            if others and not confirm_remote_runs_stopped(
                self.store, task_id, self.remote_run_prober, stage=request.worker.role, execution_ids=others
            ):
                # Never a second worker beside one that may still run: no dispatch, a result that needs a human.
                identity = self.gateway.identity(request.provider_name)
                raw = ProviderExecutionResult(
                    NormalizedOutcome.NEEDS_HUMAN,
                    AuditMetadata.for_request(request, identity) if identity is not None else AuditMetadata(
                        request.invocation_id, request.worker.execution_id, request.provider_name,
                        "unconfigured", "unconfigured", request.model_class, "none",
                    ),
                    failure_reason="remote_run_unconfirmed",
                    failure_code="remote_run_unconfirmed",
                )
            else:
                token = CancellationToken()
                self._register_token(request.worker.execution_id, token)
                timer = None
                try:
                    if self.budget_guard is not None or isinstance(self.gateway, ProviderGateway):
                        timer = self._admit_provider(task_id, request.worker.role, request.invocation_id,
                                                     self.gateway.billing_mode(request.provider_name), token,
                                                     request.provider_name)
                    if token.cancelled:
                        raise ClaimUnavailableError('provider dispatch stopped')
                    raw = self.gateway.invoke(request, token)
                finally:
                    if timer:
                        timer.cancel()
                    self._unregister_token(request.worker.execution_id)
            output = raw.worker_output
            normalized = self._normalized_payload(task, request, raw, output)

        result_path, result_hash = self._write_json_immutable(
            self._task_artifacts(task_id) / request.worker.execution_id / "execution-result.json",
            normalized,
        )

        def commit_result() -> dict[str, Any]:
            recorded = self.store.record_artifact(
                artifact_id=artifact_id,
                task_id=task_id,
                kind="execution_result",
                stage=request.worker.role,
                git_sha=normalized["observed_head_sha"],
                sha256=result_hash,
                path=str(result_path),
                payload={"status": normalized["status"], "failure_kind": normalized["failure_kind"]},
            )
            announce_cost(normalized, recorded)
            return recorded

        artifact = self.store.atomically(commit_result)
        if self._execution_by_external_id(task_id, request.invocation_id, required=False) is None:
            self.store.record_execution(
                task_id,
                attempt_id,
                role=request.worker.role,
                status=normalized["status"],
                provider=normalized["provider"],
                provider_org=normalized["provider_org"],
                model=normalized["model"],
                external_id=request.invocation_id,
                input_sha=request.worker.input_sha,
                output_sha=normalized["observed_head_sha"],
                metadata={
                    "execution_result_id": normalized["execution_result_id"],
                    "execution_result_path": str(result_path),
                    "execution_result_sha256": result_hash,
                    "worker_report_path": normalized["worker_report"]["path"],
                    "failure_kind": normalized["failure_kind"],
                },
                started_at=normalized["started_at"],
                finished_at=normalized["finished_at"],
                expected_state=('REVIEW' if request.worker.role == 'review' else 'RUNNING') if normalized['status'] == 'succeeded' else None,
            )
        return normalized, output, artifact

    def _normalized_payload(
        self,
        task: Mapping[str, Any],
        request: ProviderRequest,
        result: ProviderExecutionResult | None,
        output: WorkerOutput | None,
        *,
        provider: str | None = None,
        provider_org: str | None = None,
        model: str | None = None,
        adapter_version: str | None = None,
        recovered: bool = False,
    ) -> dict[str, Any]:
        execution_dir = self._task_artifacts(str(task["task_id"])) / request.worker.execution_id
        stdout = result.stdout_path if result is not None else None
        stderr = result.stderr_path if result is not None else None
        if stdout is None:
            stdout, _ = self._write_bytes_immutable(execution_dir / "stdout.log", b"")
        if stderr is None:
            stderr, _ = self._write_bytes_immutable(execution_dir / "stderr.log", b"")
        status_map = {
            NormalizedOutcome.SUCCESS: ("succeeded", None),
            NormalizedOutcome.TIMEOUT: ("timed_out", "timeout"),
            NormalizedOutcome.CANCELLED: ("cancelled", "cancelled"),
            NormalizedOutcome.INVALID_OUTPUT: ("invalid_output", "invalid_output"),
            NormalizedOutcome.NEEDS_HUMAN: ("provider_failed", "provider_unavailable"),
            NormalizedOutcome.RATE_LIMITED: ("provider_failed", "provider_quota"),
            NormalizedOutcome.SESSION_LIMIT: ("provider_failed", "provider_quota"),
            NormalizedOutcome.FAILED: ("provider_failed", "unknown_provider_failure"),
        }
        status, failure_kind = ("succeeded", None) if recovered else status_map[result.outcome]  # type: ignore[union-attr]
        if result is not None and result.failure_reason in {"worker_blocked", "worker_failed"}:
            status = "provider_failed"
            failure_kind = result.failure_reason
        report_path = Path(request.output_path)
        report_hash = self.verifier.file_sha256(report_path) if report_path.is_file() else None
        observed_head = output.head_sha if output is not None else None
        audit = result.audit if result is not None else None
        limit_signal = None
        if failure_kind == "provider_quota" and result is not None:
            limit_signal = result.limit_signal or LimitSignal(
                LimitKind.RATE_LIMIT
                if result.outcome is NormalizedOutcome.RATE_LIMITED
                else LimitKind.USAGE_WINDOW,
                None,
                "adapter_status",
            )
        failure_facts: dict[str, Any] = {}
        if status != "succeeded" and result is not None and result.failure_code:
            # The adapter's safe code (``t3_version_not_pinned``, ``t3_thread_may_be_running``...) and its bounded detail:
            # the owner's answer to "why", which ``failure_kind`` (a routing class) does not carry. Never native text. Only
            # adapters that opt in set ``failure_code``; every other result (and one rebuilt from an older record during
            # recovery) keeps the exact bytes earlier versions wrote, which the immutable writer compares.
            failure_facts["failure_reason"] = result.failure_code
            if result.failure_detail:
                failure_facts["failure_detail"] = dict(result.failure_detail)
        started_at = audit.started_at if audit else datetime.now(UTC).isoformat().replace("+00:00", "Z")
        finished_at = audit.finished_at if audit and audit.finished_at else datetime.now(UTC).isoformat().replace("+00:00", "Z")
        return {
            "contract_version": "1",
            "execution_result_id": f"result-{request.worker.execution_id}",
            "invocation_id": request.invocation_id,
            "execution_id": request.worker.execution_id,
            "task_id": task["task_id"],
            "role": request.worker.role,
            "attempt": request.worker.attempt,
            "status": status,
            "failure_kind": failure_kind,
            **failure_facts,
            "provider": provider or audit.provider,
            "provider_org": provider_org or audit.provider_org,
            "model": model or audit.model,
            "model_class": request.model_class,
            "adapter_version": adapter_version or audit.adapter_version,
            "started_at": started_at,
            "finished_at": finished_at,
            "exit_code": 0 if recovered else result.exit_code,
            "input_sha": request.worker.input_sha,
            "observed_head_sha": observed_head,
            "worker_report": {
                "path": str(report_path),
                "sha256": report_hash,
                "schema_valid": output is not None,
            },
            "stdout": {"path": str(stdout), "sha256": self.verifier.file_sha256(stdout)},
            "stderr": {"path": str(stderr), "sha256": self.verifier.file_sha256(stderr)},
            "usage": {
                "input_tokens": 0 if result is None else result.usage.input_tokens,
                "output_tokens": 0 if result is None else result.usage.output_tokens,
                "cost_usd": None if result is None else result.usage.cost_usd,
                "provider_reported": False if result is None else result.usage.provider_reported,
            },
            "recovered": recovered,
            **({"limit_signal": limit_signal.to_dict()} if limit_signal is not None else {}),
        }

    def _validate_findings(
        self,
        task: Mapping[str, Any],
        execution_id: str,
        candidate_sha: str,
        findings: tuple[Mapping[str, Any], ...],
        *, legacy_t3: bool = False,
    ) -> list[dict[str, Any]]:
        required = {
            "contract_version",
            "finding_id",
            "task_id",
            "review_execution_id",
            "candidate_sha",
            "severity",
            "blocking",
            "category",
            "file",
            "line",
            "summary",
            "evidence",
            "required_change",
            "acceptance_test",
        }
        normalized: list[dict[str, Any]] = []
        recovered = False
        for index, raw in enumerate(findings, 1):
            # Old T3 reports used this exact shorthand. Never overwrite supplied identities
            # or approve a candidate on the basis of a reconstructed review.
            if legacy_t3 and set(raw) == {"path", "line", "severity", "blocking", "description"}:
                path, description = raw["path"], raw["description"]
                if not (isinstance(path, str) and path.strip() and isinstance(description, str)
                        and description.strip() and type(raw["line"]) is int and isinstance(raw["blocking"], bool)):
                    raise ValueError("invalid legacy finding")
                severity = {"high": "major", "medium": "minor", "low": "nit"}.get(raw["severity"])
                if severity is None:
                    raise ValueError("invalid legacy severity")
                raw = dict(contract_version="1", finding_id=f"legacy-{index}", task_id=task["task_id"],
                           review_execution_id=execution_id, candidate_sha=candidate_sha, severity=severity,
                           blocking=raw["blocking"], category="tests" if path.endswith("_test.go") else "correctness",
                           file=path, line=raw["line"], summary=description, evidence=description,
                           required_change="Address the reported defect within ticket scope.",
                           acceptance_test="Add a regression test for the reported behavior.")
                recovered = True
            missing = required - set(raw)
            if missing:
                raise ValueError(f"review finding missing fields: {', '.join(sorted(missing))}")
            finding = dict(raw)
            if (
                finding["contract_version"] != "1"
                or finding["task_id"] != task["task_id"]
                or finding["review_execution_id"] != execution_id
                or finding["candidate_sha"] != candidate_sha
            ):
                raise ValueError("review finding identity does not match the review request")
            if finding["severity"] not in {"critical", "major", "minor", "nit"}:
                raise ValueError("review finding has an unknown severity")
            if finding["category"] not in {
                "correctness",
                "security",
                "tests",
                "scope",
                "interface",
                "maintainability",
                "documentation",
            }:
                raise ValueError("review finding has an unknown category")
            if finding["severity"] in {"critical", "major"}:
                finding["blocking"] = True
            if not isinstance(finding["blocking"], bool) or not finding["file"]:
                raise ValueError("review finding blocking and file fields are invalid")
            normalized.append(finding)
        if recovered and not any(f["blocking"] for f in normalized):
            raise ValueError("legacy findings require a fresh review before approval")
        return normalized

    def _retry_or_block(
        self,
        task: Mapping[str, Any],
        *,
        evidence: list[dict[str, Any]],
        reason: str,
        block_note: str = "",
    ) -> str:
        """``block_note`` (``_failure_note``: the opted-in adapter's safe code, else empty) is appended to the reason only
        when the task is blocked, so the owner sees why; a RETRYABLE reason stays as it was."""

        durable = self.store.get_task(str(task["task_id"]))
        if durable["state"] == TaskState.CANCELLED.value:
            return "STOP_ALL"
        if self.store.review_continuation(str(task['task_id'])) is not None:
            return self._block(task, evidence=evidence, reason='review_continuation:' + reason + block_note)
        if durable["retry_count"] < durable["max_retries"]:
            transitioned = self.store.transition_task(
                str(task["task_id"]),
                TaskState.RETRYABLE,
                evidence=evidence,
                reason=reason,
                unless_stopped=True,
            )
            if transitioned["state"] != TaskState.RETRYABLE.value:
                return "STOP_ALL"
            self._after_transition(TaskState.RETRYABLE)
            return reason
        return self._block(task, evidence=evidence, reason=f"retry_exhausted:{reason}{block_note}")

    def _block(
        self,
        task: Mapping[str, Any],
        *,
        evidence: list[dict[str, Any]],
        reason: str,
    ) -> str:
        task_id = str(task["task_id"])
        durable = self.store.get_task(task_id)
        state = durable["state"]
        if state in {TaskState.CANCELLED.value, TaskState.DONE.value}:
            return "STOP_ALL"
        action = self._plan_action(
            task_id,
            kind="BLOCK_TASK",
            from_state=state,
            to_state="BLOCKED",
            input_key=f"{state}:{durable['version']}:{reason}",
            reason_code=reason,
            evidence=evidence,
        )
        transitioned = self.store.transition_task(
            task_id,
            TaskState.BLOCKED,
            evidence=evidence,
            reason=reason,
            unless_stopped=True,
        )
        if transitioned["state"] != TaskState.BLOCKED.value:
            self.store.finish_action(action["idempotency_key"], status="failed", details={"outcome": "STOP_ALL"})
            return "STOP_ALL"
        self.store.finish_action(action["idempotency_key"])
        self._after_transition(TaskState.BLOCKED)
        return reason

    def _checkpoint(self) -> bool:
        while True:
            mode = self.store.get_control_mode()["mode"]
            if mode == "RUNNING":
                return True
            if mode == "STOPPED":
                return False
            time.sleep(0.02)

    def _plan_action(
        self,
        task_id: str,
        *,
        kind: str,
        from_state: str,
        to_state: str,
        input_key: str,
        reason_code: str,
        evidence: list[dict[str, Any]],
        candidate_sha: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        key = self._action_key(task_id, kind, input_key)
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
        return self.store.plan_action(
            action_id=f"action-{digest}",
            idempotency_key=key,
            task_id=task_id,
            kind=kind,
            from_state=from_state,
            to_state=to_state,
            candidate_sha=candidate_sha,
            reason_code=reason_code,
            evidence=evidence,
            details=details,
        )

    @staticmethod
    def _action_key(task_id: str, kind: str, input_key: str) -> str:
        return f"{task_id}:{kind}:{input_key}"

    def _latest_execution(self, task_id: str, *, roles: set[str]) -> dict[str, Any]:
        matches = [
            execution
            for execution in self.store.list_executions(task_id)
            if execution["role"] in roles and execution["status"] == "succeeded"
        ]
        if not matches:
            raise RuntimeError(f"task {task_id} has no successful execution for roles {roles}")
        return matches[-1]

    def _execution_by_external_id(
        self, task_id: str, external_id: str, *, required: bool = True
    ) -> dict[str, Any] | None:
        match = next(
            (
                execution
                for execution in self.store.list_executions(task_id)
                if execution["external_id"] == external_id
            ),
            None,
        )
        if match is None and required:
            raise RuntimeError(f"execution {external_id} is not persisted")
        return match

    def _outcome(self, task_id: str, *, reason: str | None) -> SupervisorOutcome:
        task = self.store.get_task(task_id)
        integration = self.store.get_integration_result(task_id)
        executions = [
            execution
            for execution in self.store.list_executions(task_id)
            if execution["role"] in {"implement", "revise"} and execution["output_sha"]
        ]
        return SupervisorOutcome(
            task_id=task_id,
            state=task["state"],
            candidate_sha=executions[-1]["output_sha"] if executions else None,
            integrated_sha=integration["integrated_sha"] if integration else None,
            reason=reason,
            events=len(self.store.list_events(task_id=task_id)),
        )

    def _after_transition(self, state: TaskState) -> None:
        if (
            self.crash_after_state == state.value
            and not self._crash_raised
        ):
            self._crash_raised = True
            raise SupervisorCrash(f"simulated supervisor termination after {state.value}")

    def _register_token(self, execution_id: str, token: CancellationToken) -> None:
        with self._token_lock:
            self._active_tokens[execution_id] = token
            if self.store.get_control_mode()['mode'] == 'STOPPED':
                token.cancel()

    def _unregister_token(self, execution_id: str) -> None:
        with self._token_lock:
            self._active_tokens.pop(execution_id, None)

    def _task_artifacts(self, task_id: str) -> Path:
        path = self.artifact_root / task_id
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path

    @staticmethod
    def _implementation_execution_id(task_id: str, attempt_number: int) -> str:
        return f"exec-{task_id}-{attempt_number}"

    @staticmethod
    def _commit_evidence(identifier: str, git_sha: str) -> dict[str, Any]:
        return {"kind": "commit", "id": identifier, "sha256": None, "git_sha": git_sha, "path": None}

    @staticmethod
    def _file_evidence(
        identifier: str, path: Path, sha256: str, *, kind: str
    ) -> dict[str, Any]:
        return {"kind": kind, "id": identifier, "sha256": sha256, "git_sha": None, "path": str(path)}

    @staticmethod
    def _artifact_evidence(artifact: Mapping[str, Any], kind: str) -> dict[str, Any]:
        return {
            "kind": kind,
            "id": str(artifact["id"]),
            "sha256": artifact.get("sha256"),
            "git_sha": artifact.get("git_sha"),
            "path": artifact.get("path"),
        }

    @staticmethod
    def _write_json_immutable(path: Path, payload: Mapping[str, Any]) -> tuple[Path, str]:
        return TruthSliceSupervisor._write_bytes_immutable(
            path,
            json.dumps(payload, indent=2, sort_keys=True).encode("utf-8") + b"\n",
        )

    @staticmethod
    def _write_bytes_immutable(path: Path, content: bytes) -> tuple[Path, str]:
        target = path.resolve()
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != content:
            raise RuntimeError(f"refusing to overwrite changed artifact {target}")
        if not target.exists():
            target.write_bytes(content)
        return target, hashlib.sha256(content).hexdigest()

    @staticmethod
    def _read_json_hashed(path: Path, expected_sha256: str | None) -> dict[str, Any]:
        if expected_sha256 is None:
            raise RuntimeError(f"persisted JSON artifact has no content hash: {path}")
        content = path.read_bytes()
        observed = hashlib.sha256(content).hexdigest()
        if observed != expected_sha256:
            raise RuntimeError(f"persisted JSON artifact hash mismatch: {path}")
        payload = json.loads(content)
        if not isinstance(payload, dict):
            raise RuntimeError(f"persisted JSON artifact is not an object: {path}")
        return payload

    @staticmethod
    def _git(repo: Path, *args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"git {' '.join(args)} failed ({result.returncode}): {result.stderr.strip()}"
            )
        return result.stdout
