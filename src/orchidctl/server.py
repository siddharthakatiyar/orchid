"""Loopback HTTP transport for the Execution API v1 (``orchidctl serve``).

A thin layer over :mod:`orchidctl.service`, the same functions ``orchidctl`` calls. Requests never
drive task state directly: ``POST /v1/tasks`` writes a ``DRAFT`` task into the durable intake and the
supervisor reconciles it, exactly as with ``orchidctl submit``. Standard library only.

Security model: bind to a loopback address only (anything else is refused before a socket is opened),
require ``Authorization: Bearer <token>`` on every request (compared in constant time), and reject
``Host`` headers that are not loopback names (DNS-rebinding defence). The token comes from a regular
file owned by the user with mode 0600 (opened once with ``O_NOFOLLOW`` and vetted with ``fstat`` on the opened
descriptor), or from ``$ORCHID_API_TOKEN``. The token is removed from the environment before any subprocess (git)
can inherit it.

Resource model: request snapshots are taken under a short lock and the lock is released before any socket write;
concurrent handlers are bounded (excess connections get a JSON ``503``); and every request has a read deadline and a
write deadline on top of the per-recv socket timeout, so a trickling or non-reading client cannot hold a thread.
Every failure at the HTTP layer, including protocol errors raised by the standard library, is a JSON ``error``.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import io
import ipaddress
import json
import math
import os
import re
import socket
import stat
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from git.mirror import redact

from . import plans, service
from .service import CliError, Context

TOKEN_ENV = "ORCHID_API_TOKEN"
TOKEN_FILE_ENV = "ORCHID_API_TOKEN_FILE"
MIN_TOKEN_LENGTH = 16
MAX_BODY_BYTES = 1024 * 1024
_MAX_JSON_DEPTH = 128
DEFAULT_PORT = 8765
MAX_TOKEN_FILE_BYTES = 4096
MAX_HANDLERS = 32  # concurrent request threads; further connections get 503 overloaded
READ_DEADLINE = 30.0  # seconds to receive a whole request (request line, headers, body)
WRITE_DEADLINE = 30.0  # seconds to send a whole response
_CONTENT_LENGTH = re.compile(r"[0-9]{1,12}")  # ASCII digits only (str.isdigit accepts e.g. superscripts)
_LIMIT = re.compile(r"[0-9]{1,6}")

_TASK_PATH = re.compile(r"^/v1/tasks/([^/]+)$")
_ACTIONS_PATH = re.compile(r"^/v1/tasks/([^/]+)/actions$")
_PLAN_PATH = re.compile(r"^/v1/plans/([^/]+)$")
_PLAN_ACTIONS_PATH = re.compile(r"^/v1/plans/([^/]+)/actions$")

# CliError.code -> HTTP status. Anything unlisted falls back on the exit code.
_STATUS_BY_CODE = {
    "not_found": 404,
    "invalid_plan": 422,
    "idempotency_conflict": 409,
    "not_implemented": 501,
    "invalid_repo_url": 422,
    "base_ref_missing": 422,
    "base_sha_missing": 422,
    "base_sha_not_reachable": 422,
    "fetch_failed": 502,
    "mirror_failed": 502,
}
_STATUS_BY_EXIT = {
    service.EXIT_INVALID: 400,
    service.EXIT_NOT_FOUND: 404,
    service.EXIT_REFUSED: 409,
    service.EXIT_REPOSITORY: 502,
    service.EXIT_ROOT: 500,
}


class ServerConfigError(Exception):
    """The server was configured in a way it refuses to start with."""


def loopback_host(host: str) -> str:
    """Return the literal address to bind for ``host``, or raise unless it is loopback.

    ``localhost`` means ``127.0.0.1``; every other name is refused (it could resolve anywhere).
    """

    if host == "localhost":
        return "127.0.0.1"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ServerConfigError(
            f"refusing to bind {host!r}: only loopback addresses (127.0.0.0/8, ::1, localhost) are allowed"
        ) from None
    if not address.is_loopback:
        raise ServerConfigError(f"refusing to bind {host!r}: only loopback addresses are allowed")
    return str(address)


def read_token(token_file: str | os.PathLike[str] | None = None, environ: dict[str, str] | None = None) -> str:
    """The bearer token: ``token_file``, else ``$ORCHID_API_TOKEN_FILE``, else ``$ORCHID_API_TOKEN``."""

    env = os.environ if environ is None else environ
    path = token_file or env.get(TOKEN_FILE_ENV)
    if path:
        token = _read_token_file(Path(path))
    elif env.get(TOKEN_ENV):
        token = env[TOKEN_ENV].strip()
    else:
        raise ServerConfigError(
            f"no API token: pass --token-file, or set ${TOKEN_FILE_ENV} or ${TOKEN_ENV} "
            "(generate one with `openssl rand -hex 32`, stored in a file created with umask 077)"
        )
    if len(token) < MIN_TOKEN_LENGTH:
        raise ServerConfigError(f"the API token must be at least {MIN_TOKEN_LENGTH} characters")
    if not token.isprintable() or any(ch.isspace() for ch in token):
        raise ServerConfigError("the API token must be printable and contain no whitespace")
    return token


def scrub_token_environment(environ: dict[str, str] | None = None) -> None:
    """Remove the API token variables from the environment so no subprocess inherits them."""

    env = os.environ if environ is None else environ
    for name in (TOKEN_ENV, TOKEN_FILE_ENV):
        env.pop(name, None)
    for name in [key for key in env if re.match(r"^ORCHID_API_.*(TOKEN|SECRET)", key, re.IGNORECASE)]:
        env.pop(name, None)


def _read_token_file(path: Path) -> str:
    """Open once (no symlink, no blocking on a FIFO), vet the opened descriptor, read from that descriptor."""

    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as error:
        if error.errno in {errno.ELOOP, getattr(errno, "EMLINK", -1)}:
            raise ServerConfigError(f"token file {path} must be a regular file (not a symlink or directory)") from None
        raise ServerConfigError(f"cannot read token file {path}: {error.strerror}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ServerConfigError(f"token file {path} must be a regular file (not a symlink or directory)")
        if info.st_uid != os.getuid():
            raise ServerConfigError(f"token file {path} must be owned by the current user")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise ServerConfigError(
                f"token file {path} has mode {stat.S_IMODE(info.st_mode):04o}; it must be 0600 (chmod 600 {path})"
            )
        data = b""
        while len(data) <= MAX_TOKEN_FILE_BYTES:
            chunk = os.read(fd, 1024)
            if not chunk:
                break
            data += chunk
        if len(data) > MAX_TOKEN_FILE_BYTES:
            raise ServerConfigError(f"token file {path} is larger than {MAX_TOKEN_FILE_BYTES} bytes")
        return data.decode("utf-8").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise ServerConfigError(f"cannot read token file {path}: {error}") from None
    finally:
        os.close(fd)


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).digest()


class ExecutionApiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self, ctx: Context, host: str, port: int, token: str, *, slots_total: int = 1, max_handlers: int = MAX_HANDLERS,
        on_intake: Callable[[], None] | None = None,
    ) -> None:
        address = loopback_host(host)
        if len(token) < MIN_TOKEN_LENGTH:
            raise ServerConfigError(f"the API token must be at least {MIN_TOKEN_LENGTH} characters")
        self.address_family = socket.AF_INET6 if ":" in address else socket.AF_INET
        self.ctx = ctx
        self.slots_total = slots_total
        # Called after intake was written (a submission or an action), e.g. ``SupervisorLoop.wake`` so the loop
        # reconciles it now instead of after its idle interval.
        self.on_intake = on_intake
        self.loop: Any | None = None
        self.contracts = service.capabilities_document()["contracts"]
        self._token_digest = _digest(token)
        # Held only while a response document is computed, never across a socket read or write.
        self.lock = threading.Lock()
        self.submit_lock = threading.Lock()  # serializes mirror fetches; readers never wait on it
        self._slots = threading.BoundedSemaphore(max(1, max_handlers))
        super().__init__((address, port), _Handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._slots.acquire(blocking=False):
            self._reject_busy(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def _reject_busy(self, request: Any) -> None:
        document = {
            "schema_version": service.schema.SCHEMA_VERSION, "kind": "error", "code": "overloaded",
            "message": "too many concurrent requests; retry shortly", "details": [], "status": 503,
        }
        body = json.dumps(document, sort_keys=True).encode("utf-8")
        head = (
            "HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\nRetry-After: 1\r\nConnection: close\r\n\r\n"
        )
        try:
            request.settimeout(1.0)
            request.sendall(head.encode("ascii") + body)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)

    def intake_written(self) -> None:
        if self.on_intake is not None:
            try:
                self.on_intake()
            except Exception:  # a wake-up is an optimisation; the loop polls anyway
                pass

    def token_ok(self, presented: str) -> bool:
        return hmac.compare_digest(_digest(presented), self._token_digest)

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


class _Handler(BaseHTTPRequestHandler):
    server: ExecutionApiServer
    protocol_version = "HTTP/1.1"
    server_version = "orchid-execution-api"
    sys_version = ""
    timeout = 30.0  # seconds per socket operation; READ_DEADLINE/WRITE_DEADLINE bound the whole exchange

    def setup(self) -> None:
        super().setup()
        self.rfile.close()
        self.rfile = io.BufferedReader(_DeadlineReader(self), 65536)  # type: ignore[assignment]
        self.wfile = _DeadlineWriter(self)  # type: ignore[assignment]
        self._read_deadline = self._write_deadline = time.monotonic() + READ_DEADLINE + WRITE_DEADLINE

    def handle_one_request(self) -> None:
        self._body_read = False
        now = time.monotonic()
        self._read_deadline = now + READ_DEADLINE
        self._write_deadline = now + READ_DEADLINE + WRITE_DEADLINE
        super().handle_one_request()

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:  # noqa: ARG002
        """Protocol-level failures (unknown method, bad request line, oversized headers) are JSON too."""

        self.close_connection = True
        if self.request_version == "HTTP/0.9":  # an unparsable request line: still answer with a full response
            self.request_version = "HTTP/1.1"
        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = "error"
        name = {
            400: "invalid_request", 408: "request_timeout", 414: "uri_too_long", 431: "headers_too_large",
            501: "method_not_implemented", 505: "http_version_not_supported",
        }.get(code, "http_error")
        self._error(code, name, message or phrase)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - quiet; never log headers or bodies
        return

    # -- plumbing ---------------------------------------------------------------------------

    def _send(self, status: int, document: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        body = json.dumps(document, sort_keys=True).encode("utf-8")
        self._write_deadline = time.monotonic() + WRITE_DEADLINE
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # An early refusal can leave the POST body in the input buffer. The next
        # request must start on a new connection, and the client needs to know.
        if not self.close_connection and not self._body_read:
            lengths = self.headers.get_all("Content-Length", ())
            self.close_connection = "Transfer-Encoding" in self.headers or any(s.strip() != "0" for s in lengths)
        if self.close_connection:
            self.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(
        self, status: int, code: str, message: str, details: list[str] | None = None, headers: dict[str, str] | None = None
    ) -> None:
        document: dict[str, Any] = {
            "schema_version": service.schema.SCHEMA_VERSION, "kind": "error", "code": code,
            "message": redact(message), "details": [redact(item) for item in details or []], "status": status,
        }
        self._send(status, document, headers)

    def _cli_error(self, error: CliError) -> None:
        status = _STATUS_BY_CODE.get(error.code) or _STATUS_BY_EXIT.get(error.exit_code, 500)
        self._error(status, error.code, str(error), error.details)

    def _authorized(self) -> bool:
        host = (self.headers.get("Host") or "").strip()
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host[1:].split("]", 1)[0]
        if name not in {"localhost", "127.0.0.1", "::1"} and not _is_loopback_ip(name):
            self.close_connection = True
            self._error(403, "forbidden_host", "the Host header must be a loopback name")
            return False
        header = self.headers.get("Authorization") or ""
        scheme, _, presented = header.partition(" ")
        # Always run the comparison, so a missing or malformed header costs the same as a wrong token.
        valid = self.server.token_ok(presented.strip() if scheme.lower() == "bearer" else "")
        if not valid or scheme.lower() != "bearer" or not presented.strip():
            self.close_connection = True
            self._error(401, "unauthorized", "a valid bearer token is required",
                        headers={"WWW-Authenticate": 'Bearer realm="orchid"'})
            return False
        return True

    def _read_json(self) -> Any:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            raise _HttpError(411, "length_required", "chunked request bodies are not supported; send Content-Length")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise _HttpError(411, "length_required", "Content-Length is required")
        if len(self.headers.get_all("Content-Length") or []) > 1:
            raise _HttpError(400, "invalid_request", "Content-Length may be given only once")
        if not _CONTENT_LENGTH.fullmatch(raw_length.strip()):
            raise _HttpError(400, "invalid_request", "Content-Length is not a number")
        length = int(raw_length.strip())
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise _HttpError(413, "payload_too_large", f"request body exceeds {MAX_BODY_BYTES} bytes")
        data = self.rfile.read(length)
        if len(data) != length:
            self.close_connection = True
            raise _HttpError(400, "invalid_request", "request body is shorter than Content-Length")
        self._body_read = True
        _check_json_depth(data)
        try:
            document = json.loads(data.decode("utf-8"), parse_constant=_reject_constant, parse_float=_parse_float)
        except UnicodeDecodeError:
            raise _HttpError(400, "invalid_json", "request body is not valid JSON: body is not UTF-8") from None
        except RecursionError:
            raise _HttpError(400, "invalid_json", "request body is not valid JSON: nested too deeply") from None
        except json.JSONDecodeError as error:
            raise _HttpError(400, "invalid_json", f"request body is not valid JSON: {error.msg}") from None
        except ValueError:  # NaN/Infinity constants, non-finite or enormous numbers
            raise _HttpError(400, "invalid_json", "request body is not valid JSON: unsupported number") from None
        if service.has_unpaired_surrogate(document):
            raise _HttpError(400, "invalid_json", "request body is not valid JSON: unpaired surrogate in a string")
        return document

    # -- dispatch ---------------------------------------------------------------------------

    def _handle(self, method: str) -> None:
        try:
            if not self._authorized():
                return
            try:
                parts = urlsplit(self.path)
                query = parse_qs(parts.query, keep_blank_values=True)
            except ValueError:
                raise _HttpError(400, "invalid_request", "malformed request target") from None
            path = parts.path
            route = self._route(method, path)
            if route is None:
                self._error(404, "not_found", f"no such endpoint: {path}")
                return
            if route is False:
                self._error(405, "method_not_allowed", f"{method} is not allowed on {path}")
                return
            pin = self.headers.get("X-Orchid-Contracts")
            if pin is not None and pin != self.server.contracts["execution"] + "." + self.server.contracts["plan"]:
                self.close_connection = True
                raise _HttpError(409, "incompatible_contract", "The loaded execution and plan contracts changed")
            route(query)
        except _HttpError as error:
            self._error(error.status, error.code, error.message)
        except CliError as error:
            self._cli_error(error)
        except TimeoutError:  # read/write deadline: the client is too slow; do not keep the connection
            self.close_connection = True
            try:
                self._error(408, "request_timeout", "the request was not received in time")
            except OSError:
                pass
        except (BrokenPipeError, ConnectionError):
            self.close_connection = True
        except Exception:  # noqa: BLE001 - generic message: no exception text, traceback or secrets reach the client
            self._error(500, "internal_error", "internal error")

    def _route(self, method: str, path: str) -> Any:
        if path == "/v1/preflight":
            return self._preflight if method == "POST" else False
        if path == "/v1/task-receipts":
            return self._lookup_task if method == "POST" else False
        if path == "/v1/tasks":
            return self._post_tasks if method == "POST" else False
        if path == "/v1/events":
            return self._get_events if method == "GET" else False
        if path == "/v1/worker-settings" and getattr(self.server, "worker_settings", None):
            return {"GET": self._get_settings, "POST": self._post_settings}.get(method, False)
        if path == "/v1/capabilities":
            return self._get_capabilities if method == "GET" else False
        if path == "/v1/capacity":
            return self._get_capacity if method == "GET" else False
        if path == "/v1/plans":
            return {"POST": self._post_plans, "GET": self._get_plans}.get(method, False)
        match = _PLAN_ACTIONS_PATH.match(path)
        if match:
            return (lambda query: self._post_plan_action(match.group(1))) if method == "POST" else False
        match = _PLAN_PATH.match(path)
        if match:
            return (lambda query: self._get_plan(match.group(1))) if method == "GET" else False
        match = _ACTIONS_PATH.match(path)
        if match:
            return (lambda query: self._post_action(match.group(1))) if method == "POST" else False
        match = _TASK_PATH.match(path)
        if match:
            return (lambda query: self._get_task(match.group(1), history=_one(query, "include") == "history")) if method == "GET" else False
        return None

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._handle("OPTIONS")

    # -- endpoints --------------------------------------------------------------------------

    def _lookup_task(self, query: dict[str, list[str]]) -> None:
        # Reconcile an uncertain write even after a local Stop. Never create, fetch a mirror or wake the loop.
        task = service.receipt(self.server.ctx, self._read_json())
        self._send(200, task)

    def _post_tasks(self, query: dict[str, list[str]]) -> None:
        document = self._read_json()
        with self.server.submit_lock:  # mirror fetches serialize; the store makes intake itself atomic
            task, created = service.submit(self.server.ctx, document)
        self.server.intake_written()
        self._send(201 if created else 200, task, {"Location": f"/v1/tasks/{task['task_id']}"})

    def _get_task(self, task_id: str, *, history: bool = False) -> None:
        with self.server.lock:
            document = service.task_document(self.server.ctx, task_id, history=history)
        self._send(200, document)

    def _post_action(self, task_id: str) -> None:
        request = self._read_json()
        with self.server.lock:
            result = service.apply_action(self.server.ctx, task_id, request)
        if result["accepted"]:
            self.server.intake_written()
        self._send(200 if result["accepted"] else 409, result)

    def _get_events(self, query: dict[str, list[str]]) -> None:
        unknown = sorted(set(query) - {"since", "task_id", "limit", "plan_id", "include"})
        if unknown:
            raise _HttpError(400, "invalid_query", f"unknown query parameter(s): {', '.join(unknown)}")
        include = _one(query, "include")
        if include not in (None, "plans"):
            raise _HttpError(400, "invalid_query", "include must be 'plans'")
        cursor = service.parse_cursor(_one(query, "since"))
        limit_text = _one(query, "limit")
        if limit_text is None:
            limit = service.EVENT_PAGE_DEFAULT_LIMIT
        elif _LIMIT.fullmatch(limit_text):
            limit = int(limit_text)
        else:
            raise _HttpError(400, "invalid_limit", "limit must be a positive integer")
        with self.server.lock:
            page = service.global_event_page(self.server.ctx, cursor, task_id=_one(query, "task_id"), limit=limit,
                                             plan_id=_one(query, "plan_id"), include_plans=include == "plans")
        self._send(200, page)

    # -- plans (docs/PLANNER.md) ----------------------------------------------------------------

    def _post_plans(self, query: dict[str, list[str]]) -> None:
        document = self._read_json()
        with self.server.submit_lock:  # mirror fetches serialize, as for tasks
            plan, created = plans.create(self.server.ctx, document)
        self.server.intake_written()
        self._send(201 if created else 200, plan, {"Location": f"/v1/plans/{plan['plan_id']}"})

    def _get_plans(self, query: dict[str, list[str]]) -> None:
        unknown = sorted(set(query) - {"status"})
        if unknown:
            raise _HttpError(400, "invalid_query", f"unknown query parameter(s): {', '.join(unknown)}")
        with self.server.lock:
            document = plans.plan_list(self.server.ctx, status=_one(query, "status"))
        self._send(200, document)

    def _get_plan(self, plan_id: str) -> None:
        with self.server.lock:
            document = plans.plan_document(self.server.ctx, plan_id)
        self._send(200, document)

    def _post_plan_action(self, plan_id: str) -> None:
        request = self._read_json()
        with self.server.lock:
            result = plans.apply_action(self.server.ctx, plan_id, request)
        if result["accepted"]:
            self.server.intake_written()
        self._send(200 if result["accepted"] else 409, result)

    def _post_settings(self, query):
        change = self._read_json()
        if not isinstance(change, dict):
            raise _HttpError(400, "invalid_settings", "Expected a settings change")
        self._settings(change)

    def _get_settings(self, query):
        self._settings(None)

    def _settings(self, change):
        from .t3_engine import T3EngineError
        try:
            result = self.server.worker_settings.document(change)
        except (ValueError, T3EngineError):
            raise _HttpError(409, "invalid_settings", "Refresh models and check the selected roles and timeout") from None
        except Exception:
            raise _HttpError(503, "settings_unavailable", "Worker settings are unavailable") from None
        if change is not None:
            self.server.intake_written()
        self._send(200, {"schema_version": service.schema.SCHEMA_VERSION, **result})

    def _preflight(self, query: dict[str, list[str]]) -> None:
        self._send(200, service.preflight(self.server.ctx, self._read_json(), loop=self.server.loop))

    def _get_capabilities(self, query: dict[str, list[str]]) -> None:
        loop = self.server.loop
        self._send(200, service.capabilities_document(
            planner=loop is not None and loop.planner_for is not None,
            dispatch=loop is not None and loop.running() and self.server.ctx.store.get_control_mode()["mode"] == "RUNNING",
        ))

    def _get_capacity(self, query: dict[str, list[str]]) -> None:
        with self.server.lock:
            document = service.capacity_document(self.server.ctx, slots_total=self.server.slots_total, loop=self.server.loop)
        self._send(200, document)


class _DeadlineReader(io.RawIOBase):
    """Socket reads bounded by the request's overall read deadline as well as the per-recv timeout."""

    def __init__(self, handler: _Handler) -> None:
        self._handler = handler

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        handler = self._handler
        remaining = handler._read_deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("request read deadline exceeded")
        handler.connection.settimeout(min(handler.timeout, remaining))
        return handler.connection.recv_into(buffer)


class _DeadlineWriter(io.RawIOBase):
    """Socket writes bounded by the response's write deadline (``sendall`` is bounded as a whole)."""

    def __init__(self, handler: _Handler) -> None:
        self._handler = handler

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        handler = self._handler
        remaining = handler._write_deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("response write deadline exceeded")
        handler.connection.settimeout(min(handler.timeout, remaining))
        handler.connection.sendall(data)
        return len(data)


def _check_json_depth(data: bytes) -> None:
    """Bound container nesting before decoding, independent of Python's recursion limit."""
    if data.count(b"[") + data.count(b"{") <= _MAX_JSON_DEPTH:
        return
    depth = 0
    quoted = escaped = False
    for byte in data:
        if escaped:
            escaped = False
        elif quoted and byte == ord("\\"):
            escaped = True
        elif byte == ord('"'):
            quoted = not quoted
        elif not quoted:
            if byte in b"[{":
                depth += 1
                if depth > _MAX_JSON_DEPTH:
                    raise _HttpError(400, "invalid_json", "request body is not valid JSON: nested too deeply")
            elif byte in b"]}":
                depth -= 1


def _reject_constant(name: str) -> Any:
    raise ValueError(f"unsupported JSON constant {name}")


def _parse_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("number out of range")
    return value


class _HttpError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _one(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    if not values:
        return None
    if len(values) > 1:
        raise _HttpError(400, "invalid_query", f"{name} may be given only once")
    return values[0]


def _is_loopback_ip(name: str) -> bool:
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def make_server(
    ctx: Context, *, host: str = "127.0.0.1", port: int = DEFAULT_PORT, token: str, slots_total: int = 1,
    max_handlers: int = MAX_HANDLERS, on_intake: Callable[[], None] | None = None,
) -> ExecutionApiServer:
    return ExecutionApiServer(
        ctx, host, port, token, slots_total=slots_total, max_handlers=max_handlers, on_intake=on_intake
    )
