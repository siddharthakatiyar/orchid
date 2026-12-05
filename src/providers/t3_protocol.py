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

T3_THREAD_ADAPTER_ALIAS = "t3_thread_v1"
T3_THREAD_ADAPTER_VERSION = "t3_thread_v1/1"

# The T3 Code release this engine was written and fixture-tested against.
T3_PINNED_VERSION = "0.1.13"
T3_PINNED_COMMIT = "bc0f04da94f64b5e487c598761a43b4cf06b2ac9"
# One exact T3 version (``[t3] accepted_server_versions``, and a reported ``serverVersion`` before it is recorded): numeric
# ``MAJOR.MINOR.PATCH``, then optional dot-separated ``-prerelease`` and ``+build`` identifiers of bounded length. Wildcards
# (``0.1.x``, ``0.1.*``), ranges (``>=0.1``, ``0.1.13 - 0.1.15``) and anything else are refused.
_VERSION_IDENTIFIER = r"[0-9A-Za-z-]{1,20}"
_SERVER_VERSION = re.compile(
    rf"^[0-9]{{1,6}}\.[0-9]{{1,6}}\.[0-9]{{1,6}}"
    rf"(?:-{_VERSION_IDENTIFIER}(?:\.{_VERSION_IDENTIFIER})*)?"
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

# The one runtime mode Orchid accepts for a worker. The others (auto-accept-edits, auto,
# full-access) either skip approvals or hand them to the provider's own policy.
RESTRICTED_RUNTIME_MODE = "approval-required"

# Settings that let T3 move or resume work by itself. Routing belongs to Orchid.
FORBIDDEN_SERVER_FLAGS = ("loadBalancingEnabled", "snoozeLimitedThreads", "autoResumeLimitedThreads")

DECISION_ACCEPT = "accept"
DECISION_DECLINE = "decline"
DECISIONS = ("accept", "acceptForSession", "acceptAlways", "decline", "cancel")

TERMINAL_RUN_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted", "rolled_back"})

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

    return (
        isinstance(value, str)
        and len(value) <= MAX_SERVER_VERSION_LENGTH
        and _SERVER_VERSION.fullmatch(value) is not None
    )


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
    if feedback:
        payload["feedback"] = feedback
    return payload


def interrupt_payload(*, command_id: str, thread_id: str, run_id: str | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": COMMAND_RUN_INTERRUPT,
        "commandId": safe_id(command_id, label="commandId"),
        "threadId": thread_id,
    }
    if run_id:
        payload["runId"] = run_id
    return payload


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
            "role": {"enum": ["implement", "revise", "review"]},
            "status": {"enum": ["completed", "blocked", "failed"]},
            "summary": {"type": "string", "minLength": 1},
            "input_sha": sha,
            "head_sha": {"anyOf": [sha, {"type": "null"}]},
            "commit_shas": {"type": "array", "items": sha},
            "changed_files": strings,
            "requirements_addressed": strings,
            "tests_claimed": objects,
            "findings": objects,
            "blockers": strings,
            "open_questions": strings,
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

    @property
    def is_usage_limit(self) -> bool:
        return self.failure_class == "usage_limit"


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
    return ProviderFailure(
        failure_class, retryable if isinstance(retryable, bool) else None, parse_time(failure.get("resetAt"))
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
        for key, store in (("runs", self.runs), ("attempts", self.attempts), ("runtimeRequests", self.requests),
                           ("requests", self.requests), ("nodes", self.nodes)):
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
        elif kind == "turn-item.updated":
            self._item(payload)
        elif kind == "provider-turn.updated":
            self._turn(payload)
        elif kind == "thread.runtime-mode-updated":
            mode = payload.get("runtimeMode") if "runtimeMode" in payload else payload.get("mode")
            if isinstance(mode, str):
                self.runtime_mode = mode

    def latest_run(self) -> dict[str, Any] | None:
        runs = [run for run in self.runs.values() if isinstance(run, Mapping)]
        return max(runs, key=lambda run: int(run.get("ordinal") or 0), default=None)

    def pending_requests(self) -> list[dict[str, Any]]:
        return [dict(req) for req in self.requests.values() if req.get("status") == "pending"]


def _items(value: Any) -> list[Any]:
    """A projection list field, or nothing when the server sent some other shape."""

    return value if isinstance(value, list) else []
