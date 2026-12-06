"""Minimal asyncio client for T3 Code's orchestration WebSocket (Effect RPC over JSON frames).

The bearer token lives in :class:`Secret`, whose ``repr``/``str`` never show it, and it is sent only
in the ``Authorization`` header of the upgrade request. It is never part of the URL, a frame, an
exception message or a log line.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from collections.abc import Mapping
from typing import Any

from .t3_protocol import ack_frame, interrupt_frame, pong_frame, request_frame, websocket_query


class T3Error(Exception):
    """A T3 call failed. ``code`` is a short stable identifier safe to persist; ``str()`` is too."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        # Only server-side error *tags* (e.g. ``OrchestrationV2ThreadLaunchError``), never messages or payloads.
        self.detail = detail


class Secret:
    """A string that refuses to print itself."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret(<redacted>)"

    __str__ = __repr__

    def __reduce__(self) -> Any:  # pragma: no cover - defensive: never pickle a secret
        raise TypeError("Secret cannot be pickled")


# websockets logs every handshake header at DEBUG, Authorization included. Give it a logger that
# is not in the logging tree and emits nothing, so the token cannot reach any handler.
_WIRE_LOGGER = logging.Logger("orchid.t3.wire")
_WIRE_LOGGER.addHandler(logging.NullHandler())
_WIRE_LOGGER.setLevel(logging.CRITICAL + 1)


class T3Client:
    """One connection, many concurrent calls and streams, demultiplexed by request id."""

    def __init__(self, url: str, token: Secret, *, open_timeout: float = 10.0, call_timeout: float = 30.0) -> None:
        self._url = websocket_query(url)
        self._token = token
        self._open_timeout = open_timeout
        self._call_timeout = call_timeout
        self._ws: Any = None
        self._reader: asyncio.Task[None] | None = None
        self._queues: dict[str, asyncio.Queue[Any]] = {}
        self._ids = itertools.count(1)

    async def __aenter__(self) -> "T3Client":
        import websockets

        try:
            self._ws = await websockets.connect(
                self._url,
                additional_headers={"Authorization": f"Bearer {self._token.reveal()}"},
                open_timeout=self._open_timeout,
                max_size=32 * 1024 * 1024,
                # Never through an ambient HTTP(S)_PROXY / ALL_PROXY: the upgrade carries the bearer token, and a
                # proxy would receive it (in clear text for ws://). The T3 URL is always dialled directly.
                proxy=None,
                logger=_WIRE_LOGGER,
            )
        except Exception as error:  # never chain: the exception text could echo request details
            raise T3Error(_connect_code(error)) from None
        self._reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
        if self._ws is not None:
            await self._ws.close()

    # -- reading ------------------------------------------------------------------------------
    async def _read(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    frames = json.loads(raw)
                except ValueError:
                    continue
                for frame in frames if isinstance(frames, list) else [frames]:
                    try:
                        await self._dispatch(frame)
                    except (AttributeError, TypeError, ValueError, KeyError):
                        continue  # a malformed frame is ignored; it must not close every stream
        except Exception:
            pass
        finally:
            for queue in self._queues.values():
                queue.put_nowait(("closed", None))

    async def _dispatch(self, frame: Any) -> None:
        if not isinstance(frame, Mapping):
            return
        tag = frame.get("_tag")
        if tag == "Ping":
            await self._send(pong_frame())
            return
        request_id = frame.get("requestId")
        queue = self._queues.get(request_id) if isinstance(request_id, str) else None
        if queue is None:
            return
        if tag == "Chunk":
            values = frame.get("values")
            for value in values if isinstance(values, list) else []:
                queue.put_nowait(("value", value))
            await self._send(ack_frame(request_id))
        elif tag == "Exit":
            exit_value = frame.get("exit")
            if isinstance(exit_value, Mapping) and exit_value.get("_tag") == "Success":
                queue.put_nowait(("exit", exit_value.get("value")))
            else:
                queue.put_nowait(("failure", _failure_tags(exit_value)))
        elif tag in ("Defect", "ClientProtocolError"):
            queue.put_nowait(("failure", None))

    async def _send(self, frame: Mapping[str, Any]) -> None:
        await self._ws.send(json.dumps(frame, separators=(",", ":")))

    # -- calls --------------------------------------------------------------------------------
    async def _open(self, tag: str, payload: Mapping[str, Any]) -> tuple[str, asyncio.Queue[Any]]:
        request_id = str(next(self._ids))
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self._queues[request_id] = queue
        try:
            await self._send(request_frame(request_id, tag, payload))
        except Exception:  # the socket is closed (or closing): callers take the reconnect path, not an error path
            self._queues.pop(request_id, None)
            raise T3Error("t3_connection_closed") from None
        return request_id, queue

    async def call(self, tag: str, payload: Mapping[str, Any]) -> Any:
        request_id, queue = await self._open(tag, payload)
        try:
            kind, value = await asyncio.wait_for(queue.get(), self._call_timeout)
        except asyncio.TimeoutError:
            raise T3Error("t3_call_timeout") from None
        finally:
            self._queues.pop(request_id, None)
        if kind == "exit":
            return value
        raise T3Error("t3_connection_closed" if kind == "closed" else "t3_call_failed", value if kind == "failure" else None)

    def stream(self, tag: str, payload: Mapping[str, Any], *, poll: float = 0.2) -> "T3Stream":
        """Yield stream values; yield ``None`` every ``poll`` seconds of silence so the caller can
        check cancellation and deadlines. Ends when the server closes the stream. ``backlog()`` tells
        whether values already received are still waiting to be read."""

        return T3Stream(self, tag, payload, poll)


class T3Stream:
    """One subscription. Requested on the first read; ``aclose`` ends it (an ``Interrupt`` frame)."""

    def __init__(self, client: T3Client, tag: str, payload: Mapping[str, Any], poll: float) -> None:
        self._client, self._tag, self._payload, self._poll = client, tag, payload, poll
        self._request_id: str | None = None
        self._queue: asyncio.Queue[Any] | None = None
        self._done = False

    def __aiter__(self) -> "T3Stream":
        return self

    def backlog(self) -> int:
        """Items received from the server and not read yet (a value, the end, or a failure)."""

        return self._queue.qsize() if self._queue is not None and not self._done else 0

    async def __anext__(self) -> Any:
        if self._done:
            raise StopAsyncIteration
        if self._queue is None:
            self._request_id, self._queue = await self._client._open(self._tag, self._payload)
        try:
            kind, value = await asyncio.wait_for(self._queue.get(), self._poll)
        except asyncio.TimeoutError:
            return None
        if kind == "value":
            return value
        await self.aclose()
        if kind == "exit":
            raise StopAsyncIteration
        raise T3Error("t3_connection_closed" if kind == "closed" else "t3_stream_failed")

    async def aclose(self) -> None:
        if self._done:
            return
        self._done = True
        if self._request_id is None:
            return
        self._client._queues.pop(self._request_id, None)
        try:
            await self._client._send(interrupt_frame(self._request_id))
        except Exception:
            pass


def _failure_tags(exit_value: Any) -> str | None:
    """The error names inside a failed Exit (``Fail``/``Die`` and the typed error), as a short safe string.

    Typed errors carry ``_tag``. A server error wrapped as a ``Defect`` (T3 0.1.15 wraps every dispatchCommand failure in
    ``OrchestrationV2DispatchCommandError`` whose ``cause`` is such a defect) is encoded with ``name`` instead, so
    ``name`` counts where ``_tag`` is absent."""

    tags: list[str] = []

    def walk(value: Any, depth: int) -> None:
        if depth < 0:
            return
        if isinstance(value, Mapping):
            tag = value.get("_tag") if "_tag" in value else value.get("name")
            if isinstance(tag, str) and tag.replace("_", "").isalnum() and len(tag) <= 80:
                tags.append(tag)
            for key in ("cause", "error"):
                walk(value.get(key), depth - 1)
        elif isinstance(value, list):
            for child in value:
                walk(child, depth - 1)

    walk(exit_value, 6)
    return ">".join(dict.fromkeys(tags)) or None


def _connect_code(error: Exception) -> str:
    status = getattr(getattr(error, "response", None), "status_code", None)
    if status in (401, 403):
        return "t3_auth_rejected"
    if status == 426:
        return "t3_protocol_incompatible"
    return "t3_connect_failed"


__all__ = ["Secret", "T3Client", "T3Error", "T3Stream"]
