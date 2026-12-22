"""The loopback HTTP transport: auth, loopback-only binding, idempotent submit, malformed bodies,
and parity with what ``orchidctl --json`` prints (both validated against the contract schema)."""

from __future__ import annotations

import hmac
import http.client
import json
import os
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from orchidctl import cli, server, service
from tests.orchidctl.conftest import assert_valid

TOKEN = "t" * 40
TASK = "FRIDAY-1421-r1"


class Client:
    def __init__(self, httpd: server.ExecutionApiServer) -> None:
        self.host, self.port = httpd.server_address[:2]

    def request(self, method: str, path: str, body: object = None, *, token: str | None = TOKEN,
                raw: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict, dict]:
        connection = http.client.HTTPConnection(self.host, self.port, timeout=10)
        sent = dict(headers or {})
        if token is not None:
            sent.setdefault("Authorization", f"Bearer {token}")
        payload = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if payload is not None:
            sent.setdefault("Content-Type", "application/json")
        try:
            connection.request(method, path, body=payload, headers=sent)
            response = connection.getresponse()
            data = response.read()
            return response.status, (json.loads(data) if data else {}), dict(response.getheaders())
        finally:
            connection.close()

    def get(self, path: str, **kw: object) -> tuple[int, dict]:
        status, document, _ = self.request("GET", path, **kw)  # type: ignore[arg-type]
        return status, document

    def post(self, path: str, body: object = None, **kw: object) -> tuple[int, dict]:
        status, document, _ = self.request("POST", path, body, **kw)  # type: ignore[arg-type]
        return status, document


@pytest.fixture()
def api(env) -> Iterator[Client]:
    httpd = server.make_server(service.open_context(env.root), port=0, token=TOKEN, slots_total=2)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(httpd)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _submission(env) -> dict:
    return env.submission()


# --- auth -----------------------------------------------------------------------------------


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer wrong-token-wrong-token-wrong"},
    {"Authorization": "Bearer "},
    {"Authorization": f"Basic {TOKEN}"},
    {"Authorization": TOKEN},
])
def test_every_endpoint_requires_the_bearer_token(api, headers) -> None:
    for method, path in [("GET", "/v1/capacity"), ("GET", "/v1/events"), ("GET", f"/v1/tasks/{TASK}"),
                         ("POST", "/v1/tasks"), ("POST", f"/v1/tasks/{TASK}/actions"), ("GET", "/nope")]:
        status, document, response = api.request(method, path, {} if method == "POST" else None, token=None, headers=headers)
        assert status == 401, (method, path)
        assert document["code"] == "unauthorized" and document["status"] == 401
        assert response["WWW-Authenticate"].startswith("Bearer")
        assert_valid(document, "error")


def test_the_right_token_is_accepted_and_responses_validate(api) -> None:
    status, document = api.get("/v1/capacity")
    assert status == 200
    assert_valid(document, "capacity")
    assert document["workers"] == {"slots_total": 2, "slots_free": 0, "running": 0}
    assert document["dispatch"]["status"] == "offline" and not document["dispatch"]["can_start"]


def test_token_is_compared_in_constant_time(api, monkeypatch) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(server.hmac, "compare_digest", spy)
    api.get("/v1/capacity", token="nope-nope-nope-nope-nope")
    api.get("/v1/capacity", token=None)
    api.get("/v1/capacity")
    assert len(calls) == 3  # wrong, missing and right all take the same comparison
    assert all(len(a) == len(b) == 32 for a, b in calls)  # fixed-length digests, never the raw token


def test_a_non_loopback_host_header_is_refused(api) -> None:
    status, document = api.get("/v1/capacity", headers={"Host": "evil.example.com"})
    assert status == 403 and document["code"] == "forbidden_host"
    assert api.get("/v1/capacity", headers={"Host": "localhost:1234"})[0] == 200


def test_token_sources(tmp_path, monkeypatch) -> None:
    good = tmp_path / "token"
    good.write_text(TOKEN + "\n")
    good.chmod(0o600)
    assert server.read_token(good, {}) == TOKEN
    assert server.read_token(None, {server.TOKEN_ENV: TOKEN}) == TOKEN
    assert server.read_token(None, {server.TOKEN_FILE_ENV: str(good)}) == TOKEN
    for mode in (0o644, 0o640, 0o604, 0o660):
        good.chmod(mode)
        with pytest.raises(server.ServerConfigError, match="0600"):
            server.read_token(good, {})
    good.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(good)
    with pytest.raises(server.ServerConfigError, match="regular file"):
        server.read_token(link, {})
    with pytest.raises(server.ServerConfigError, match="cannot read"):
        server.read_token(tmp_path / "missing", {})
    with pytest.raises(server.ServerConfigError, match="no API token"):
        server.read_token(None, {})
    with pytest.raises(server.ServerConfigError, match="at least"):
        server.read_token(None, {server.TOKEN_ENV: "short"})
    with pytest.raises(server.ServerConfigError, match="whitespace"):
        server.read_token(None, {server.TOKEN_ENV: "a" * 10 + " " + "b" * 10})
    assert os.getuid() == good.stat().st_uid


# --- loopback-only binding ------------------------------------------------------------------


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.10", "10.0.0.1", "8.8.8.8", "example.com", "", "::ffff:8.8.8.8"])
def test_non_loopback_binds_are_refused_before_a_socket_opens(env, host) -> None:
    with pytest.raises(server.ServerConfigError, match="only loopback"):
        server.make_server(service.open_context(env.root), host=host, port=0, token=TOKEN)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "127.0.0.5", "::1"])
def test_loopback_binds_are_accepted(env, host) -> None:
    try:
        httpd = server.make_server(service.open_context(env.root), host=host, port=0, token=TOKEN)
    except OSError:
        pytest.skip(f"{host} is not available on this host")
    try:
        assert httpd.server_address[0] in {"127.0.0.1", "127.0.0.5", "::1"}
    finally:
        httpd.server_close()


def test_cli_serve_refuses_a_public_bind_and_a_missing_token(env, capsys, tmp_path) -> None:
    token = tmp_path / "tok"
    token.write_text(TOKEN)
    token.chmod(0o600)
    code, out, _ = env.run(capsys, "serve", "--host", "0.0.0.0", "--port", "0", "--token-file", str(token), "--json")
    error = json.loads(out)
    assert code == 2 and error["code"] == "invalid_server_config" and "loopback" in error["message"]
    os.environ.pop(server.TOKEN_ENV, None)
    os.environ.pop(server.TOKEN_FILE_ENV, None)
    code, out, _ = env.run(capsys, "serve", "--port", "0", "--json")
    assert code == 2 and "no API token" in json.loads(out)["message"]


# --- idempotent submit ----------------------------------------------------------------------


def test_submit_is_idempotent_on_correlation_id_and_revision(api, env) -> None:
    document = _submission(env)
    status, created, headers = api.request("POST", "/v1/tasks", document)
    assert status == 201 and headers["Location"] == f"/v1/tasks/{TASK}"
    assert_valid(created, "task")
    assert created["state"] == "DRAFT"  # written to intake; the supervisor's accept step takes it from here

    status, replay = api.post("/v1/tasks", document)
    assert status == 200 and replay == created
    assert len(env.store.list_tasks()) == 1
    assert len(env.store.list_events(task_id=TASK)) == 1  # one accepted: nothing appended by the replay

    changed = json.loads(json.dumps(document))
    changed["task"]["objective"] += " (different)"
    status, conflict = api.post("/v1/tasks", changed)
    assert status == 409 and conflict["code"] == "idempotency_conflict"
    assert_valid(conflict, "error")

    changed["revision"] = 2
    status, second = api.post("/v1/tasks", changed)
    assert status == 201 and second["task_id"] == "FRIDAY-1421-r2" and second["revision"] == 2
    assert len(env.store.list_tasks()) == 2


def test_concurrent_identical_submits_create_one_task(api, env) -> None:
    document = _submission(env)
    results: list[int] = []

    def go() -> None:
        results.append(api.post("/v1/tasks", document)[0])

    threads = [threading.Thread(target=go) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [200] * 5 + [201]
    assert len(env.store.list_tasks()) == 1


def test_submit_does_not_drive_state(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    task = env.store.get_task(TASK)
    assert task["state"] == "DRAFT" and task["attempts"] == []  # no accept, no claim, no worker: intake only


def test_submit_repository_failures_leave_nothing_behind(api, env) -> None:
    document = _submission(env)
    document["repo"].update(base_ref="no-such-branch", default_branch="no-such-branch")
    document["repo"].pop("base_sha", None)
    status, error = api.post("/v1/tasks", document)
    assert status == 422 and error["code"] == "base_ref_missing"
    assert env.store.list_tasks() == []


# --- malformed bodies -----------------------------------------------------------------------


def test_malformed_json_is_a_400(api) -> None:
    for raw in (b"{not json", b"", b"\xff\xfe", b'{"a": '):
        status, document, _ = api.request("POST", "/v1/tasks", raw=raw)
        assert status == 400 and document["code"] == "invalid_json", raw
        assert_valid(document, "error")


@pytest.mark.parametrize("body", [[], "text", 7, None, {}])
def test_non_objects_and_empty_objects_fail_the_schema(api, body) -> None:
    status, document, _ = api.request("POST", "/v1/tasks", raw=json.dumps(body).encode())
    assert status == 400 and document["code"] == "invalid_submission" and document["details"]
    assert_valid(document, "error")


def test_schema_violations_are_listed_in_details(api, env) -> None:
    document = _submission(env)
    del document["task"]["objective"]
    document["revision"] = 0
    document["surprise"] = True
    status, error = api.post("/v1/tasks", document)
    assert status == 400
    assert any("objective" in item for item in error["details"])
    assert any("revision" in item for item in error["details"])
    assert any("surprise" in item for item in error["details"])


def test_body_size_and_framing_limits(api) -> None:
    status, document, _ = api.request("POST", "/v1/tasks", raw=b"{}", headers={"Content-Length": str(server.MAX_BODY_BYTES + 1)})
    assert status == 413 and document["code"] == "payload_too_large"
    status, document, _ = api.request("POST", "/v1/tasks", raw=b"{}", headers={"Content-Length": "abc"})
    assert status == 400


def test_missing_content_length_is_411(api) -> None:
    connection = http.client.HTTPConnection(api.host, api.port, timeout=10)
    connection.putrequest("POST", "/v1/tasks")
    connection.putheader("Authorization", f"Bearer {TOKEN}")
    connection.endheaders()
    response = connection.getresponse()
    assert response.status == 411 and json.loads(response.read())["code"] == "length_required"
    connection.close()


def test_unknown_paths_and_methods(api) -> None:
    assert api.get("/v1/nope")[0] == 404
    assert api.get("/v1/tasks")[0] == 405
    assert api.post("/v1/capacity", {})[0] == 405
    assert api.request("DELETE", f"/v1/tasks/{TASK}")[0] == 405
    assert api.request("PUT", "/v1/tasks", {})[0] == 405
    status, document = api.get("/v1/tasks/has%20space")
    assert status == 400 and document["code"] == "invalid_task_id"


# --- task, actions, events, capacity --------------------------------------------------------


def test_get_task_validates_and_unknown_is_404(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    status, task = api.get(f"/v1/tasks/{TASK}")
    assert status == 200
    assert_valid(task, "task")
    status, error = api.get("/v1/tasks/NOPE-r1")
    assert status == 404 and error["code"] == "not_found"
    assert_valid(error, "error")


def test_cancel_action_and_its_refusal(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    request = {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "k1",
               "action": "cancel", "reason": "no longer needed"}
    status, result = api.post(f"/v1/tasks/{TASK}/actions", request)
    assert status == 200 and result["accepted"] is True and result["status"] == "pending"
    assert result["state"] == "DRAFT"  # intake only: the supervisor applies the cancellation
    assert_valid(result, "action_result")
    status, again = api.post(f"/v1/tasks/{TASK}/actions", request)  # a retried POST records once
    assert status == 200 and again == result
    assert len(env.store.list_events(task_id=TASK)) == 2

    env.sql("UPDATE tasks SET state = 'DONE' WHERE id = ?", TASK)
    status, refused = api.post(f"/v1/tasks/{TASK}/actions", {**request, "idempotency_key": "k2"})
    assert status == 409 and refused["accepted"] is False and refused["state"] == "DONE"
    assert_valid(refused, "action_result")


@pytest.mark.parametrize("extra", [
    {"action": "approve", "gate": "merge", "decision": "approve"},
    {"action": "continue_review"},
])
def test_actions_the_engine_cannot_do_are_501_not_implemented(api, env, extra) -> None:
    api.post("/v1/tasks", _submission(env))
    request = {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "k", **extra}
    status, error = api.post(f"/v1/tasks/{TASK}/actions", request)
    assert status == 501 and error["code"] == "not_implemented" and extra["action"] in error["message"]
    assert_valid(error, "error")
    assert env.store.get_task(TASK)["state"] == "DRAFT"  # nothing changed


def test_revise_pause_resume_over_http(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    base = {"schema_version": "orchid.execution-api/v1", "kind": "action_request"}
    status, paused = api.post(f"/v1/tasks/{TASK}/actions", {**base, "idempotency_key": "p", "action": "pause", "reason": "hold"})
    assert status == 200 and paused["accepted"] is True and paused["state"] == "DRAFT"
    assert_valid(paused, "action_result")
    assert env.store.is_task_paused(TASK)
    status, resumed = api.post(f"/v1/tasks/{TASK}/actions", {**base, "idempotency_key": "r", "action": "resume"})
    assert status == 200 and resumed["accepted"] is True and not env.store.is_task_paused(TASK)
    # revise on a DRAFT task: refused with 409 and an action_result that names the allowed states
    revise = {**base, "idempotency_key": "v", "action": "revise", "feedback": "tighten the tests"}
    status, refused = api.post(f"/v1/tasks/{TASK}/actions", revise)
    assert status == 409 and refused["accepted"] is False and "DRAFT" in refused["reason"] and "DONE" in refused["reason"]
    assert_valid(refused, "action_result")
    env.sql("UPDATE tasks SET state = 'DONE' WHERE id = ?", TASK)
    status, queued = api.post(f"/v1/tasks/{TASK}/actions", revise)
    assert status == 200 and queued["accepted"] is True and queued["state"] == "DONE"
    assert api.post(f"/v1/tasks/{TASK}/actions", revise) == (200, queued)  # a replay returns the stored result
    status, conflict = api.post(f"/v1/tasks/{TASK}/actions", {**revise, "feedback": "other"})
    assert status == 409 and conflict["code"] == "idempotency_conflict"
    assert_valid(conflict, "error")
    assert env.store.get_task(TASK)["state"] == "DONE"  # intake only; no supervisor ran
    assert queued["status"] == "pending"
    assert env.store.begin_revision(TASK)["status"] == "applied"
    status, applied = api.post(f"/v1/tasks/{TASK}/actions", revise)
    assert status == 200 and applied["status"] == "applied" and applied["state"] == "READY"
    assert applied["event_sequence"] == queued["event_sequence"]
    assert len(env.store.list_revisions(TASK)) == 1
    assert_valid(applied, "action_result")


@pytest.mark.parametrize("request_body", [
    {"action": "approve"},  # gate and decision required
    {"action": "revise"},  # feedback required
    {"action": "cancel", "feedback": "x"},  # extra field for the action
    {"action": "explode"},
    {},
])
def test_invalid_action_requests_are_400_before_501(api, env, request_body) -> None:
    api.post("/v1/tasks", _submission(env))
    body = {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "k", **request_body}
    status, error = api.post(f"/v1/tasks/{TASK}/actions", body)
    assert status == 400 and error["code"] == "invalid_action"


def test_action_on_unknown_task_is_404(api) -> None:
    body = {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "k", "action": "cancel"}
    assert api.post("/v1/tasks/NOPE-r1/actions", body)[0] == 404


def test_events_since_cursor_from_the_global_log(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    second = _submission(env)
    second["correlation_id"] = "FRIDAY-1422"
    api.post("/v1/tasks", second)
    env.accept(TASK)
    env.accept("FRIDAY-1422-r1")

    status, page = api.get("/v1/events")
    assert status == 200
    assert_valid(page, "event_page")
    assert sorted({e["task_id"] for e in page["events"]}) == [TASK, "FRIDAY-1422-r1"]
    sequences = [e["sequence"] for e in page["events"]]
    assert sequences == sorted(sequences) and len(set(sequences)) == len(sequences)
    assert {e["type"] for e in page["events"]} == {"accepted", "state_changed"}

    status, tail = api.get(f"/v1/events?since={sequences[1]}")
    assert [e["sequence"] for e in tail["events"]] == sequences[2:]
    status, caught_up = api.get(f"/v1/events?since={page['next_cursor']}")
    assert caught_up["events"] == [] and caught_up["next_cursor"] == page["next_cursor"]
    assert_valid(caught_up, "event_page")

    status, only = api.get(f"/v1/events?task_id={TASK}")
    assert {e["task_id"] for e in only["events"]} == {TASK}
    status, limited = api.get("/v1/events?limit=1")
    assert len(limited["events"]) == 1
    status, rest = api.get(f"/v1/events?since={limited['next_cursor']}&limit=1000")
    assert [e["sequence"] for e in limited["events"] + rest["events"]] == sequences


@pytest.mark.parametrize("query", ["since=abc", "since=-1", "limit=0", "limit=x", "limit=100000", "bogus=1", "since=1&since=2"])
def test_events_rejects_bad_queries(api, query) -> None:
    status, error = api.get(f"/v1/events?{query}")
    assert status == 400, query
    assert_valid(error, "error")


def test_events_unknown_task_filter_is_404(api) -> None:
    assert api.get("/v1/events?task_id=NOPE-r1")[0] == 404


def test_capacity_reflects_running_tasks_and_the_availability_tracker(api, env) -> None:
    api.post("/v1/tasks", _submission(env))
    env.accept(TASK)
    env.store.claim_task(TASK, "w1")
    from contracts.limits import LimitKind, LimitSignal
    from datetime import UTC, datetime, timedelta
    from state.availability import AvailabilityStore

    tracker = AvailabilityStore(env.store)
    tracker.observe_limit("openai", LimitSignal(LimitKind.USAGE_WINDOW, datetime.now(UTC) + timedelta(hours=2), "message"))
    status, capacity = api.get("/v1/capacity")
    assert status == 200
    assert_valid(capacity, "capacity")
    assert capacity["workers"] == {"slots_total": 2, "slots_free": 0, "running": 1}
    assert [p["status"] for p in capacity["providers"]] == ["COOLDOWN"]
    assert capacity["providers"][0]["key"]["provider"] == "openai"


# --- parity with orchidctl --json -----------------------------------------------------------


def test_http_documents_equal_orchidctl_documents(api, env, capsys) -> None:
    submit = api.post("/v1/tasks", _submission(env))[1]
    _, cli_status = env.json(capsys, "status", TASK)
    assert api.get(f"/v1/tasks/{TASK}")[1] == cli_status == submit

    _, cli_events = env.json(capsys, "events", TASK)
    assert api.get(f"/v1/events?task_id={TASK}")[1] == cli_events

    request = {"schema_version": "orchid.execution-api/v1", "kind": "action_request", "idempotency_key": "k", "action": "cancel"}
    http_result = api.post(f"/v1/tasks/{TASK}/actions", request)[1]
    _, cli_result = env.json(capsys, "cancel", TASK)
    assert http_result["accepted"] and cli_result["accepted"]
    assert http_result["state"] == cli_result["state"] == "DRAFT"
    assert http_result["status"] == cli_result["status"] == "pending"
    assert http_result["action"] == cli_result["action"] == "cancel"

    _, cli_capacity = env.json(capsys, "capacity")
    http_capacity = api.get("/v1/capacity")[1]
    for document in (cli_capacity, http_capacity):
        document.pop("observed_at")
        document["workers"].pop("slots_total"), document["workers"].pop("slots_free")
    assert cli_capacity == http_capacity


def test_cli_documents_validate_for_every_contract_kind(env, capsys) -> None:
    env.submit(capsys)
    for argv, definition in [(("status", TASK), "task"), (("events", TASK), "event_page"),
                             (("capacity",), "capacity"), (("cancel", TASK), "action_result")]:
        document = env.json(capsys, *argv)[1]
        assert_valid(document, definition)
    code, error = env.json(capsys, "status", "NOPE-r1")
    assert code == 3
    assert_valid(error, "error")


def test_serve_command_listens_and_answers(env, tmp_path) -> None:
    import subprocess
    import sys
    from contextlib import closing

    token = tmp_path / "tok"
    token.write_text(TOKEN)
    token.chmod(0o600)
    repo = Path(__file__).resolve().parents[2]
    child = subprocess.Popen(
        [sys.executable, "-m", "orchidctl", "serve", "--port", "0", "--token-file", str(token), "--json"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=repo,
        env={**os.environ, "PYTHONPATH": str(repo / "src"), service.ROOT_ENV: str(env.root)},
    )
    try:
        line = child.stdout.readline()
        url = json.loads(line)["url"]
        host, port = url.removeprefix("http://").rsplit(":", 1)
        with closing(http.client.HTTPConnection(host, int(port), timeout=10)) as connection:
            connection.request("GET", "/v1/capacity", headers={"Authorization": f"Bearer {TOKEN}"})
            with connection.getresponse() as response:
                assert response.status == 200
                assert_valid(json.loads(response.read()), "capacity")
    finally:
        child.terminate()
        child.communicate(timeout=10)


def test_worker_settings_auth_and_safe_discovery(env, monkeypatch):
    from orchidctl.worker_settings import WorkerSettings
    from orchidctl.t3_engine import T3Engine
    from providers.t3_config import parse_t3_config
    from providers.t3_client import Secret, T3Client
    from tests.orchidctl.test_t3_engine import table

    engine = T3Engine(parse_t3_config(table()), Secret(TOKEN))

    async def connect(client):
        return client

    async def close(*args):
        pass

    async def get_config(client, method, params):
        assert method == "server.getConfig"
        return {"providers": [{"instanceId": d.instance_id, "enabled": True, "status": "ready",
                                "models": [{"slug": d.models[0]}, {"slug": "unknown"}], "secret": TOKEN}
                               for d in engine.config.instances], "auth": TOKEN}

    monkeypatch.setattr(T3Client, "__aenter__", connect)
    monkeypatch.setattr(T3Client, "__aexit__", close)
    monkeypatch.setattr(T3Client, "call", get_config)
    httpd = server.make_server(service.open_context(env.root), port=0, token=TOKEN)
    httpd.worker_settings = WorkerSettings(engine, env.root)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(httpd)
        path = "/v1/worker-settings"
        assert client.get(path, token=None)[0] == 401
        assert client.post(path, {}, token=None)[0] == 401
        status, doc = client.get(path)
        assert status == 200 and doc["kind"] == "worker_settings"
        assert len(doc["choices"]) == 3 and TOKEN not in json.dumps(doc) and "unknown" not in json.dumps(doc["choices"])
        assert [item["models"] for item in doc["unavailable"]] == [["unknown"]] * 3
        previous = doc["settings"]
        change = {"previous": previous, "settings": dict(previous, settle=False)}
        assert client.post(path, change)[0] == 200
        assert client.post(path, change)[0] == 409
        assert client.get(path)[1]["settings"]["settle"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_contract_handshake_is_bound_to_the_loaded_pair_and_post(api, env) -> None:
    status, manifest = api.get("/v1/capabilities")
    assert status == 200 and not manifest["dispatch"] and not manifest["planner"]
    assert_valid(manifest, "capabilities")
    assert {"publication", "events_by_task", "scope_amendment"} <= set(manifest["features"])
    doc = _submission(env)
    status, error = api.post("/v1/tasks", doc, headers={"X-Orchid-Contracts": "wrong-pair"})
    assert status == 409 and error["code"] == "incompatible_contract"
    assert not env.store.list_tasks()
    pins = manifest["contracts"]
    header = {"X-Orchid-Contracts": pins["execution"] + "." + pins["plan"]}
    assert api.post("/v1/task-receipts", doc, headers=header)[0] == 404
    assert not env.store.list_tasks()
    status, created = api.post("/v1/tasks", doc, headers=header)
    assert status == 201
    assert api.post("/v1/tasks", doc, headers=header) == (200, created)
    assert api.post("/v1/task-receipts", doc, headers=header) == (200, created)
    doc["task"]["objective"] += " changed"
    assert api.post("/v1/task-receipts", doc, headers=header)[0] == 409


def test_preflight_never_creates_a_project_or_task(api, env):
    doc = _submission(env)
    doc["publication"] = "pull_request"
    status, info = api.post("/v1/preflight", doc)
    assert status == 200
    assert_valid(info, "preflight")
    assert info["blockers"] and info["base_ref"] == doc["repo"]["base_ref"]
    assert api.get(f"/v1/tasks/{TASK}")[0] == 404
    assert api.post("/v1/preflight", {"kind": "broken"})[0] == 400


@pytest.mark.parametrize("order", ["stop-first", "pending", "applied", "newer"])
def test_targeted_revision_withdrawal_never_cancels_another_revision(api, env, order) -> None:
    api.post("/v1/tasks", _submission(env))
    env.sql("UPDATE tasks SET state='DONE' WHERE id=?", TASK)
    path = f"/v1/tasks/{TASK}/actions"
    common = {"schema_version": "orchid.execution-api/v1", "kind": "action_request"}
    revision = {**common, "action": "revise", "idempotency_key": "v1", "feedback": "add a test"}
    stop = {**common, "action": "cancel", "idempotency_key": "stop-v1", "revision_key": "v1"}
    assert api.post(path, {**revision, "revision_key": "another"})[0] == 400
    if order != "stop-first":
        assert api.post(path, revision)[1]["status"] == "pending"
    if order in {"applied", "newer"}:
        assert env.store.begin_revision(TASK)["status"] == "applied"
    if order == "newer":
        env.sql("UPDATE tasks SET state='DONE' WHERE id=?", TASK)
        assert api.post(path, {**revision, "idempotency_key": "v2"})[0] == 200
        assert env.store.begin_revision(TASK)["status"] == "applied"

    code, result = api.post(path, stop)
    assert_valid(result, "action_result")
    assert api.post(path, stop) == (code, result)
    assert api.post(path, {**stop, "revision_key": "changed"})[0] == 409
    if order == "newer":
        assert code == 409 and result["status"] == "refused"
        assert env.store.reconcile_cancellations(TASK) == []
        assert env.store.get_task(TASK)["state"] == "READY"
    elif order == "applied":
        assert code == 200 and result["status"] == "pending"
        assert env.store.reconcile_cancellations(TASK)[0]["status"] == "applied"
        assert api.post(path, stop)[1]["state"] == "CANCELLED"
    else:
        assert code == 200 and result["status"] == "applied" and result["state"] == "DONE"
        assert api.post(path, revision)[1]["status"] == "refused"
        assert env.store.begin_revision(TASK) is None
        assert env.store.get_task(TASK)["state"] == "DONE"
        assert api.post(path, {**revision, "idempotency_key": "v2"})[0] == 200
        assert api.post(path, stop)[1]["status"] == "applied"
        assert env.store.begin_revision(TASK)["idempotency_key"] == "v2"


@pytest.mark.parametrize("path,extra,status,closed", [
    ("/v1/capacity", {}, 405, True),
    ("/v1/not-found", {}, 404, True),
    ("/v1/tasks", {"X-Orchid-Contracts": "outdated"}, 409, True),
    ("/v1/tasks", {}, 400, False),  # Body fully consumed before schema validation.
])
def test_reusing_http_client_after_rejected_request(api, path, extra, status, closed):
    headers = {"Authorization": f"Bearer {TOKEN}"}
    connection = http.client.HTTPConnection(api.host, api.port, timeout=5)
    try:
        # Prime this connection with a consumed request. The next read must
        # track the new body independently.
        connection.request("POST", "/v1/tasks", body=b"{}", headers=headers)
        first = connection.getresponse()
        assert first.status == 400 and not first.will_close
        first.read()
        connection.request("POST", path, body=b"{}", headers={**headers, **extra})
        response = connection.getresponse()
        assert response.status == status
        assert_valid(json.loads(response.read()), "error")
        connection.request("GET", "/v1/capacity", headers={**headers, "Content-Length": "0"})
        followup = connection.getresponse()
        assert followup.status == 200 and not followup.will_close
        assert_valid(json.loads(followup.read()), "capacity")
        assert response.will_close is closed
    finally:
        connection.close()
