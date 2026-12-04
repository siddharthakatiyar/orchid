"""Loopback HTTP transport for the Execution API v1 (``orchidctl serve``).

A thin layer over :mod:`orchidctl.service`, the same functions ``orchidctl`` calls. Requests never
drive task state directly: ``POST /v1/tasks`` writes a ``READY`` task into the durable intake and the
supervisor reconciles it, exactly as with ``orchidctl submit``. Standard library only.

Security model: bind to a loopback address only (anything else is refused before a socket is opened),
require ``Authorization: Bearer <token>`` on every request (compared in constant time), and reject
``Host`` headers that are not loopback names (DNS-rebinding defence). The token comes from a regular
file owned by the user with mode 0600, or from ``$ORCHID_API_TOKEN``.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from git.mirror import redact

from . import service
from .service import CliError, Context

TOKEN_ENV = "ORCHID_API_TOKEN"
TOKEN_FILE_ENV = "ORCHID_API_TOKEN_FILE"
MIN_TOKEN_LENGTH = 16
MAX_BODY_BYTES = 1024 * 1024
DEFAULT_PORT = 8765

_TASK_PATH = re.compile(r"^/v1/tasks/([^/]+)$")
_ACTIONS_PATH = re.compile(r"^/v1/tasks/([^/]+)/actions$")

# CliError.code -> HTTP status. Anything unlisted falls back on the exit code.
_STATUS_BY_CODE = {
    "not_found": 404,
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
            "(generate one with `openssl rand -hex 32`, stored in a file with mode 0600)"
        )
    if len(token) < MIN_TOKEN_LENGTH:
        raise ServerConfigError(f"the API token must be at least {MIN_TOKEN_LENGTH} characters")
    if not token.isprintable() or any(ch.isspace() for ch in token):
        raise ServerConfigError("the API token must be printable and contain no whitespace")
    return token


def _read_token_file(path: Path) -> str:
    try:
        info = os.lstat(path)
    except OSError as error:
        raise ServerConfigError(f"cannot read token file {path}: {error.strerror}") from None
    if not stat.S_ISREG(info.st_mode):
        raise ServerConfigError(f"token file {path} must be a regular file (not a symlink or directory)")
    if info.st_uid != os.getuid():
        raise ServerConfigError(f"token file {path} must be owned by the current user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ServerConfigError(
            f"token file {path} has mode {stat.S_IMODE(info.st_mode):04o}; it must be 0600 (chmod 600 {path})"
        )
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise ServerConfigError(f"cannot read token file {path}: {error}") from None


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).digest()


class ExecutionApiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, ctx: Context, host: str, port: int, token: str, *, slots_total: int = 1) -> None:
        address = loopback_host(host)
        if len(token) < MIN_TOKEN_LENGTH:
            raise ServerConfigError(f"the API token must be at least {MIN_TOKEN_LENGTH} characters")
        self.address_family = socket.AF_INET6 if ":" in address else socket.AF_INET
        self.ctx = ctx
        self.slots_total = slots_total
        self._token_digest = _digest(token)
        self.lock = threading.Lock()  # one writer at a time over the shared state store
        super().__init__((address, port), _Handler)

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
    timeout = 30.0  # seconds; a stalled client cannot hold a handler thread forever

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - quiet; never log headers or bodies
        return

    # -- plumbing ---------------------------------------------------------------------------

    def _send(self, status: int, document: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        body = json.dumps(document, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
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
            self._error(403, "forbidden_host", "the Host header must be a loopback name")
            return False
        header = self.headers.get("Authorization") or ""
        scheme, _, presented = header.partition(" ")
        # Always run the comparison, so a missing or malformed header costs the same as a wrong token.
        valid = self.server.token_ok(presented.strip() if scheme.lower() == "bearer" else "")
        if not valid or scheme.lower() != "bearer" or not presented.strip():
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
        if not raw_length.isdigit():
            raise _HttpError(400, "invalid_request", "Content-Length is not a number")
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise _HttpError(413, "payload_too_large", f"request body exceeds {MAX_BODY_BYTES} bytes")
        data = self.rfile.read(length)
        if len(data) != length:
            self.close_connection = True
            raise _HttpError(400, "invalid_request", "request body is shorter than Content-Length")
        try:
            return json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            reason = error.msg if isinstance(error, json.JSONDecodeError) else "body is not UTF-8"
            raise _HttpError(400, "invalid_json", f"request body is not valid JSON: {reason}") from None

    # -- dispatch ---------------------------------------------------------------------------

    def _handle(self, method: str) -> None:
        if not self._authorized():
            self.close_connection = True
            return
        parts = urlsplit(self.path)
        path = parts.path
        try:
            route = self._route(method, path)
            if route is None:
                self._error(404, "not_found", f"no such endpoint: {path}")
                return
            if route is False:
                self._error(405, "method_not_allowed", f"{method} is not allowed on {path}")
                return
            route(parse_qs(parts.query, keep_blank_values=True))
        except _HttpError as error:
            self._error(error.status, error.code, error.message)
        except CliError as error:
            self._cli_error(error)
        except Exception as error:  # noqa: BLE001 - stable code, no traceback, no secrets
            self._error(500, "internal_error", f"{type(error).__name__}: {error}")

    def _route(self, method: str, path: str) -> Any:
        if path == "/v1/tasks":
            return self._post_tasks if method == "POST" else False
        if path == "/v1/events":
            return self._get_events if method == "GET" else False
        if path == "/v1/capacity":
            return self._get_capacity if method == "GET" else False
        match = _ACTIONS_PATH.match(path)
        if match:
            return (lambda query: self._post_action(match.group(1))) if method == "POST" else False
        match = _TASK_PATH.match(path)
        if match:
            return (lambda query: self._get_task(match.group(1))) if method == "GET" else False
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

    # -- endpoints --------------------------------------------------------------------------

    def _post_tasks(self, query: dict[str, list[str]]) -> None:
        document = self._read_json()
        with self.server.lock:
            task, created = service.submit(self.server.ctx, document)
        self._send(201 if created else 200, task, {"Location": f"/v1/tasks/{task['task_id']}"})

    def _get_task(self, task_id: str) -> None:
        with self.server.lock:
            self._send(200, service.task_document(self.server.ctx, task_id))

    def _post_action(self, task_id: str) -> None:
        request = self._read_json()
        with self.server.lock:
            result = service.apply_action(self.server.ctx, task_id, request)
        self._send(200 if result["accepted"] else 409, result)

    def _get_events(self, query: dict[str, list[str]]) -> None:
        unknown = sorted(set(query) - {"since", "task_id", "limit"})
        if unknown:
            raise _HttpError(400, "invalid_query", f"unknown query parameter(s): {', '.join(unknown)}")
        cursor = service.parse_cursor(_one(query, "since"))
        limit_text = _one(query, "limit")
        if limit_text is None:
            limit = service.EVENT_PAGE_DEFAULT_LIMIT
        elif limit_text.isdigit():
            limit = int(limit_text)
        else:
            raise _HttpError(400, "invalid_limit", "limit must be a positive integer")
        with self.server.lock:
            page = service.global_event_page(self.server.ctx, cursor, task_id=_one(query, "task_id"), limit=limit)
        self._send(200, page)

    def _get_capacity(self, query: dict[str, list[str]]) -> None:
        with self.server.lock:
            self._send(200, service.capacity_document(self.server.ctx, slots_total=self.server.slots_total))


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
    ctx: Context, *, host: str = "127.0.0.1", port: int = DEFAULT_PORT, token: str, slots_total: int = 1
) -> ExecutionApiServer:
    return ExecutionApiServer(ctx, host, port, token, slots_total=slots_total)
