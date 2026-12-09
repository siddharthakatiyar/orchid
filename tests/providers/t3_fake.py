"""A fake T3 Code orchestration server for the ``t3_thread_v1`` tests.

It speaks the same JSON frames as ``providers.t3_protocol`` (Effect RPC over WebSocket), enforces
the bearer header and the orchestration-protocol query parameter, makes ``launchThread`` idempotent
by ``commandId``, keeps a per-thread event log with sequence numbers that ``subscribeThread`` can
replay from, and lets each test script what the "worker" does. Nothing here touches a real T3 app.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any

import websockets
from websockets.asyncio.server import serve

TOKEN = "t3-test-bearer-0123456789abcdef"
_SILENT = logging.Logger("fake-t3")
_SILENT.addHandler(logging.NullHandler())
_SILENT.setLevel(logging.CRITICAL + 1)


class FakeThread:
    def __init__(self, server: "FakeT3Server", thread_id: str, launch: dict[str, Any], runtime_mode: str) -> None:
        self.server = server
        self.id = thread_id
        self.launch = launch
        self.runtime_mode = runtime_mode
        self.events: list[tuple[int, dict[str, Any]]] = []
        self.runs: dict[str, dict[str, Any]] = {}
        self.projected: dict[str, dict[str, dict[str, Any]]] = {
            "providerTurns": {}, "runtimeRequests": {}, "nodes": {}, "attempts": {}, "turnItems": {},
            "subagents": {}, "providerThreads": {},
        }
        self.decisions: dict[str, str] = {}
        self.answered_commands: set[str] = set()
        self.dispatched: list[dict[str, Any]] = []
        self.dispatched_all: list[dict[str, Any]] = []  # every dispatched command, whatever its type
        self.interrupts: list[dict[str, Any]] = []
        self.interrupts_refused: list[dict[str, Any]] = []
        self.thread_stops: list[dict[str, Any]] = []
        self.responds_refused: list[dict[str, Any]] = []
        self.replays: list[dict[str, Any]] = []  # dispatches answered from a receipt (never applied again)
        self.subscriptions: list[int | None] = []  # afterSequence of every subscribe
        self.changed = asyncio.Event()
        self.connections: set[Any] = set()
        self.decision_events: dict[str, asyncio.Event] = {}
        self.resubscribed = asyncio.Event()
        self.script_task: asyncio.Task[None] | None = None

    # -- projection ---------------------------------------------------------------------------
    def projection(self) -> dict[str, Any]:
        selection = self.launch["modelSelection"]
        return {
            "thread": {
                "id": self.id,
                "runtimeMode": self.runtime_mode,
                "providerInstanceId": selection["instanceId"],
                "modelSelection": selection,
                "worktreePath": self.launch["workspaceStrategy"].get("worktreePath"),
                "projectId": self.launch.get("projectId"),
            },
            "runs": list(self.runs.values()),
            **{name: list(items.values()) for name, items in self.projected.items()},
        }

    # -- scripting helpers --------------------------------------------------------------------
    async def emit(self, event_type: str, payload: dict[str, Any]) -> int:
        if event_type == "run.updated" and payload.get("status") in _TERMINAL and self.server.settle_items_on_run_end:
            # Like the real server: a run's tool items are settled before the run itself ends, so nothing is left looking
            # like background work T3 would wait on.
            for item_id, item in list(self.projected["turnItems"].items()):
                if item.get("type") in ("command_execution", "dynamic_tool", "subagent") and item.get("status") in (
                    "pending", "running", "waiting",
                ):
                    await self.emit("turn-item.updated", {**item, "id": item_id, "status": "completed"})
        sequence = len(self.events) + 1
        event = {"id": f"evt-{sequence}", "threadId": self.id, "type": event_type, "payload": payload}
        self.events.append((sequence, event))
        if event_type in ("run.created", "run.updated"):
            self.runs[payload["id"]] = {**self.runs.get(payload["id"], {}), **payload}
        projected = {"provider-turn.updated": "providerTurns", "runtime-request.updated": "runtimeRequests",
                     "node.updated": "nodes", "run-attempt.updated": "attempts",
                     "turn-item.updated": "turnItems", "subagent.updated": "subagents",
                     "provider-thread.updated": "providerThreads"}.get(event_type)
        if projected == "providerThreads":
            self.projected[projected][payload["id"]] = dict(payload)  # 0.1.15 ``upsertById``: the whole record
        elif projected:
            self.projected[projected][payload["id"]] = {**self.projected[projected].get(payload["id"], {}), **payload}
        if event_type == "run.output-submitted":
            self.runs.setdefault(payload["runId"], {"id": payload["runId"]})["output"] = payload["output"]
        self.changed.set()
        return sequence

    async def wait_decision(self, request_id: str, timeout: float = 10.0) -> str:
        event = self.decision_events.setdefault(request_id, asyncio.Event())
        await asyncio.wait_for(event.wait(), timeout)
        return self.decisions[request_id]

    async def drop_connections(self) -> None:
        for connection in list(self.connections):
            await connection.close()

    async def wait_resubscribe(self, timeout: float = 10.0) -> None:
        self.resubscribed.clear()
        await asyncio.wait_for(self.resubscribed.wait(), timeout)

    async def run_started(self, run_id: str = "run-1") -> None:
        await self.emit("run.created", {"id": run_id, "ordinal": 1, "status": "running"})

    async def turn_usage(self, turn_id: str, **usage: Any) -> None:
        await self.emit("provider-turn.updated", {"id": turn_id, "turnTokenUsage": {"usageStatus": "complete", **usage}})

    async def ask(self, request_id: str, kind: str, *, detail_after: float | None = None, **detail: Any) -> None:
        """A pending approval as 0.1.13 records it: the request carries only its kind and ``nativeRequestRef``; the command
        (or path) is on turn items: the tool item (``command_execution.input`` / ``file_change.fileName``, just *before*
        the request) and the ``approval_request`` item (``prompt``, just *after* it, ``detail_after`` seconds later here)."""

        prompt = detail.pop("command", None) or detail.pop("path", None)
        native = f"toolu_{request_id}"
        if prompt is not None and detail_after is None:
            body = {"type": "command_execution", "input": prompt} if kind == "command" else {"type": "file_change", "fileName": prompt}
            await self.emit("turn-item.updated", {
                "id": f"turn-item:{native}", "nativeItemRef": {"driver": "claudeAgent", "nativeId": native}, "status": "running", **body,
            })
        await self.emit(
            "runtime-request.updated",
            {"id": request_id, "nodeId": f"node-{request_id}", "kind": kind, "status": "pending",
             "nativeRequestRef": {"driver": "claudeAgent", "nativeId": native, "strength": "strong"}, **detail},
        )
        if prompt is not None:
            if detail_after is not None:
                await asyncio.sleep(detail_after)
            await self.emit("turn-item.updated", {
                "id": f"turn-item:approval:{request_id}", "type": "approval_request", "requestId": request_id,
                "requestKind": kind, "prompt": prompt, "status": "waiting",
            })

    async def finish(self, value: dict[str, Any], run_id: str = "run-1") -> None:
        await self.emit("run.output-submitted", {"runId": run_id, "output": {"value": value, "submittedAt": "2026-12-04T10:00:00Z"}})
        await self.emit("run.updated", {"id": run_id, "ordinal": 1, "status": "completed"})

    async def fail_usage_limit(self, reset_at: str | None, run_id: str = "run-1") -> None:
        failure: dict[str, Any] = {"class": "usage_limit", "message": "limit", "code": None, "retryable": True}
        if reset_at:
            failure["resetAt"] = reset_at
        # 0.1.13: the failure is an ``error`` turn item, not a field of the run.
        await self.emit("turn-item.updated", {"id": "turn-item:error-1", "type": "error", "status": "failed", "failure": failure})
        await self.emit("run.updated", {"id": run_id, "ordinal": 1, "status": "failed"})


Script = Callable[[FakeThread, dict[str, Any]], Awaitable[None]]


def _takes_feedback(request: dict[str, Any] | None, payload: dict[str, Any]) -> bool:
    capability = (request or {}).get("responseCapability")
    return (
        isinstance(capability, dict) and capability.get("type") == "live" and capability.get("supportsFeedback") is True
        and (request or {}).get("kind") != "user_input" and payload.get("decision") == "decline"
        and bool(str(payload.get("feedback") or "").strip())
    )
_TERMINAL = ("completed", "failed", "cancelled", "interrupted", "rolled_back")


def dispatch_failure(request_id: str, payload: dict[str, Any], name: str) -> dict[str, Any]:
    """The Exit frame T3 0.1.15 sends when ``orchestration.dispatchCommand`` fails: the server error is wrapped in
    ``OrchestrationV2DispatchCommandError`` and travels as its ``cause``, a Defect encoded with ``name`` (not ``_tag``)."""

    message = f"Command {payload.get('commandId')} failed: {name}"
    return {"_tag": "Exit", "requestId": request_id, "exit": {"_tag": "Failure", "cause": [{"_tag": "Fail", "error": {
        "_tag": "OrchestrationV2DispatchCommandError", "commandId": payload.get("commandId"),
        "commandType": payload.get("type"), "message": message, "detail": message,
        "cause": {"name": name, "message": message}}}]}}


class FakeT3Server:
    def __init__(
        self,
        script: Script | None = None,
        *,
        token: str = TOKEN,
        runtime_mode: str = "approval-required",
        server_config: dict[str, Any] | None = None,
        honor_interrupts: bool = True,
        config_delay: float = 0.0,
    ) -> None:
        self.config_delay = config_delay  # seconds server.getConfig takes to answer
        self.drop_after_respond: set[str] = set()  # request ids whose answer is applied but never acknowledged
        self.drop_after_dispatch = False  # True: the next prompt is applied (its script starts) but never acknowledged
        # Replaces the projection of every subscribe snapshot (a malformed or foreign snapshot), when set.
        self.snapshot_override: Callable[[FakeThread], Any] | None = None
        self.script = script
        self.honor_interrupts = honor_interrupts  # False: an interrupt is recorded but the run keeps going
        self.settle_items_on_run_end = True
        # Called once, right after the first full snapshot of a thread is sent (0.1.15 sends the snapshot, then streams the
        # events after it: whatever this emits reaches the subscriber only after the snapshot).
        self.after_snapshot: Callable[[FakeThread], Awaitable[None]] | None = None
        self.drop_on_launch = False  # True: the next launchThread is not applied and its connection drops
        # 0.1.15 command receipts (``dispatchCommandWithReceipt``), by commandId: ``("accepted", result)`` for a command
        # applied, ``("rejected", None)`` for one refused while it was dispatched. Any later dispatch with that commandId
        # replays the receipt before its payload is read: the accepted result, or ``OrchestratorCommandPreviouslyRejectedError``.
        # Schema failures (a missing key) are refused before dispatch and leave no receipt. Tests may seed it.
        self.receipts: dict[str, tuple[str, Any]] = {}
        self.fail_next_respond = 0  # the next N answers are refused while dispatched (``OrchestratorDispatchError``)
        # Called after a run is interrupted (0.1.15 restarts/continuations and queued runs start like this); may emit.
        self.after_interrupt: Callable[[FakeThread, dict[str, Any]], Awaitable[None]] | None = None
        self.token = token
        self.runtime_mode = runtime_mode
        self.server_config = (
            server_config if server_config is not None
            else {"settings": {"snoozeLimitedThreads": False}, "environment": {"serverVersion": "0.1.13"}}
        )
        self.threads: dict[str, FakeThread] = {}
        self.by_command: dict[str, str] = {}
        self.launches: list[dict[str, Any]] = []
        self.paths: list[str] = []
        self.auth_headers: list[str] = []
        self.calls: list[str] = []
        self.url = ""
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop: asyncio.Future[None] | None = None

    # -- lifecycle (own thread + loop, so the adapter can use asyncio.run in the test thread) --
    def __enter__(self) -> "FakeT3Server":
        ready = threading.Event()

        def run() -> None:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._loop.run_until_complete(self._main(ready))

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        assert ready.wait(10), "fake T3 server did not start"
        return self

    def __exit__(self, *_exc: object) -> None:
        assert self._loop is not None and self._thread is not None
        self._loop.call_soon_threadsafe(lambda: self._stop and self._stop.set_result(None))
        self._thread.join(10)

    async def _main(self, ready: threading.Event) -> None:
        self._stop = asyncio.get_running_loop().create_future()
        async with serve(self._handle, "127.0.0.1", 0, process_request=self._gate, logger=_SILENT) as server:
            port = server.sockets[0].getsockname()[1]
            self.url = f"ws://127.0.0.1:{port}/ws"
            ready.set()
            await self._stop
            # A scripted worker may still be waiting (a stuck or never-answered run): stop it here, so the loop does not
            # close with a pending task.
            scripts = [t.script_task for t in self.threads.values() if t.script_task is not None and not t.script_task.done()]
            for task in scripts:
                task.cancel()
            await asyncio.gather(*scripts, return_exceptions=True)

    def _gate(self, connection: Any, request: Any) -> Any:
        self.paths.append(request.path)
        header = request.headers.get("Authorization", "")
        self.auth_headers.append(header)
        if "orchestrationProtocol=2" not in request.path:
            return connection.respond(HTTPStatus.UPGRADE_REQUIRED, "protocol\n")
        if header != f"Bearer {self.token}":
            return connection.respond(HTTPStatus.UNAUTHORIZED, "unauthorized\n")
        return None

    # -- protocol -----------------------------------------------------------------------------
    async def _handle(self, connection: Any) -> None:
        tasks: set[asyncio.Task[None]] = set()
        try:
            async for raw in connection:
                frame = json.loads(raw)
                if frame.get("_tag") == "Request":
                    task = asyncio.create_task(self._request(connection, frame))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
        except websockets.ConnectionClosed:
            pass
        finally:
            for task in tasks:
                task.cancel()

    @staticmethod
    async def _send(connection: Any, frame: dict[str, Any]) -> None:
        try:
            await connection.send(json.dumps(frame))
        except websockets.ConnectionClosed:
            pass

    async def _succeed(self, connection: Any, request_id: str, value: Any) -> None:
        await self._send(connection, {"_tag": "Exit", "requestId": request_id, "exit": {"_tag": "Success", "value": value}})

    async def _request(self, connection: Any, frame: dict[str, Any]) -> None:
        request_id, tag, payload = frame["id"], frame["tag"], frame["payload"]
        self.calls.append(tag)
        if tag == "server.getConfig":
            if self.config_delay:
                await asyncio.sleep(self.config_delay)
            await self._succeed(connection, request_id, self.server_config)
        elif tag == "orchestration.launchThread":
            await self._launch(connection, request_id, payload)
        elif tag == "orchestration.dispatchCommand":
            await self._command(connection, request_id, payload)
        elif tag == "orchestration.subscribeThread":
            await self._subscribe(connection, request_id, payload)
        else:
            await self._send(connection, {"_tag": "Exit", "requestId": request_id, "exit": {"_tag": "Failure"}})

    async def _launch(self, connection: Any, request_id: str, payload: dict[str, Any]) -> None:
        self.launches.append(payload)
        if self.drop_on_launch:
            self.drop_on_launch = False
            await connection.close()
            return
        command_id = payload["commandId"]
        existing = self.by_command.get(command_id)
        resumed = existing is not None
        if existing is None:
            thread_id = f"thread-{len(self.threads) + 1}"
            self.threads[thread_id] = FakeThread(self, thread_id, payload, self.runtime_mode)
            self.by_command[command_id] = thread_id
        else:
            thread_id = existing
        thread = self.threads[thread_id]
        await self._succeed(
            connection, request_id,
            {"threadId": thread_id, "projection": thread.projection(), "resumed": resumed, "sequence": len(thread.events)},
        )

    async def _reject(self, connection: Any, request_id: str, payload: dict[str, Any], tag: str = "OrchestratorDispatchError") -> None:
        """A command refused while it was dispatched: T3 commits a ``rejected`` receipt for its commandId first."""

        self.receipts.setdefault(payload["commandId"], ("rejected", None))
        await self._send(connection, dispatch_failure(request_id, payload, tag))

    async def _command(self, connection: Any, request_id: str, payload: dict[str, Any]) -> None:
        thread = self.threads[payload["threadId"]]
        kind = payload["type"]
        thread.dispatched_all.append(payload)
        receipt = self.receipts.get(payload.get("commandId"))
        if receipt is not None:  # 0.1.15 ``replayCommandReceipt``: the payload is never looked at
            thread.replays.append(payload)
            if receipt[0] == "rejected":
                await self._send(connection, dispatch_failure(request_id, payload, "OrchestratorCommandPreviouslyRejectedError"))
            else:
                await self._succeed(connection, request_id, receipt[1])
            return
        if kind == "message.dispatch":
            if "createdBy" not in payload or "creationSource" not in payload:  # the real server's schema rejects it
                await self._send(connection, {"_tag": "Exit", "requestId": request_id, "exit": {
                    "_tag": "Failure", "cause": [{"_tag": "Die", "defect": 'Missing key\n  at ["createdBy"]'}]}})
                return
            thread.dispatched.append(payload)
            self.receipts[payload["commandId"]] = ("accepted", {"sequence": len(thread.events)})
            if self.script is not None and thread.script_task is None:
                thread.script_task = asyncio.create_task(self.script(thread, payload))
            if self.drop_after_dispatch:
                # The prompt is accepted (the worker starts) but its acknowledgement is lost with the connection.
                self.drop_after_dispatch = False
                await connection.close()
                return
        elif kind == "runtime-request.respond":
            if "feedback" in payload and not _takes_feedback(thread.projected["runtimeRequests"].get(payload["requestId"]), payload):
                # 0.1.15 ``dispatchRuntimeRequestRespond``: "Feedback requires a live approval that supports it and a
                # decline decision." The whole answer is refused; nothing is applied.
                thread.responds_refused.append(payload)
                await self._reject(connection, request_id, payload)
                return
            if self.fail_next_respond:
                self.fail_next_respond -= 1
                thread.responds_refused.append(payload)
                await self._reject(connection, request_id, payload)
                return
            self.receipts[payload["commandId"]] = ("accepted", {"sequence": len(thread.events)})
            # Like the real server: the first answer per commandId wins; a replay with the same commandId is a no-op.
            if payload["commandId"] not in thread.answered_commands:
                thread.answered_commands.add(payload["commandId"])
                thread.decisions.setdefault(payload["requestId"], payload["decision"])
            thread.decision_events.setdefault(payload["requestId"], asyncio.Event()).set()
            if payload["requestId"] in self.drop_after_respond:
                # The answer is applied but its acknowledgement is lost: the connection drops before the reply.
                self.drop_after_respond.discard(payload["requestId"])
                await connection.close()
                return
        elif kind == "run.interrupt":
            if not payload.get("runId"):  # required by the 0.1.15 command schema (``runId: RunId``)
                thread.interrupts_refused.append(payload)
                await self._send(connection, {"_tag": "Exit", "requestId": request_id, "exit": {
                    "_tag": "Failure", "cause": [{"_tag": "Die", "defect": 'Missing key\n  at ["runId"]'}]}})
                return
            if thread.runs.get(payload["runId"], {}).get("status") == "queued":
                # 0.1.15: a queued run has no provider turn: "Run <id> is not interruptible." (use queued-run.cancel)
                thread.interrupts_refused.append(payload)
                await self._reject(connection, request_id, payload)
                return
            thread.interrupts.append(payload)
            # Like the real server: only the named run is interrupted (any other run of the thread keeps going).
            run = thread.runs.get(payload["runId"])
            live = run is not None and run.get("status") not in ("completed", "failed", "cancelled", "interrupted", "rolled_back")
            if self.honor_interrupts and live:
                if thread.script_task is not None and not thread.script_task.done():
                    thread.script_task.cancel()
                await thread.emit("run.updated", {"id": run["id"], "ordinal": run.get("ordinal", 1), "status": "interrupted"})
                if self.after_interrupt is not None:
                    await self.after_interrupt(thread, run)
        elif kind == "thread.stop":
            thread.thread_stops.append(payload)
            if self.honor_interrupts:
                await self._thread_stop(thread)
        elif kind == "queued-run.cancel":
            thread.interrupts.append(payload)
            run = thread.runs.get(payload["runId"])
            if run is not None and run.get("status") == "queued":
                await thread.emit("run.updated", {"id": run["id"], "ordinal": run.get("ordinal", 1), "status": "cancelled"})
        result = {"sequence": len(thread.events)}
        self.receipts.setdefault(payload["commandId"], ("accepted", result))
        await self._succeed(connection, request_id, result)

    async def _thread_stop(self, thread: FakeThread) -> None:
        """0.1.15 ``dispatchThreadStop``: interrupt the running run; else, when background work is left after the runs
        settled, interrupt that work (the settled run keeps its status); app-owned delegated tasks are stopped too."""

        running = [run for run in thread.runs.values() if run.get("status") in ("preparing", "starting", "running")]
        if running:
            run = max(running, key=lambda candidate: candidate.get("ordinal", 0))
            if thread.script_task is not None and not thread.script_task.done():
                thread.script_task.cancel()
            await thread.emit("run.updated", {"id": run["id"], "ordinal": run.get("ordinal", 1), "status": "interrupted"})
            return
        for pt_id, pt in list(thread.projected["providerThreads"].items()):
            if pt.get("pendingBackgroundTasks"):
                await thread.emit("provider-thread.updated", {**pt, "id": pt_id, "pendingBackgroundTasks": []})
        for item_id, item in list(thread.projected["turnItems"].items()):
            if item.get("type") in ("command_execution", "dynamic_tool", "subagent") and item.get("status") in (
                "pending", "running", "waiting",
            ):
                await thread.emit("turn-item.updated", {**item, "id": item_id, "status": "interrupted"})
        for sub_id, sub in list(thread.projected["subagents"].items()):
            if sub.get("status") in ("pending", "running", "waiting"):
                await thread.emit("subagent.updated", {**sub, "id": sub_id, "status": "interrupted"})

    async def _subscribe(self, connection: Any, request_id: str, payload: dict[str, Any]) -> None:
        thread = self.threads[payload["threadId"]]
        after = payload.get("afterSequence")
        thread.subscriptions.append(after)
        thread.connections.add(connection)
        thread.resubscribed.set()
        sent = after or 0
        try:
            if after is None:
                projection = self.snapshot_override(thread) if self.snapshot_override is not None else thread.projection()
                values = [{"kind": "snapshot", "snapshotSequence": len(thread.events), "projection": projection}]
                sent = len(thread.events)
                values.append({"kind": "synchronized"})
                await self._send(connection, {"_tag": "Chunk", "requestId": request_id, "values": values})
                if self.after_snapshot is not None:
                    hook, self.after_snapshot = self.after_snapshot, None
                    await hook(thread)
            while True:
                pending = [(seq, event) for seq, event in thread.events if seq > sent]
                if pending:
                    values = [{"kind": "event", "sequence": seq, "event": event} for seq, event in pending]
                    sent = pending[-1][0]
                    await self._send(connection, {"_tag": "Chunk", "requestId": request_id, "values": values})
                    continue
                thread.changed.clear()
                if any(seq > sent for seq, _ in thread.events):
                    continue
                await thread.changed.wait()
        finally:
            thread.connections.discard(connection)
