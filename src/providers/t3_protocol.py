"""Pure protocol knowledge for the ``t3_thread_v1`` engine: the pinned T3 Code version, the
orchestration RPC method names, frame builders and tolerant readers for the messages Orchid uses.

Everything here is I/O-free so a recorded or synthesised fixture can be replayed against it
(``tests/fixtures/t3/``). T3's orchestration API is unversioned and moves between nightlies, so
the version pin below and the contract test that replays the fixture are what make an upgrade
fail a test instead of a production run. To move the pin: record fresh protocol messages from the
new version, update the fixture and ``T3_PINNED_VERSION`` together, and re-run the live checklist
in ``docs/T3_ENGINE.md``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from contracts.limits import is_credit_exhaustion

T3_THREAD_ADAPTER_ALIAS = "t3_thread_v1"
T3_THREAD_ADAPTER_VERSION = "t3_thread_v1/1"

# The T3 Code release this engine was written and fixture-tested against.
T3_PINNED_VERSION = "0.1.13"
T3_PINNED_COMMIT = "bc0f04da94f64b5e487c598761a43b4cf06b2ac9"
# One exact T3 version (``[t3] accepted_server_versions``, and a reported ``serverVersion`` before it is recorded), as semver
# spells it: numeric ``MAJOR.MINOR.PATCH`` without leading zeros, then optional dot-separated ``-prerelease`` identifiers (a
# numeric one without leading zeros) and ``+build`` identifiers, each of bounded length. Wildcards (``0.1.x``, ``0.1.*``),
# ranges (``>=0.1``, ``0.1.13 - 0.1.15``), ``01.2.3`` and anything else are refused.
_VERSION_NUMBER = r"(?:0|[1-9][0-9]{0,5})"
_VERSION_IDENTIFIER = r"[0-9A-Za-z-]{1,20}"
_SERVER_VERSION = re.compile(
    rf"^{_VERSION_NUMBER}\.{_VERSION_NUMBER}\.{_VERSION_NUMBER}"
    rf"(?:-(?P<pre>{_VERSION_IDENTIFIER}(?:\.{_VERSION_IDENTIFIER})*))?"
    rf"(?:\+{_VERSION_IDENTIFIER}(?:\.{_VERSION_IDENTIFIER})*)?$"
)
MAX_SERVER_VERSION_LENGTH = 64
ORCHESTRATION_PROTOCOL_VERSION = 2
ORCHESTRATION_PROTOCOL_QUERY_PARAM = "orchestrationProtocol"

# The only methods the engine calls. A change to any of them is a pin change.
METHOD_LAUNCH_THREAD = "orchestration.launchThread"
METHOD_SUBSCRIBE_THREAD = "orchestration.subscribeThread"
METHOD_DISPATCH_COMMAND = "orchestration.dispatchCommand"
METHOD_GET_CONFIG = "server.getConfig"
USED_METHODS = (
    METHOD_LAUNCH_THREAD,
    METHOD_SUBSCRIBE_THREAD,
    METHOD_DISPATCH_COMMAND,
    METHOD_GET_CONFIG,
)

COMMAND_MESSAGE_DISPATCH = "message.dispatch"
COMMAND_RUNTIME_REQUEST_RESPOND = "runtime-request.respond"
COMMAND_RUN_INTERRUPT = "run.interrupt"
# 0.1.15: a run still ``queued`` has no provider turn, so ``run.interrupt`` refuses it ("not interruptible"); it is cancelled.
COMMAND_QUEUED_RUN_CANCEL = "queued-run.cancel"
# 0.1.15 ``dispatchThreadStop``: interrupts the thread's running run, or, when every run has settled but background work is
# left (``derivePendingBackgroundWork``), interrupts that work on the settled latest run (its status stays ``completed``),
# and stops the thread's app-owned delegated tasks. Accepted whatever the thread's state (nothing to stop is not an error).
COMMAND_THREAD_STOP = "thread.stop"

# The one runtime mode Orchid accepts for a worker. The others (auto-accept-edits, auto,
# full-access) either skip approvals or hand them to the provider's own policy.
RESTRICTED_RUNTIME_MODE = "approval-required"

# Settings that let T3 move, resume or continue work by itself. Routing belongs to Orchid. ``continueThreadsAfterServerUpdate``
# (0.1.15 ``ServerSettings``, default **true**, also a per-project override): on a T3 restart it ends the running run and
# dispatches a continuation run on its own, so a thread Orchid saw stopped starts again. The owner turns it off in T3's settings.
FORBIDDEN_SERVER_FLAGS = (
    "loadBalancingEnabled", "snoozeLimitedThreads", "autoResumeLimitedThreads", "continueThreadsAfterServerUpdate",
)
# 0.1.15 ``IdleCompactionService``: a few minutes before the prompt cache of a completed ``claudeAgent`` run expires, T3
# dispatches ``/compact`` into the thread by itself (a new run, ``createdBy: agent``, ``creationSource: server``) when
# ``resolveIdleCompaction(settings, instanceId)`` is this mode. See ``idle_compaction_instances``.
IDLE_COMPACTION_AUTO_DISPATCH = "beforeCacheExpires"
_IDLE_COMPACTION_MODES = frozenset({"onReturn", "beforeCacheExpires", "off"})
_CLAUDE_DRIVER = "claudeAgent"

DECISION_ACCEPT = "accept"
DECISION_DECLINE = "decline"
DECISIONS = ("accept", "acceptForSession", "acceptAlways", "decline", "cancel")

TERMINAL_RUN_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted", "rolled_back"})
# ``OrchestrationV2RunStatus`` as read from the 0.1.15 nightly's server code: every status that is not terminal. A run with
# any other status (or none) is never judged: the thread cannot be said to be finished or stopped.
LIVE_RUN_STATUSES = frozenset({"preparing", "queued", "starting", "running", "waiting"})
KNOWN_RUN_STATUSES = TERMINAL_RUN_STATUSES | LIVE_RUN_STATUSES
# Work left after a run settles that can wake the thread with a new run, whatever the settings (0.1.15
# ``derivePendingBackgroundWork`` and the providers' ``ProviderContinuationRequests`` offers): background turn items
# (commands, dynamic tools, subagents) still active, a provider thread's ``pendingBackgroundTasks``, a pull request watch, an
# active subagent, a delegated completion waiting for delivery. A background command ends with a wake run even when nothing
# awaited it (Codex, Cursor and Claude offer one when it finishes), so all of it counts. ``isOrchestrationV2WorkActive``:
# pending, running or waiting.
ACTIVE_WORK_STATUSES = frozenset({"pending", "running", "waiting"})
BACKGROUND_TURN_ITEM_TYPES = frozenset({"command_execution", "dynamic_tool", "subagent"})
# 0.1.15 ``backgroundWorkKindHoldsCompletion``: background tasks of these kinds hold the thread's completion only when
# ``awaited``; every other kind (``subagent``, ``background_task``, and here any kind this version does not know) holds it.
_NON_HOLDING_TASK_KINDS = frozenset({"command", "monitor"})
_PULL_REQUEST_WATCH_PREFIX = "pull-request-watch:"

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class ProtocolError(ValueError):
    """A T3 message did not have the shape the pinned version promises."""


def safe_id(value: str, *, label: str = "id") -> str:
    if not isinstance(value, str) or _SAFE_ID.fullmatch(value) is None:
        raise ProtocolError(f"{label} is not a bounded identifier")
    return value


def normalize_server_version(value: str) -> str:
    """A reported or configured T3 version in comparable form: surrounding whitespace and one leading ``v`` removed."""

    text = value.strip()
    return text[1:] if text[:1] in ("v", "V") else text


def is_exact_server_version(value: str) -> bool:
    """Whether ``value`` (already normalized) is one exact version: ``MAJOR.MINOR.PATCH`` with optional ``-prerelease`` and
    ``+build`` identifiers (``0.1.15-nightly.20261205.5786``). ``0.1.x``, ``0.1.*``, ``>=0.1``, ranges and spaces are
    refused."""

    if not isinstance(value, str) or len(value) > MAX_SERVER_VERSION_LENGTH:
        return False
    match = _SERVER_VERSION.fullmatch(value)
    if match is None:
        return False
    # A numeric prerelease identifier has no leading zero (``-01`` is not semver); build identifiers may.
    prerelease = match.group("pre")
    return not any(part.isdigit() and len(part) > 1 and part[0] == "0" for part in (prerelease or "").split("."))


# -- RPC framing (Effect RPC, JSON serialization) ---------------------------------------------


def request_frame(request_id: str, tag: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    return {"_tag": "Request", "id": request_id, "tag": tag, "payload": dict(payload), "headers": []}


def ack_frame(request_id: str) -> dict[str, Any]:
    return {"_tag": "Ack", "requestId": request_id}


def pong_frame() -> dict[str, Any]:
    return {"_tag": "Pong"}


def interrupt_frame(request_id: str) -> dict[str, Any]:
    return {"_tag": "Interrupt", "requestId": request_id}


def websocket_query(url: str) -> str:
    """The upgrade URL with the protocol-version parameter T3 requires (426 without it).

    The bearer token is never put in the URL; it travels in the ``Authorization`` header, so a
    logged or traced URL cannot leak it.
    """

    separator = "&" if "?" in url else "?"
    if f"{ORCHESTRATION_PROTOCOL_QUERY_PARAM}=" in url:
        return url
    return f"{url}{separator}{ORCHESTRATION_PROTOCOL_QUERY_PARAM}={ORCHESTRATION_PROTOCOL_VERSION}"


# -- payload builders -------------------------------------------------------------------------


def launch_payload(
    *,
    command_id: str,
    project_id: str,
    title: str,
    instance_id: str,
    model: str,
    worktree_path: str,
    branch: str | None = None,
    options: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """``orchestration.launchThread`` input. No environment selection is ever sent: a thread
    launched without one stays on the server it was sent to and is never load-balanced ("Auto")."""

    strategy: dict[str, Any] = {"type": "existing_worktree", "worktreePath": worktree_path}
    if branch:
        strategy["branch"] = branch
    selection: dict[str, Any] = {"instanceId": instance_id, "model": model}
    option_list = [dict(item) for item in options]
    if option_list:
        selection["options"] = option_list
    return {
        "commandId": safe_id(command_id, label="commandId"),
        # No `reuseExistingThread`: at 0.1.13 it means "reuse the thread named by `threadId`" and fails without one
        # ("Reusing an existing thread requires a thread id"). Launching again with the same `commandId` is already
        # idempotent: it returns the same thread with `resumed: true`.
        "projectId": project_id,
        "title": title,
        "modelSelection": selection,
        "runtimeMode": RESTRICTED_RUNTIME_MODE,
        "interactionMode": "default",
        "workspaceStrategy": strategy,
    }


def message_dispatch_payload(
    *, command_id: str, thread_id: str, message_id: str, text: str, output_schema: Mapping[str, Any]
) -> dict[str, Any]:
    """The first user message with ``outputSchema``.

    At 0.1.13 ``launchThread``'s ``initialMessage`` has no ``outputSchema`` field, but the
    ``message.dispatch`` command does, so the engine launches empty and dispatches the message.
    """

    return {
        "type": COMMAND_MESSAGE_DISPATCH,
        "commandId": safe_id(command_id, label="commandId"),
        "threadId": thread_id,
        "messageId": safe_id(message_id, label="messageId"),
        "text": text,
        # Required by the 0.1.13 command schema (the server answers `Missing key createdBy` without them).
        "createdBy": "user",
        "creationSource": "mcp",
        "attachments": [],
        "outputSchema": dict(output_schema),
        "dispatchMode": {"type": "start_immediately"},
    }


def request_accepts_feedback(request: Mapping[str, Any] | None, decision: str) -> bool:
    """Whether T3 takes ``feedback`` with this answer: 0.1.15 ``dispatchRuntimeRequestRespond`` refuses the whole answer
    when feedback comes with anything but a decline of a request whose ``responseCapability`` is ``live`` with
    ``supportsFeedback: true`` and whose kind is not ``user_input`` (Claude approvals other than questions and MCP
    elicitations advertise it; Codex, ACP and Cursor requests do not)."""

    if decision != DECISION_DECLINE or not isinstance(request, Mapping) or request.get("kind") == "user_input":
        return False
    capability = request.get("responseCapability")
    return isinstance(capability, Mapping) and capability.get("type") == "live" and capability.get("supportsFeedback") is True


def respond_payload(
    *, command_id: str, thread_id: str, request_id: str, decision: str, feedback: str | None = None
) -> dict[str, Any]:
    if decision not in DECISIONS:
        raise ProtocolError("unknown approval decision")
    payload: dict[str, Any] = {
        "type": COMMAND_RUNTIME_REQUEST_RESPOND,
        "commandId": safe_id(command_id, label="commandId"),
        "threadId": thread_id,
        "requestId": request_id,
        "decision": decision,
    }
    if isinstance(feedback, str) and feedback.strip():  # T3 refuses blank feedback like any other it does not take
        payload["feedback"] = feedback
    return payload


def interrupt_payload(*, command_id: str, thread_id: str, run_id: str) -> dict[str, Any]:
    """``run.interrupt`` names the one run it stops: ``runId`` is required by 0.1.15's command schema."""

    if not isinstance(run_id, str) or not run_id:
        raise ProtocolError("run.interrupt needs a runId")
    return {
        "type": COMMAND_RUN_INTERRUPT,
        "commandId": safe_id(command_id, label="commandId"),
        "threadId": thread_id,
        "runId": run_id,
    }


def thread_stop_payload(*, command_id: str, thread_id: str) -> dict[str, Any]:
    return {"type": COMMAND_THREAD_STOP, "commandId": safe_id(command_id, label="commandId"), "threadId": thread_id}


def queued_run_cancel_payload(*, command_id: str, thread_id: str, run_id: str) -> dict[str, Any]:
    if not isinstance(run_id, str) or not run_id:
        raise ProtocolError("queued-run.cancel needs a runId")
    return {
        "type": COMMAND_QUEUED_RUN_CANCEL,
        "commandId": safe_id(command_id, label="commandId"),
        "threadId": thread_id,
        "runId": run_id,
    }


def subscribe_payload(thread_id: str, after_sequence: int | None) -> dict[str, Any]:
    payload: dict[str, Any] = {"threadId": thread_id}
    if after_sequence is not None:
        payload["afterSequence"] = int(after_sequence)
    return payload


def worker_output_json_schema() -> dict[str, Any]:
    """JSON Schema of Orchid's closed ``worker_output/v1`` report, sent as ``outputSchema``.

    ``contracts.validate_worker_output`` stays the authority; this schema only makes T3 reject an
    obviously malformed submission early.
    """

    strings = {"type": "array", "items": {"type": "string"}}
    objects = {"type": "array", "items": {"type": "object"}}
    sha = {"type": "string", "minLength": 40, "maxLength": 64}
    text = {"type": "string", "minLength": 1}
    finding = {
        "contract_version": {"const": "1"}, "finding_id": text, "task_id": text,
        "review_execution_id": text, "candidate_sha": sha,
        "severity": {"enum": ["critical", "major", "minor", "nit"]},
        "blocking": {"type": "boolean"},
        "category": {"enum": ["correctness", "security", "tests", "scope", "interface",
                              "maintainability", "documentation"]},
        "file": text, "line": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "summary": text, "evidence": text, "required_change": text, "acceptance_test": text,
    }
    return {
        "type": "object",
        "required": [
            "contract_version", "schema", "execution_id", "task_id", "role", "status", "summary",
            "input_sha", "head_sha", "commit_shas", "changed_files", "requirements_addressed",
            "tests_claimed", "findings", "blockers", "open_questions",
        ],
        "properties": {
            "contract_version": {"const": "1"},
            "schema": {"const": "worker_output/v1"},
            "execution_id": {"type": "string"},
            "task_id": {"type": "string"},
            "role": {"enum": ["implement", "revise", "review", "plan"]},
            "status": {"enum": ["completed", "blocked", "failed"]},
            "summary": {"type": "string", "minLength": 1},
            "input_sha": sha,
            "head_sha": {"anyOf": [sha, {"type": "null"}]},
            "commit_shas": {"type": "array", "items": sha},
            "changed_files": strings,
            "requirements_addressed": strings,
            "tests_claimed": objects,
            "findings": {"type": "array", "items": {
                "type": "object", "properties": finding, "required": list(finding), "additionalProperties": False,
            }},
            "blockers": strings,
            "open_questions": strings,
            # Optional, ``plan`` role only: the plan (contracts/plan.v1.json ``plan_draft``; docs/PLANNER.md). The planner
            # validates it strictly; this only makes T3 reject a non-object early.
            "plan": {"type": "object"},
            # Optional: ask to add paths to owned_files (docs/SCOPE_AMENDMENTS.md). A request, never a grant.
            "scope_amendment": {
                "type": "object",
                "required": ["paths", "reason"],
                "properties": {"paths": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                               "reason": {"type": "string", "minLength": 1}},
            },
        },
    }


# -- tolerant readers -------------------------------------------------------------------------


def find_key(value: Any, key: str, *, depth: int = 6) -> Any:
    """First value stored under ``key`` anywhere in a nested JSON value (breadth-limited)."""

    if depth < 0:
        return None
    if isinstance(value, Mapping):
        if key in value:
            return value[key]
        for child in value.values():
            found = find_key(child, key, depth=depth - 1)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = find_key(child, key, depth=depth - 1)
            if found is not None:
                return found
    return None


def forbidden_server_flags(config: Any) -> list[str]:
    """Names of dangerous T3 settings visible and truthy anywhere in the server config."""

    seen: list[str] = []

    def walk(value: Any, depth: int) -> None:
        if depth < 0:
            return
        if isinstance(value, Mapping):
            for name, child in value.items():
                if name in FORBIDDEN_SERVER_FLAGS and child not in (False, None, 0, "", "false"):
                    seen.append(name)
                walk(child, depth - 1)
        elif isinstance(value, list):
            for child in value:
                walk(child, depth - 1)

    walk(config, 8)
    return sorted(set(seen))


def _global_idle_compaction(settings: Mapping[str, Any]) -> Any:
    """0.1.15 ``globalIdleCompaction``: ``idleCompaction``, else the legacy ``compactIdleThreads`` (a mode, or a switch whose
    decoded default is ``false``: on means ``beforeCacheExpires``, off ``onReturn``)."""

    mode = settings.get("idleCompaction")
    if mode is not None:
        return mode
    legacy = settings.get("compactIdleThreads", False)
    if isinstance(legacy, str):
        return legacy
    return IDLE_COMPACTION_AUTO_DISPATCH if legacy not in (False, None, 0) else "onReturn"


def resolve_idle_compaction(settings: Mapping[str, Any], instance_id: str) -> Any:
    """0.1.15 ``resolveIdleCompaction``: the instance's ``config.idleCompaction`` unless absent, ``default`` or not a mode
    (T3 then decodes ``default``), else the environment-wide mode."""

    instances = settings.get("providerInstances")
    instance = instances.get(instance_id) if isinstance(instances, Mapping) else None
    config = instance.get("config") if isinstance(instance, Mapping) else None
    override = config.get("idleCompaction") if isinstance(config, Mapping) else None
    return override if override in _IDLE_COMPACTION_MODES else _global_idle_compaction(settings)


def idle_compaction_instances(config: Any, instance_ids: Iterable[str]) -> list[str]:
    """The given instances on which T3 would dispatch ``/compact`` into an idle thread by itself (``IdleCompactionService``):
    a ``claudeAgent`` instance (``providerInstances[id].driver``, or the id ``claudeAgent`` when it has no entry, as T3
    decides it) whose ``resolve_idle_compaction`` is ``beforeCacheExpires``, or whose environment-wide mode is: T3 falls back
    to that mode whenever the instance's whole ``config`` fails to decode, which Orchid cannot judge, so a per-instance
    ``off`` never lifts a global ``beforeCacheExpires`` here. Read from the ``settings`` of ``server.getConfig``; a config
    without settings shows nothing (as for ``FORBIDDEN_SERVER_FLAGS``)."""

    settings = config.get("settings") if isinstance(config, Mapping) else None
    if not isinstance(settings, Mapping):
        return []
    instances = settings.get("providerInstances")
    instances = instances if isinstance(instances, Mapping) else {}
    found = []
    for instance_id in instance_ids:
        if instance_id in instances:
            entry = instances[instance_id]
            claude = isinstance(entry, Mapping) and entry.get("driver") == _CLAUDE_DRIVER
        else:
            claude = instance_id == _CLAUDE_DRIVER
        if claude and IDLE_COMPACTION_AUTO_DISPATCH in (
            resolve_idle_compaction(settings, instance_id), _global_idle_compaction(settings),
        ):
            found.append(instance_id)
    return sorted(set(found))


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True)
class TurnUsage:
    turn_id: str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_creation_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None
    complete: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cache_creation_tokens": self.cache_creation_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cost_usd": self.cost_usd,
            "complete": self.complete,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "TurnUsage":
        return cls(**{name: value.get(name, default) for name, default in (
            ("turn_id", ""), ("input_tokens", 0), ("cached_input_tokens", 0),
            ("cache_creation_tokens", 0), ("output_tokens", 0), ("reasoning_tokens", 0),
            ("cost_usd", None), ("complete", False))})


def _count(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0


def turn_usage(turn: Mapping[str, Any]) -> TurnUsage | None:
    """Per-turn usage from a ``provider-turn.updated`` payload.

    Prefers ``turnTokenUsage`` (this turn's own counts) over ``tokenUsage`` (the thread snapshot).
    Cached input is a subset of input, as T3 reports it.
    """

    turn_id = turn.get("id")
    if not isinstance(turn_id, str):
        return None
    detail = turn.get("turnTokenUsage")
    snapshot = turn.get("tokenUsage")
    source = detail if isinstance(detail, Mapping) else snapshot if isinstance(snapshot, Mapping) else None
    if source is None:
        return None
    cost = source.get("cost")
    if isinstance(cost, Mapping):
        cost = cost.get("usd", cost.get("totalUsd"))
    return TurnUsage(
        turn_id=turn_id,
        input_tokens=_count(source.get("inputTokens")),
        cached_input_tokens=_count(source.get("cachedInputTokens")),
        cache_creation_tokens=_count(source.get("cacheCreationTokens")),
        output_tokens=_count(source.get("outputTokens")),
        reasoning_tokens=_count(source.get("reasoningOutputTokens", source.get("reasoningTokens"))),
        cost_usd=float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
        complete=isinstance(detail, Mapping) and detail.get("usageStatus", "complete") == "complete",
    )


@dataclass(frozen=True)
class ProviderFailure:
    failure_class: str
    retryable: bool | None
    reset_at: datetime | None
    # The provider said the account is out of credit or over a spend cap ("insufficient balance", ``insufficient_quota``,
    # "credit balance is too low", "spending limit"). T3 has no failure class for it (0.1.15: ``usage_limit``,
    # ``provider_error``, ``transport_error``, ``permission_error``, ``validation_error``, ``unknown``), so it is read from
    # the failure's ``code`` and ``message``; the text itself is never kept.
    credits_exhausted: bool = False

    @property
    def is_usage_limit(self) -> bool:
        return self.failure_class == "usage_limit" and not self.credits_exhausted


# Classes under which a provider's "out of credit" error arrives: as a limit (some drivers map every quota error to
# ``usage_limit``) or as a plain provider error. A transport, permission or validation failure is never read as credits.
_CREDIT_CLASSES = frozenset({"usage_limit", "provider_error", "unknown"})


def read_provider_failure(value: Any) -> ProviderFailure | None:
    """The typed failure of a run, without its free-text message.

    Recorded at 0.1.13: a run and its attempts carry no failure field. A provider failure is an
    ``error`` turn item, ``{"type": "error", "failure": {class, message, code, retryable, resetAt?}}``
    (``OrchestrationV2ProviderFailure``). ``providerFailure`` is also accepted for older/newer shapes.
    ``value`` may be one item, or a list or mapping of items.
    """

    failure: Any = None
    if isinstance(value, Mapping) and value.get("type") == "error" and isinstance(value.get("failure"), Mapping):
        failure = value["failure"]
    elif isinstance(value, Mapping) and isinstance(value.get("failure"), Mapping) and "class" in value["failure"]:
        failure = value["failure"]
    else:
        failure = find_key(value, "providerFailure")
        if not isinstance(failure, Mapping):
            for child in (value.values() if isinstance(value, Mapping) else value if isinstance(value, list) else ()):
                found = read_provider_failure(child) if isinstance(child, (Mapping, list)) else None
                if found is not None:
                    return found
            return None
    if not isinstance(failure, Mapping):
        return None
    failure_class = failure.get("class")
    if not isinstance(failure_class, str):
        return None
    retryable = failure.get("retryable")
    credits = failure_class in _CREDIT_CLASSES and any(
        isinstance(failure.get(key), str) and is_credit_exhaustion(failure[key][:4096]) for key in ("code", "message")
    )
    return ProviderFailure(
        failure_class, retryable if isinstance(retryable, bool) else None,
        None if credits else parse_time(failure.get("resetAt")), credits,
    )


@dataclass
class ThreadView:
    """What the engine has learned about one thread from snapshots and events."""

    runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    requests: dict[str, dict[str, Any]] = field(default_factory=dict)
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    turns: dict[str, TurnUsage] = field(default_factory=dict)
    attempts: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Turn items by id. The command or path an approval asks about is NOT on the runtime request: it is
    # the ``prompt`` of the ``approval_request`` item with the same ``requestId`` (recorded, 0.1.13).
    items: dict[str, dict[str, Any]] = field(default_factory=dict)
    subagents: dict[str, dict[str, Any]] = field(default_factory=dict)
    provider_threads: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The thread's pull request links (``thread.pullRequests``); one with a ``watch`` wakes the thread on news.
    pull_requests: list[dict[str, Any]] = field(default_factory=list)
    runtime_mode: str | None = None
    instance_id: str | None = None
    worktree_path: str | None = None
    project_id: str | None = None

    def ingest_projection(self, projection: Mapping[str, Any]) -> None:
        thread = projection.get("thread")
        if isinstance(thread, Mapping):
            self.runtime_mode = thread.get("runtimeMode", self.runtime_mode)
            self.instance_id = thread.get("providerInstanceId", self.instance_id)
            self.worktree_path = thread.get("worktreePath", self.worktree_path)
            self.project_id = thread.get("projectId", self.project_id)
            self._pull_requests(thread)
        for key, store in (("runs", self.runs), ("attempts", self.attempts), ("runtimeRequests", self.requests),
                           ("requests", self.requests), ("nodes", self.nodes), ("subagents", self.subagents),
                           ("providerThreads", self.provider_threads)):
            for item in _items(projection.get(key)):
                if isinstance(item, Mapping) and isinstance(item.get("id"), str):
                    store[item["id"]] = dict(item)
        for item in _items(projection.get("providerTurns")):
            self._turn(item)
        for key in ("turnItems", "visibleTurnItems"):
            for item in _items(projection.get(key)):
                self._item(item)

    def _item(self, item: Any) -> None:
        if isinstance(item, Mapping) and isinstance(item.get("id"), str):
            self.items[item["id"]] = dict(item)

    def _pull_requests(self, thread: Mapping[str, Any]) -> None:
        if "pullRequests" in thread:
            links = thread.get("pullRequests")
            self.pull_requests = [dict(link) for link in links if isinstance(link, Mapping)] if isinstance(links, list) else []

    def _pull_request_link(self, link: Mapping[str, Any]) -> None:
        """``thread.pull-request-link-updated`` carries one link (``ThreadPullRequestLink``), keyed by host, repository and
        number."""

        key = tuple(str(link.get(name, "")).lower() for name in ("host", "repository", "number"))
        kept = [old for old in self.pull_requests
                if tuple(str(old.get(name, "")).lower() for name in ("host", "repository", "number")) != key]
        self.pull_requests = [*kept, dict(link)]

    def approval_prompt(self, request_id: str, request: Mapping[str, Any] | None = None) -> tuple[str, str] | None:
        """``(requestKind, text)`` for a request: the command, or the file path.

        Recorded at 0.1.13: the runtime request carries only its ``kind`` and ``nativeRequestRef.nativeId``. The text is on
        turn items: the tool item (``command_execution.input``, ``file_change.fileName``) with the same native id, which
        arrives *before* the request, and the ``approval_request`` item (``prompt``) with the same ``requestId``, which
        arrives one event *after* it. The tool item is preferred (it has the absolute file path).
        """

        native = None
        if isinstance(request, Mapping) and isinstance(request.get("nativeRequestRef"), Mapping):
            native = request["nativeRequestRef"].get("nativeId")
        if isinstance(native, str):
            for item in self.items.values():
                ref = item.get("nativeItemRef")
                if not isinstance(ref, Mapping) or ref.get("nativeId") != native:
                    continue
                if item.get("type") == "command_execution" and isinstance(item.get("input"), str) and item["input"]:
                    return "command", item["input"]
                if item.get("type") == "file_change" and isinstance(item.get("fileName"), str) and item["fileName"]:
                    return "file-change", item["fileName"]
        for item in self.items.values():
            if item.get("type") == "approval_request" and item.get("requestId") == request_id:
                prompt = item.get("prompt")
                if isinstance(prompt, str) and prompt:
                    return str(item.get("requestKind") or ""), prompt
        return None

    def failures(self) -> list[Mapping[str, Any]]:
        return [item for item in self.items.values() if item.get("type") == "error"]

    def _turn(self, item: Any) -> None:
        if isinstance(item, Mapping):
            usage = turn_usage(item)
            if usage is not None:
                self.turns[usage.turn_id] = usage

    def ingest_event(self, event: Mapping[str, Any]) -> None:
        kind = event.get("type")
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            return
        if kind in ("run.created", "run.updated") and isinstance(payload.get("id"), str):
            merged = dict(self.runs.get(payload["id"], {}))
            merged.update(payload)
            self.runs[payload["id"]] = merged
        elif kind == "run.output-submitted":
            run_id = payload.get("runId")
            if isinstance(run_id, str):
                self.runs.setdefault(run_id, {"id": run_id})["output"] = payload.get("output")
        elif kind in ("run-attempt.created", "run-attempt.updated") and isinstance(payload.get("id"), str):
            self.attempts[payload["id"]] = dict(payload)
        elif kind == "runtime-request.updated" and isinstance(payload.get("id"), str):
            self.requests[payload["id"]] = dict(payload)
        elif kind == "node.updated" and isinstance(payload.get("id"), str):
            self.nodes[payload["id"]] = dict(payload)
        elif kind == "subagent.updated" and isinstance(payload.get("id"), str):
            self.subagents[payload["id"]] = {**self.subagents.get(payload["id"], {}), **payload}
        elif kind == "provider-thread.updated" and isinstance(payload.get("id"), str):
            # T3 writes the whole record (``upsertById``): a field left out of the update, such as an emptied
            # ``pendingBackgroundTasks``, is gone, never kept from before.
            self.provider_threads[payload["id"]] = dict(payload)
        elif kind == "thread.pull-request-link-updated":
            self._pull_request_link(payload)
        elif kind == "turn-item.updated":
            self._item(payload)
        elif kind == "provider-turn.updated":
            self._turn(payload)
        elif kind == "thread.runtime-mode-updated":
            mode = payload.get("runtimeMode") if "runtimeMode" in payload else payload.get("mode")
            if isinstance(mode, str):
                self.runtime_mode = mode
        elif isinstance(kind, str) and kind.startswith("thread.") and "pullRequests" in payload:
            # Events whose payload is the whole thread (``OrchestrationV2AppThreadJson``) carry its pull request links.
            self._pull_requests(payload)

    def latest_run(self) -> dict[str, Any] | None:
        runs = [run for run in self.runs.values() if isinstance(run, Mapping)]

        def ordinal(run: Mapping[str, Any]) -> int:
            raw = run.get("ordinal") or 0
            if isinstance(raw, bool):
                raise ProtocolError("run ordinal is not a number")
            try:
                return int(raw)
            except (TypeError, ValueError, OverflowError):
                raise ProtocolError("run ordinal is not a number") from None

        return max(runs, key=ordinal, default=None)

    def pending_requests(self) -> list[dict[str, Any]]:
        return [dict(req) for req in self.requests.values() if req.get("status") == "pending"]

    def background_tasks(self) -> list[dict[str, Any]]:
        """The background work of the thread as 0.1.15 ``derivePendingBackgroundWork`` lists it (without its settled-run
        gate, and over every provider thread): each provider thread's ``pendingBackgroundTasks``; each background turn item
        still active (not a persistent dynamic tool, not of a rolled-back run) as ``pendingTaskFromTurnItem`` names its kind;
        each watched pull request as ``pullRequestWatchTasks`` does. A malformed entry is an unknown kind."""

        tasks: list[dict[str, Any]] = []
        for thread in self.provider_threads.values():
            pending = thread.get("pendingBackgroundTasks")
            if isinstance(pending, list):
                tasks.extend(dict(task) if isinstance(task, Mapping) else {"kind": None} for task in pending)
            elif pending:
                tasks.append({"kind": None})
        rolled_back = {run_id for run_id, run in self.runs.items() if run.get("status") == "rolled_back"}
        for item in self.items.values():
            if item.get("type") not in BACKGROUND_TURN_ITEM_TYPES or item.get("status") not in ACTIVE_WORK_STATUSES:
                continue
            if item.get("type") == "dynamic_tool" and isinstance(item.get("input"), Mapping) and item["input"].get("persistent") is True:
                continue  # T3 does not wait on a persistent dynamic tool
            if item.get("runId") is not None and item.get("runId") in rolled_back:
                continue
            kind = {"subagent": "subagent", "dynamic_tool": "background_task"}.get(str(item.get("type")))
            if kind is None:
                kind = "monitor" if item.get("monitor") is True else "command"
            tasks.append({"taskId": str(item.get("id")), "kind": kind})
        for link in self.pull_requests:
            watch = link.get("watch")
            if watch is None or link.get("source") == "stack-dismissed":
                continue
            watch = watch if isinstance(watch, Mapping) else {}
            snapshot = link.get("snapshot") if isinstance(link.get("snapshot"), Mapping) else {}
            quiet = watch.get("checksPending") is False and watch.get("until") != "merged" and snapshot.get("state") != "merged"
            tasks.append({"taskId": f"{_PULL_REQUEST_WATCH_PREFIX}{link.get('number')}", "kind": "monitor", "awaited": not quiet})
        return tasks

    def _active_subagent(self) -> bool:
        return any(agent.get("status") in ACTIVE_WORK_STATUSES for agent in self.subagents.values())

    def _open_delegated_completion(self) -> bool:
        for run in self.runs.values():
            cohort = run.get("delegatedCompletion")
            if isinstance(cohort, Mapping) and cohort.get("disposition") == "open" and cohort.get("delivery") is not None:
                return True
        return False

    def pending_continuation(self) -> bool:
        """Whether T3 may start another run of this thread by itself once the current ones settle (see
        ``ACTIVE_WORK_STATUSES``). Anything not clearly finished counts: a thread with pending work is never idle."""

        return bool(self.background_tasks()) or self._active_subagent() or self._open_delegated_completion()

    def continuation_holds(self) -> bool:
        """Whether T3 itself still holds the thread's work open (0.1.15 ``backgroundWorkHoldsCompletion``): a background task
        that is ``awaited`` or of a kind other than a plain command or monitor, an active subagent, or a delegated
        completion waiting for delivery. Work that does not hold (a dev server left running, a monitor) still counts as
        ``pending_continuation``: it can end in a wake run."""

        holding = any(
            task.get("awaited") is True or task.get("kind") not in _NON_HOLDING_TASK_KINDS for task in self.background_tasks()
        )
        return holding or self._active_subagent() or self._open_delegated_completion()


def _sequence(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ProtocolError("stream item without a sequence")
    return value


def _run_id_of(value: Any) -> str:
    if not isinstance(value, Mapping) or not isinstance(value.get("id"), str) or not value["id"]:
        raise ProtocolError("a run without an id")
    return value["id"]


def _known_status(value: Any) -> None:
    if value not in KNOWN_RUN_STATUSES:
        raise ProtocolError("a run with an unknown status")


class ThreadStreamReader:
    """The one strict reading of a ``subscribeThread`` stream that every judgment of a thread uses: whether its work is
    finished (follow), whether it stopped (an interrupt, recovery, a retry).

    The stream is always opened without ``afterSequence``, so it starts with a full snapshot of the thread (a replay from a
    cursor is only part of the thread, and T3 may answer it with any mix of replayed events and live ones). Nothing is judged
    before that snapshot (``current``); from then on ``view`` holds every run of the thread as of the last item read, because
    every later event is applied in order. Anything that could hide or misstate a run raises ``ProtocolError`` instead of
    being skipped: an item before the snapshot, another thread's data, a run without an id, two entries for one run, a
    status outside the pinned set (or none), an event out of sequence or without one, output for a run never seen, an item
    kind this version does not know. A caller treats that as "unknown": never finished, never stopped."""

    def __init__(self, thread_id: str, view: ThreadView | None = None) -> None:
        self.thread_id = thread_id
        self.view = view if view is not None else ThreadView()
        self.position: int | None = None
        self.current = False

    def read(self, item: Any) -> None:
        if not isinstance(item, Mapping):
            raise ProtocolError("stream item is not an object")
        kind = item.get("kind")
        if kind == "snapshot":
            self._snapshot(item)
        elif kind == "event":
            self._event(item)
        elif kind == "synchronized":
            if not self.current:
                raise ProtocolError("synchronized before a snapshot")
        else:
            raise ProtocolError("unknown stream item")

    def _snapshot(self, item: Mapping[str, Any]) -> None:
        if self.current:
            raise ProtocolError("a second snapshot on one subscription")
        sequence = _sequence(item.get("snapshotSequence"))
        projection = item.get("projection")
        if not isinstance(projection, Mapping):
            raise ProtocolError("snapshot without a projection")
        thread = projection.get("thread")
        if not isinstance(thread, Mapping) or thread.get("id") != self.thread_id:
            raise ProtocolError("snapshot of another thread")
        runs = projection.get("runs")
        if not isinstance(runs, list):
            raise ProtocolError("snapshot without a run list")
        seen: set[str] = set()
        for run in runs:
            run_id = _run_id_of(run)
            if run_id in seen:
                raise ProtocolError("two entries for one run")
            _known_status(run.get("status"))
            seen.add(run_id)
        self.view.runs.clear()  # the snapshot is the whole run set: nothing older survives it
        self.view.ingest_projection(projection)
        self.position = sequence
        self.current = True

    def _event(self, item: Mapping[str, Any]) -> None:
        if not self.current:
            raise ProtocolError("event before a snapshot")
        sequence = _sequence(item.get("sequence"))
        if self.position is not None and sequence <= self.position:
            raise ProtocolError("event out of sequence")
        event = item.get("event")
        if not isinstance(event, Mapping):
            raise ProtocolError("event item without an event")
        if "threadId" in event and event["threadId"] != self.thread_id:
            raise ProtocolError("event of another thread")
        kind = event.get("type")
        payload = event.get("payload")
        if kind in ("run.created", "run.updated"):
            run_id = _run_id_of(payload)
            if kind == "run.created" or run_id not in self.view.runs or "status" in payload:
                _known_status(payload.get("status"))
        elif kind == "run.output-submitted":
            if not isinstance(payload, Mapping) or payload.get("runId") not in self.view.runs:
                raise ProtocolError("output for a run never seen")
        self.view.ingest_event(event)
        self.position = sequence

    def live_run_ids(self) -> set[str]:
        """Every run that is not terminal (only meaningful once ``current``)."""

        return {run_id for run_id, run in self.view.runs.items() if run.get("status") not in TERMINAL_RUN_STATUSES}

    def leftover_background_work(self) -> bool:
        """The worker is done but left work behind that T3 does not wait on: every run terminal, the latest one completed
        with its output submitted, and the only work left is background work that does not hold the thread's completion
        (``continuation_holds``), such as a dev server. That work can still wake the thread with a new run when it ends, so
        the thread is not settled until it is stopped (``thread.stop``). A run without output never counts: the worker
        may be waiting for that work to wake it."""

        if not self.current or not self.view.runs or self.live_run_ids():
            return False
        if not self.view.pending_continuation() or self.view.continuation_holds():
            return False
        latest = self.view.latest_run()
        return latest is not None and latest.get("status") == "completed" and bool(latest.get("output"))

    def quiescent(self) -> bool:
        """Current, every run terminal, and nothing T3 waits on that would start another run by itself. This is what the
        view says as of ``position`` only; ``settled_against`` checks that it still holds at a later point."""

        return self.current and not self.live_run_ids() and not self.view.pending_continuation()

    def settled_against(self, later: "ThreadStreamReader") -> bool:
        """True when ``later`` (a full snapshot taken on a new subscription after this reader went quiescent) shows the
        thread exactly where this reader is: the same last sequence of the thread, the same runs with the same statuses,
        and still quiescent. A later snapshot ahead of this reader means events this reader has not applied yet (False:
        keep reading); one behind it is inconsistent (False). See ``docs/T3_ENGINE.md`` for what this relies on."""

        if not (self.quiescent() and later.quiescent()) or later.position != self.position:
            return False
        mine = {run_id: run.get("status") for run_id, run in self.view.runs.items()}
        theirs = {run_id: run.get("status") for run_id, run in later.view.runs.items()}
        return mine == theirs

    def final_run(self) -> dict[str, Any] | None:
        """The latest run, once the stream is current and every run of the thread is terminal; else ``None``. Run ordinals
        must be distinct positive integers, or which run is the latest is unknown (``ProtocolError``)."""

        if not self.current or not self.view.runs or not self.quiescent():
            return None
        ordinals = [run.get("ordinal") for run in self.view.runs.values()]
        if any(not isinstance(o, int) or isinstance(o, bool) or o < 1 for o in ordinals) or len(set(ordinals)) != len(ordinals):
            raise ProtocolError("run ordinals do not order the runs")
        return dict(max(self.view.runs.values(), key=lambda run: run["ordinal"]))


def _items(value: Any) -> list[Any]:
    """A projection list field, or nothing when the server sent some other shape."""

    return value if isinstance(value, list) else []
