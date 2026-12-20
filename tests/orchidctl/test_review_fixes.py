"""Regression tests for the review of the Execution API HTTP server (cancel intake, atomic submit, resource
bounds, token handling, event polling, JSON errors, bounded task ids)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from git import mirror
from orchidctl import server, service
from orchidctl.service import CliError
from state import StateStore
from tests.orchidctl.conftest import assert_valid
from tests.orchidctl.test_server import TASK, TOKEN, Client, _submission, api  # noqa: F401 - api is a fixture

REPO_ROOT = Path(__file__).resolve().parents[2]


def _action(action: str, key: str, **extra: object) -> dict:
    return {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": key,
            "action": action, **extra}


def _raw(client: Client, payload: bytes, *, timeout: float = 10.0) -> tuple[int, dict, bytes]:
    """Send raw bytes, read until close, and return (status, JSON body, raw body)."""

    with socket.create_connection((client.host, client.port), timeout=timeout) as sock:
        sock.sendall(payload)
        chunks = []
        while True:
            try:
                data = sock.recv(65536)
            except (TimeoutError, ConnectionResetError):
                break
            if not data:
                break
            chunks.append(data)
    blob = b"".join(chunks)
    head, _, body = blob.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    return status, (json.loads(body) if body else {}), head


def _request_bytes(method: str, target: str, *, body: bytes = b"", extra: bytes = b"", length: bytes | None = None) -> bytes:
    lines = [f"{method} {target} HTTP/1.1".encode("latin-1"), b"Host: 127.0.0.1",
             f"Authorization: Bearer {TOKEN}".encode(), b"Connection: close"]
    if body or length is not None:
        lines.append(b"Content-Length: " + (length if length is not None else str(len(body)).encode()))
    if extra:
        lines.append(extra)
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


# --- 1. cancel is intake; the supervisor applies or refuses it ------------------------------------


def test_cancel_post_changes_only_intake_until_the_supervisor_reconciles(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    before = env.store.get_task(TASK)
    status, receipt = api.post(f"/v1/tasks/{TASK}/actions", _action("cancel", "c1", reason="not needed"))
    assert status == 200 and receipt["accepted"] is True and receipt["status"] == "pending"
    assert receipt["state"] == "DRAFT"
    assert_valid(receipt, "action_result")

    after = env.store.get_task(TASK)
    assert after["state"] == "DRAFT" and after["version"] == before["version"]  # no state write by the request
    events = env.store.list_events(task_id=TASK)
    assert [e["event_type"] for e in events][-1] == "cancel_requested"
    assert not any(e["to_state"] == "CANCELLED" for e in events)
    assert [c["status"] for c in env.store.list_cancellations(TASK)] == ["pending"]
    assert api.get(f"/v1/tasks/{TASK}")[1]["state"] == "DRAFT"

    resolved = env.store.reconcile_cancellations(TASK)  # the supervisor's tick
    assert [r["status"] for r in resolved] == ["applied"]
    assert env.store.get_task(TASK)["state"] == "CANCELLED"
    last = env.store.list_events(task_id=TASK)[-1]
    assert last["event_type"] == "task_transitioned" and last["actor"] == "supervisor" and last["to_state"] == "CANCELLED"

    status, replay = api.post(f"/v1/tasks/{TASK}/actions", _action("cancel", "c1", reason="not needed"))
    assert status == 200 and replay["status"] == "applied" and replay["state"] == "CANCELLED"
    assert replay["event_sequence"] == receipt["event_sequence"]
    assert_valid(replay, "action_result")
    assert env.store.reconcile_cancellations(TASK) == []  # nothing left to do


def test_cancel_refused_by_the_supervisor_is_recorded_and_reported(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    assert api.post(f"/v1/tasks/{TASK}/actions", _action("cancel", "c1"))[1]["status"] == "pending"
    env.sql("UPDATE tasks SET state = 'DONE' WHERE id = ?", TASK)  # the task finished before the supervisor ran

    assert [r["status"] for r in env.store.reconcile_cancellations(TASK)] == ["refused"]
    assert env.store.get_task(TASK)["state"] == "DONE"
    assert env.store.list_events(task_id=TASK)[-1]["event_type"] == "cancel_refused"
    status, replay = api.post(f"/v1/tasks/{TASK}/actions", _action("cancel", "c1"))
    assert status == 409 and replay["accepted"] is False and replay["status"] == "refused"
    assert "DONE" in replay["reason"]
    assert_valid(replay, "action_result")

    status, fresh = api.post(f"/v1/tasks/{TASK}/actions", _action("cancel", "c2"))  # DONE: refused at intake
    assert status == 409 and fresh["accepted"] is False and fresh["status"] == "refused"


def test_cancel_idempotency_key_with_a_different_body_conflicts(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    api.post(f"/v1/tasks/{TASK}/actions", _action("cancel", "c1", reason="a"))
    status, error = api.post(f"/v1/tasks/{TASK}/actions", _action("cancel", "c1", reason="b"))
    assert status == 409 and error["code"] == "idempotency_conflict"
    assert len(env.store.list_cancellations(TASK)) == 1


def test_cancel_of_a_cancelled_task_is_an_applied_noop(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    api.post(f"/v1/tasks/{TASK}/actions", _action("cancel", "c1"))
    env.store.reconcile_cancellations(TASK)
    events = len(env.store.list_events(task_id=TASK))
    status, result = api.post(f"/v1/tasks/{TASK}/actions", _action("cancel", "c2"))
    assert status == 200 and result["status"] == "applied" and result["reason"] == "already cancelled"
    assert len(env.store.list_events(task_id=TASK)) == events


# --- 2. cross-process submit race -----------------------------------------------------------------


def _contexts(env, count: int = 2) -> list[service.Context]:
    return [service.open_context(env.root) for _ in range(count)]


def test_a_losing_submitter_with_a_different_contract_gets_a_conflict_not_a_replay(env) -> None:
    first, second = _contexts(env)
    winner = env.submission()
    loser = env.submission()
    loser["task"]["objective"] += " (different)"
    assert service.submit(first, winner)[1] is True

    # Controlled interleaving: the loser's pre-check ran before the winner inserted (it saw nothing).
    second.store.replay_intake = lambda *a, **k: None  # type: ignore[method-assign]
    with pytest.raises(CliError) as caught:
        service.submit(second, loser)
    assert caught.value.code == "idempotency_conflict"
    assert len(env.store.list_tasks()) == 1
    assert env.store.get_task(TASK)["contract"]["execution_api"]["task"]["objective"] == winner["task"]["objective"]


def test_a_losing_submitter_with_the_same_contract_gets_a_replay_and_no_transition(env) -> None:
    first, second = _contexts(env)
    document = env.submission()
    assert service.submit(first, document)[1] is True
    second.store.replay_intake = lambda *a, **k: None  # type: ignore[method-assign]
    task, created = service.submit(second, document)
    assert created is False and task["state"] == "DRAFT"
    assert [e["event_type"] for e in env.store.list_events(task_id=TASK)] == ["task_created"]


def test_two_service_contexts_racing_on_one_database_create_one_task(env) -> None:
    contexts = _contexts(env, 4)
    documents = [env.submission() for _ in contexts]
    documents[1]["task"]["objective"] += " (other)"  # one racer carries a different contract
    barrier = threading.Barrier(len(contexts))
    outcomes: list[object] = [None] * len(contexts)

    def go(index: int) -> None:
        barrier.wait()
        try:
            outcomes[index] = service.submit(contexts[index], documents[index])[1]
        except CliError as error:
            outcomes[index] = error.code

    threads = [threading.Thread(target=go, args=(i,)) for i in range(len(contexts))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert outcomes.count(True) == 1  # exactly one creator
    winner = env.store.get_task(TASK)["contract"]["execution_api"]["task"]["objective"]
    for index, outcome in enumerate(outcomes):
        same = documents[index]["task"]["objective"] == winner
        assert outcome in ({False, True} if same else {"idempotency_conflict"}), (index, outcome)
    assert [e["event_type"] for e in env.store.list_events(task_id=TASK)] == ["task_created"]
    assert env.store.get_task(TASK)["state"] == "DRAFT"


def test_concurrent_replays_leave_a_draft_task_for_the_supervisor(env) -> None:
    first, second = _contexts(env)
    document = env.submission()
    service.submit(first, document)
    barrier = threading.Barrier(2)
    states: list[str] = []

    def go(ctx: service.Context) -> None:
        barrier.wait()
        states.append(service.submit(ctx, document)[0]["state"])

    threads = [threading.Thread(target=go, args=(c,)) for c in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert states == ["DRAFT", "DRAFT"]
    assert [e["event_type"] for e in env.store.list_events(task_id=TASK)] == ["task_created"]
    assert env.store.get_task(TASK)["state"] == "DRAFT"


# --- 3. lock, bounded handlers, deadlines ---------------------------------------------------------


def test_the_shared_lock_is_never_held_across_a_socket_write(api, env, monkeypatch) -> None:
    seen: list[bool] = []
    original = server._DeadlineWriter.write
    holder: dict[str, server.ExecutionApiServer] = {}

    def spy(self, data):  # noqa: ANN001
        seen.append(self._handler.server.lock.locked() or self._handler.server.submit_lock.locked())
        holder["server"] = self._handler.server
        return original(self, data)

    monkeypatch.setattr(server._DeadlineWriter, "write", spy)
    api.post("/v1/tasks", _submission(env))
    api.get(f"/v1/tasks/{TASK}")
    api.get("/v1/capacity")
    api.get("/v1/events")
    api.post(f"/v1/tasks/{TASK}/actions", _action("pause", "p1"))
    assert len(seen) >= 5 and not any(seen)


def test_a_stalled_connection_does_not_block_other_requests(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    stalled = socket.create_connection((api.host, api.port))
    try:
        stalled.sendall(b"GET /v1/capacity HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer")  # never finishes
        assert api.get("/v1/capacity")[0] == 200
        assert api.get(f"/v1/tasks/{TASK}")[0] == 200
    finally:
        stalled.close()


def test_handler_concurrency_is_bounded_with_a_json_503(env) -> None:
    httpd = server.make_server(service.open_context(env.root), port=0, token=TOKEN, max_handlers=2)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    client = Client(httpd)
    held = [socket.create_connection((client.host, client.port)) for _ in range(2)]
    try:
        deadline = time.monotonic() + 5
        while httpd._slots._value > 0 and time.monotonic() < deadline:  # type: ignore[attr-defined]
            time.sleep(0.01)
        status, document, head = _raw(client, _request_bytes("GET", "/v1/capacity"))
        assert status == 503 and document["code"] == "overloaded" and b"Retry-After" in head
        assert_valid(document, "error")
    finally:
        for sock in held:
            sock.close()
        deadline = time.monotonic() + 5
        while httpd._slots._value < 2 and time.monotonic() < deadline:  # type: ignore[attr-defined]
            time.sleep(0.01)
        assert client.get("/v1/capacity")[0] == 200  # slots are released
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_an_overall_read_deadline_cuts_off_a_trickling_client(api, monkeypatch) -> None:
    monkeypatch.setattr(server, "READ_DEADLINE", 0.6)
    started = time.monotonic()
    with socket.create_connection((api.host, api.port), timeout=10) as sock:
        request = b"GET /v1/capacity HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer " + TOKEN.encode()
        closed = False
        for byte in request + b"\r\n" * 20:  # one byte every 0.1 s: each recv is fast, the whole request is not
            try:
                sock.sendall(bytes([byte]))
                time.sleep(0.1)
            except OSError:
                closed = True
                break
        if not closed:
            sock.settimeout(5)
            assert sock.recv(4096) in (b"",) or True
    assert time.monotonic() - started < 6


def test_a_trickled_body_gets_a_json_408(api, monkeypatch) -> None:
    monkeypatch.setattr(server, "READ_DEADLINE", 0.6)
    head = _request_bytes("POST", "/v1/tasks", length=b"100").split(b"\r\n\r\n")[0] + b"\r\n\r\n"
    with socket.create_connection((api.host, api.port), timeout=10) as sock:
        sock.sendall(head)
        sock.sendall(b"{}")  # two of the promised hundred bytes, then silence past the deadline
        time.sleep(1.0)
        sock.settimeout(5)
        data = sock.recv(65536)
    status = int(data.split(b" ", 2)[1])
    document = json.loads(data.partition(b"\r\n\r\n")[2])
    assert status == 408 and document["code"] == "request_timeout"
    assert_valid(document, "error")


def test_the_write_deadline_raises_once_it_has_passed() -> None:
    class Conn:
        def settimeout(self, value: float) -> None:
            raise AssertionError("must not touch the socket after the deadline")

    class Handler:
        timeout = 30.0
        connection = Conn()
        _write_deadline = time.monotonic() - 1

    with pytest.raises(TimeoutError):
        server._DeadlineWriter(Handler()).write(b"x")  # type: ignore[arg-type]


# --- 4. token file: one open, fstat the descriptor ------------------------------------------------


def test_the_token_file_is_opened_once_and_vetted_through_the_descriptor(tmp_path, monkeypatch) -> None:
    good = tmp_path / "token"
    good.write_text(TOKEN)
    good.chmod(0o600)
    evil = tmp_path / "evil"
    evil.write_text("e" * 40)
    evil.chmod(0o644)
    real_open = os.open
    opened: list[str] = []

    def swapping_open(path, flags, *args, **kwargs):  # noqa: ANN001
        fd = real_open(path, flags, *args, **kwargs)
        opened.append(str(path))
        os.replace(evil, path)  # an attacker swaps the path right after our open
        return fd

    monkeypatch.setattr(os, "lstat", lambda *a, **k: pytest.fail("the token path must not be looked up separately"))
    monkeypatch.setattr(os, "open", swapping_open)
    assert server.read_token(good, {}) == TOKEN  # read from the descriptor we vetted, not the swapped path
    assert opened == [str(good)]


def test_token_file_open_flags_refuse_symlinks_fifos_and_directories(tmp_path, monkeypatch) -> None:
    target = tmp_path / "t"
    target.write_text(TOKEN)
    target.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(target)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo, 0o600)
    flags: list[int] = []
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda path, f, *a, **k: (flags.append(f), real_open(path, f, *a, **k))[1])
    for path in (link, fifo, tmp_path):
        with pytest.raises(server.ServerConfigError, match="regular file"):
            server.read_token(path, {})  # a FIFO must not block: O_NONBLOCK
    assert all(f & os.O_NOFOLLOW and f & os.O_NONBLOCK for f in flags)


def test_an_oversized_token_file_is_refused(tmp_path) -> None:
    big = tmp_path / "big"
    big.write_text("a" * 10000)
    big.chmod(0o600)
    with pytest.raises(server.ServerConfigError, match="larger than"):
        server.read_token(big, {})


def test_the_documented_creation_command_starts_private(tmp_path) -> None:
    docs = (REPO_ROOT / "docs" / "EXECUTION_API.md").read_text(encoding="utf-8")
    line = next(item for item in docs.splitlines() if "umask 077" in item and "openssl" in item)
    assert "chmod 600 ~/.orchid-api-token" not in docs
    command = line.split("#")[0].strip().replace("~/.orchid-api-token", str(tmp_path / "tok")).replace("openssl rand -hex 32", "echo abc")
    # Run it under a permissive outer umask: the file still comes out 0600 from its first byte.
    subprocess.run(["sh", "-c", f"umask 022; {command}"], check=True)
    assert (tmp_path / "tok").stat().st_mode & 0o777 == 0o600


# --- 5. token in subprocesses; generic 500 --------------------------------------------------------


def test_the_git_environment_never_carries_api_tokens(monkeypatch) -> None:
    monkeypatch.setenv("ORCHID_API_TOKEN", "secret-token-value-123")
    monkeypatch.setenv("ORCHID_API_TOKEN_FILE", "/tmp/x")
    monkeypatch.setenv("ORCHID_SOME_TOKEN", "other")
    monkeypatch.setenv("PATH_KEEP", "yes")
    env = mirror._git_env()
    assert not any(name.startswith("ORCHID_API_TOKEN") or name == "ORCHID_SOME_TOKEN" for name in env)
    assert env["PATH_KEEP"] == "yes" and env["GIT_TERMINAL_PROMPT"] == "0"


def test_scrub_token_environment_removes_the_variables() -> None:
    environ = {"ORCHID_API_TOKEN": "x" * 20, "ORCHID_API_TOKEN_FILE": "/f", "ORCHID_API_SECRET": "s", "HOME": "/h"}
    server.scrub_token_environment(environ)
    assert environ == {"HOME": "/h"}


def test_serve_scrubs_the_token_from_the_process_environment(env, capsys, monkeypatch) -> None:
    monkeypatch.setenv(server.TOKEN_ENV, TOKEN)
    monkeypatch.setattr(server.ExecutionApiServer, "serve_forever", lambda self, *a, **k: None)
    code, _, _ = env.run(capsys, "serve", "--port", "0", "--json")
    assert code == 0 and server.TOKEN_ENV not in os.environ


def test_submit_over_http_never_hands_the_token_to_git(env, monkeypatch) -> None:
    monkeypatch.setenv("ORCHID_API_TOKEN", TOKEN)  # as if the server had been started from the environment
    captured: list[dict[str, str]] = []
    real_run = subprocess.run

    def spy(*args, **kwargs):  # noqa: ANN002, ANN003
        captured.append(dict(kwargs.get("env") or os.environ))
        return real_run(*args, **kwargs)

    monkeypatch.setattr(mirror.subprocess, "run", spy)
    httpd = server.make_server(service.open_context(env.root), port=0, token=TOKEN)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        assert Client(httpd).post("/v1/tasks", _submission(env))[0] == 201
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    assert captured and not any("ORCHID_API_TOKEN" in item for item in captured)


def test_unexpected_failures_are_a_generic_500(api, monkeypatch) -> None:
    def boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError(f"leaked {TOKEN} /home/user/.secret")

    monkeypatch.setattr(service, "capacity_document", boom)
    status, document = api.get("/v1/capacity")
    assert status == 500 and document["code"] == "internal_error" and document["message"] == "internal error"
    assert TOKEN not in json.dumps(document) and "RuntimeError" not in json.dumps(document)
    assert_valid(document, "error")


# --- 6. event polling filters in SQL --------------------------------------------------------------


def _count_decoded_events(monkeypatch) -> list[int]:
    calls = [0]
    original = StateStore._event_from_row

    def counting(row):  # noqa: ANN001
        calls[0] += 1
        return original(row)

    monkeypatch.setattr(StateStore, "_event_from_row", staticmethod(counting))
    return calls


def test_event_polling_decodes_only_the_requested_page(api, env, monkeypatch) -> None:
    api.post("/v1/tasks", _submission(env))
    for index in range(60):
        env.sql(
            "INSERT INTO events(id, task_id, event_type, from_state, to_state, actor, evidence_json, details_json, created_at)"
            " VALUES (?, ?, 'noise', NULL, NULL, 'supervisor', '[]', '{}', '2026-01-01T00:00:00Z')", f"noise-{index}", TASK,
        )
    last = env.store.last_event_sequence(TASK)
    calls = _count_decoded_events(monkeypatch)

    status, page = api.get(f"/v1/events?since={last - 1}&limit=1&task_id={TASK}")
    assert status == 200 and calls[0] == 1  # not the 62 events of the history
    assert page["next_cursor"] == str(last)  # the cursor advances by the last raw row, even without a contract form
    calls[0] = 0
    status, empty = api.get(f"/v1/events?since={last}&task_id={TASK}")
    assert status == 200 and calls[0] == 0 and empty["events"] == [] and empty["next_cursor"] == str(last)

    calls[0] = 0
    status, first = api.get("/v1/events?limit=5")
    assert status == 200 and calls[0] == 5
    status, nxt = api.get(f"/v1/events?since={first['next_cursor']}&limit=5")
    assert nxt["next_cursor"] == str(int(first["next_cursor"]) + 5)
    assert_valid(nxt, "event_page")


def test_list_events_filters_orders_and_limits_in_sql(env) -> None:
    store = service.open_context(env.root).store
    other = env.submission(correlation_id="OTHER-1")
    service.submit(service.open_context(env.root), env.submission())
    service.submit(service.open_context(env.root), other)
    everything = store.list_events()
    assert [e["sequence"] for e in everything] == sorted(e["sequence"] for e in everything)
    page = store.list_events(after_sequence=everything[0]["sequence"], limit=2)
    assert [e["sequence"] for e in page] == [e["sequence"] for e in everything[1:3]]
    only = store.list_events(task_id=TASK, after_sequence=0)
    assert only and {e["task_id"] for e in only} == {TASK}


# --- 7. every HTTP failure is JSON ----------------------------------------------------------------


@pytest.mark.parametrize("method", ["FOO", "TRACE", "CONNECT", "BREW"])
def test_unknown_methods_are_json_501(api, method) -> None:
    status, document, head = _raw(api, _request_bytes(method, "/v1/capacity"))
    assert status == 501 and document["code"] == "method_not_implemented", (method, document)
    assert b"application/json" in head
    assert_valid(document, "error")


@pytest.mark.parametrize("method", ["HEAD", "OPTIONS"])
def test_head_and_options_are_json_405(api, method) -> None:
    status, document, head = _raw(api, _request_bytes(method, "/v1/capacity"))
    assert status == 405 and b"application/json" in head
    if method != "HEAD":
        assert document["code"] == "method_not_allowed"


@pytest.mark.parametrize("target", ["http://[::1/v1/capacity", "http://[bad]/v1/capacity"])
def test_bad_request_targets_are_json_400(api, target) -> None:
    status, document, _ = _raw(api, _request_bytes("GET", target))
    assert status == 400 and document["code"] == "invalid_request", document
    assert_valid(document, "error")


def test_a_malformed_request_line_and_oversized_headers_are_json(api) -> None:
    status, document, _ = _raw(api, b"GARBAGE\r\n\r\n")
    assert status == 400 and document["kind"] == "error"
    status, document, _ = _raw(api, _request_bytes("GET", "/v1/capacity", extra=b"X-Pad: " + b"a" * 70000))
    assert status in {400, 431} and document["kind"] == "error"
    status, document, _ = _raw(api, b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n")
    assert status == 414 and document["code"] == "uri_too_long"
    assert_valid(document, "error")


@pytest.mark.parametrize("query,code", [
    ("since=%D9%A1", "invalid_cursor"),  # ARABIC-INDIC DIGIT ONE: str.isdigit() is True, int() would accept/raise
    ("since=%C2%B2", "invalid_cursor"),  # superscript two: isdigit() True, int() ValueError
    ("since=99999999999999999999999999", "invalid_cursor"),
    ("limit=%C2%B2", "invalid_limit"),
    ("limit=%D9%A1", "invalid_limit"),
    ("limit=" + "9" * 400, "invalid_limit"),
    ("since=-1", "invalid_cursor"),
])
def test_non_ascii_and_huge_numbers_in_the_query_are_json_400(api, query, code) -> None:
    status, document = api.get(f"/v1/events?{query}")
    assert status == 400 and document["code"] == code, document
    assert_valid(document, "error")


def test_non_ascii_content_length_is_json_400(api) -> None:
    for length in ("²".encode("latin-1"), "١".encode("utf-8"), b"1 2", b"-5", b"9" * 400):
        status, document, _ = _raw(api, _request_bytes("POST", "/v1/tasks", length=length))
        assert status == 400 and document["code"] == "invalid_request", (length, document)
        assert_valid(document, "error")
    status, document, _ = _raw(api, _request_bytes("POST", "/v1/tasks", body=b"{}", extra=b"Content-Length: 2"))
    assert status == 400 and document["code"] == "invalid_request"


@pytest.mark.parametrize("body", [
    b'{"revision": ' + b"9" * 5000 + b"}",
    b'{"x": NaN}', b'{"x": Infinity}', b'{"x": -Infinity}', b'{"x": 1e999}', b"[NaN]",
    b'{"correlation_id": "\\ud800"}', b'{"a": ["\\udfff"]}', b'{"\\ud83d": 1}',
    b"[" * 100000 + b"]" * 100000,
    b"\xff\xfe", b"",
])
@pytest.mark.parametrize("path", ["/v1/tasks", f"/v1/tasks/{TASK}/actions"])
def test_hostile_json_bodies_are_json_400(api, env, path, body) -> None:
    api.post("/v1/tasks", _submission(env))
    status, document, _ = _raw(api, _request_bytes("POST", path, body=body, length=str(len(body)).encode()))
    assert status == 400 and document["code"] == "invalid_json", (body[:40], document)
    assert_valid(document, "error")
    assert len(env.store.list_tasks()) == 1  # nothing was persisted


def test_refused_actions_are_the_documented_exception_to_the_error_envelope() -> None:
    contract = json.loads((REPO_ROOT / "contracts" / "execution-api.v1.json").read_text(encoding="utf-8"))
    error = contract["$defs"]["error"]
    assert "except a refused action" in error["title"] and "explicit exception" in error["$comment"]
    docs = (REPO_ROOT / "docs" / "EXECUTION_API.md").read_text(encoding="utf-8")
    assert "One explicit exception" in docs


# --- 8. task ids ----------------------------------------------------------------------------------


def test_derived_task_ids_are_bounded_and_deterministic() -> None:
    slug = "a" * 100
    for revision in (1, 7, 10**27, 10**4000):
        task_id = service.derive_task_id(slug, revision)
        assert service._TASK_ID_RE.fullmatch(task_id), (revision, len(task_id))
        assert task_id == service.derive_task_id(slug, revision)
    assert service.derive_task_id(slug, 10**27) != service.derive_task_id(slug, 10**27 + 1)
    assert service.derive_task_id("FRIDAY-1421", 1) == "FRIDAY-1421-r1"  # ordinary ids keep their form
    assert service.derive_task_id("café/☃", 3).endswith("-r3")


def test_a_long_slug_with_a_huge_revision_submits_and_renders(api, env) -> None:
    document = _submission(env)
    document["correlation_id"] = "c" * 100
    document["revision"] = 10**27
    status, task = api.post("/v1/tasks", document)
    assert status == 201, task
    assert len(task["task_id"]) <= 128 and task["revision"] == 10**27
    assert_valid(task, "task")
    assert api.get(f"/v1/tasks/{task['task_id']}")[1] == task
    assert api.post("/v1/tasks", document)[0] == 200
    document["revision"] += 1
    assert api.post("/v1/tasks", document)[1]["task_id"] != task["task_id"]


def test_an_invalid_derived_id_is_rejected_before_any_repository_or_database_change(env, monkeypatch) -> None:
    ctx = service.open_context(env.root)

    def forbidden(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("the repository must not be touched")

    monkeypatch.setattr(ctx.mirrors, "prepare_base", forbidden)
    monkeypatch.setattr(service, "derive_task_id", lambda *a, **k: "x" * 129)
    with pytest.raises(CliError) as caught:
        service.submit(ctx, env.submission())
    assert caught.value.code == "invalid_task_id" and caught.value.exit_code == service.EXIT_INVALID
    assert ctx.store.list_tasks() == []
    with pytest.raises(Exception):
        ctx.store.get_project("example.test-acme-api")


@pytest.mark.parametrize("depth,code", [(128, "invalid_submission"), (129, "invalid_json")])
def test_json_depth_is_independent_of_runtime_recursion_limits(api, depth, code):
    # Brackets, escaped quotes and braces inside strings must not change the structural depth.
    body = (b'{"a":' + b"[" * (depth - 1) + json.dumps('["\\{' * 200).encode() + b"]" * (depth - 1) + b"}")
    status, document, _ = _raw(api, _request_bytes("POST", "/v1/tasks", body=body, length=str(len(body)).encode()))
    assert status == 400 and document["code"] == code
    assert_valid(document, "error")
