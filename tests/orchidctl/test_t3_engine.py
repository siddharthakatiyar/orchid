"""``orchidctl serve --loop --t3-config``: selecting the T3 Code engine from configuration (docs/T3_ENGINE.md).

Everything runs against the fake T3 server in ``tests/providers/t3_fake.py``; no real T3 server is contacted."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from contracts import CancellationToken, ContractValidationError, ProviderRequest, WorkerInput
from execution.process import LocalProcessRunner
from orchidctl import cli, service
from orchidctl.t3_engine import ENGINE_ALIAS, T3Engine, T3EngineError, load_engine, provider_alias
from policy import PolicyStore
from providers import AdapterStatus, DeterministicMockProvider
from providers.t3_adapter import T3ThreadAdapter
from providers.t3_client import Secret
from providers.t3_config import parse_t3_config, read_token_file
from state import StateStore
from supervisor.demo import create_demo_fixture
from supervisor.supervisor import TruthSliceSupervisor
from tests.providers.t3_fake import TOKEN, FakeT3Server

IMPL = {"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"}
REVIEW = {"instance_id": "codex", "model": "gpt-5-codex"}


def table(url: str = "ws://127.0.0.1:3773/ws", **overrides):
    value = {
        "url": url, "project_id": "t3-proj",
        "instances": [
            {"instance_id": "claudeAgent", "provider_family": "anthropic", "models": ["claude-sonnet-5-5"]},
            {"instance_id": "codex", "provider_family": "openai", "models": ["gpt-5-codex"]},
            {"instance_id": "claude_second", "provider_family": "anthropic", "models": ["claude-haiku-5-5"]},
        ],
        "roles": {"implementation": dict(IMPL), "review": dict(REVIEW)},
    }
    value.update(overrides)
    return {"t3": value}


def write_config(tmp_path: Path, document) -> Path:
    path = tmp_path / "t3.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


# -- configuration --------------------------------------------------------------------------------


def test_roles_bind_declared_instances_and_models():
    cfg = parse_t3_config(table())
    assert cfg.role("implementation").instance_id == "claudeAgent"
    assert cfg.role("review").model == "gpt-5-codex"
    assert cfg.provider_timeout_seconds == 1800.0


@pytest.mark.parametrize(
    "roles, message",
    [
        ({"implementation": {"instance_id": "ghost", "model": "m"}}, "not declared"),
        ({"implementation": {"instance_id": "claudeAgent", "model": "gpt-5-codex"}}, "not declared"),
        ({"implementation": dict(IMPL), "review": {"instance_id": "claude_second", "model": "claude-haiku-5-5"}},
         "different provider_family"),
        ({"planner": dict(IMPL)}, "unknown t3 role"),
        ({"implementation": {**IMPL, "token": "x"}}, "instance_id, model"),
    ],
)
def test_role_bindings_are_validated(roles, message):
    with pytest.raises(ContractValidationError, match=message):
        parse_t3_config(table(roles=roles))


def test_role_on_an_instance_without_restricted_mode_or_disabled_is_refused():
    document = table()
    document["t3"]["instances"][0]["approval_support"] = ["full-access"]
    with pytest.raises(ContractValidationError, match="approval-required"):
        parse_t3_config(document)
    document = table()
    document["t3"]["instances"][1]["enabled"] = False
    with pytest.raises(ContractValidationError, match="disabled"):
        parse_t3_config(document)


def test_unknown_keys_and_inline_tokens_are_refused():
    with pytest.raises(ContractValidationError, match="unknown t3 configuration keys"):
        parse_t3_config(table(token_flie="/x"))
    with pytest.raises(ContractValidationError, match="not the config file"):
        parse_t3_config(table(token="secret-value"))


@pytest.mark.parametrize("url", ["ws://127.0.0.1:3773/ws", "ws://localhost:3773/ws", "ws://[::1]:3773/ws",
                                 "wss://t3.example.test/ws"])
def test_loopback_or_tls_urls_are_accepted(url):
    assert parse_t3_config(table(url=url)).url == url


def test_plaintext_to_a_network_host_needs_an_explicit_opt_in():
    with pytest.raises(ContractValidationError, match="allow_plaintext_network"):
        parse_t3_config(table(url="ws://host.lima.internal:3773/ws"))
    with pytest.raises(ContractValidationError, match="allow_plaintext_network"):
        parse_t3_config(table(url="ws://192.168.5.2:3773/ws"))
    cfg = parse_t3_config(table(url="ws://192.168.5.2:3773/ws", allow_plaintext_network=True))
    assert cfg.url == "ws://192.168.5.2:3773/ws"
    with pytest.raises(ContractValidationError, match="true or false"):
        parse_t3_config(table(url="ws://192.168.5.2:3773/ws", allow_plaintext_network="yes"))


def test_project_ids_map_orchid_projects_to_t3_projects():
    cfg = parse_t3_config(table(project_ids={"acme-api": "t3-acme"}))
    assert cfg.project_for("acme-api") == "t3-acme"
    assert cfg.project_for("other") == "t3-proj"


# -- token ----------------------------------------------------------------------------------------


def token_file(tmp_path: Path, mode: int = 0o600, value: str = TOKEN) -> Path:
    path = tmp_path / "t3-token"
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(mode)
    return path


def test_token_file_must_be_private_and_errors_never_show_it(tmp_path):
    good = token_file(tmp_path)
    assert read_token_file(good).reveal() == TOKEN
    good.chmod(0o644)
    with pytest.raises(ContractValidationError) as error:
        read_token_file(good)
    assert "0644" in str(error.value) and TOKEN not in str(error.value)
    good.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(good)
    with pytest.raises(ContractValidationError, match="symlink"):
        read_token_file(link)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ContractValidationError, match="empty"):
        read_token_file(token_file(empty, value=""))


def test_load_engine_reads_the_env_token_and_removes_it(tmp_path):
    env = {"ORCHID_T3_TOKEN": TOKEN, "PATH": "/bin"}
    engine = load_engine(write_config(tmp_path, table()), environ=env)
    assert "ORCHID_T3_TOKEN" not in env and env["PATH"] == "/bin"
    assert engine.implementation.instance_id == "claudeAgent" and engine.review.instance_id == "codex"
    assert TOKEN not in engine.describe() and TOKEN not in repr(engine.config)


def test_load_engine_honours_a_custom_token_env_and_a_token_file(tmp_path):
    env = {"MY_T3": TOKEN}
    load_engine(write_config(tmp_path, table(token_env="MY_T3")), environ=env)
    assert env == {}
    path = token_file(tmp_path)
    env = {}
    engine = load_engine(write_config(tmp_path, table(token_file=str(path))), environ=env)
    assert engine._token.reveal() == TOKEN


def test_load_engine_refuses_missing_token_missing_roles_and_disabled_server_checks(tmp_path):
    with pytest.raises(T3EngineError, match=r"\$ORCHID_T3_TOKEN"):
        load_engine(write_config(tmp_path, table()), environ={})
    with pytest.raises(T3EngineError, match="roles.review"):
        load_engine(write_config(tmp_path, table(roles={"implementation": dict(IMPL)})), environ={"ORCHID_T3_TOKEN": TOKEN})
    with pytest.raises(T3EngineError, match="require_server_config"):
        load_engine(write_config(tmp_path, table(require_server_config=False)), environ={"ORCHID_T3_TOKEN": TOKEN})
    path = token_file(tmp_path, mode=0o640)
    with pytest.raises(T3EngineError, match="chmod 600") as error:
        load_engine(write_config(tmp_path, table(token_file=str(path))), environ={})
    assert TOKEN not in str(error.value)


def test_options_build_one_restricted_adapter_per_role(tmp_path):
    cfg = parse_t3_config(table(project_ids={"acme": "t3-acme"}))
    engine = T3Engine(cfg, Secret(TOKEN))
    ctx = SimpleNamespace(root=tmp_path / "home", store=StateStore(tmp_path / "s.db"))
    options = engine.options_for(ctx, "acme")
    assert options["implementation_provider"] == "t3-claudeAgent" and options["review_provider"] == "t3-codex"
    assert options["provider_timeout_seconds"] == 1800.0
    gateway = options["gateway"]
    implementer = gateway._registry.get("t3-claudeAgent")
    reviewer = gateway._registry.get("t3-codex")
    assert isinstance(implementer, T3ThreadAdapter) and isinstance(reviewer, T3ThreadAdapter)
    assert implementer.model == "claude-sonnet-5-5" and reviewer.model == "gpt-5-codex"
    assert implementer.identity().provider_org == "anthropic" and reviewer.identity().provider_org == "openai"
    assert implementer.config.project_id == "t3-acme" and implementer.config.state_dir == tmp_path / "home" / "t3"
    assert implementer.config.require_server_config is True
    assert implementer.preflight().status == "ready"


def test_cli_flag_is_opt_in_and_validated(tmp_path, capsys, monkeypatch):
    api_token = tmp_path / "api-token"
    api_token.write_text("t" * 32)
    api_token.chmod(0o600)
    base = ["serve", "--root", str(tmp_path / "home"), "--token-file", str(api_token), "--port", "0", "--json"]
    assert cli.build_parser().parse_args(base).t3_config is None
    config = write_config(tmp_path, table())
    monkeypatch.setenv("ORCHID_T3_TOKEN", TOKEN)
    capsys.readouterr()
    assert cli.main([*base, "--t3-config", str(config)]) == service.EXIT_INVALID  # needs --loop
    plan = tmp_path / "plan.json"
    plan.write_text("{}")
    assert cli.main([*base, "--loop", "--loop-plan", str(plan), "--t3-config", str(config)]) == service.EXIT_INVALID
    monkeypatch.delenv("ORCHID_T3_TOKEN")
    assert cli.main([*base, "--loop", "--t3-config", str(config)]) == service.EXIT_INVALID  # no token
    out = capsys.readouterr()
    assert "ORCHID_T3_TOKEN" in out.out and TOKEN not in out.out + out.err


# -- end to end through the supervisor's gates ------------------------------------------------------


def demo_t3_worker(fixture, runner):
    """Implementer: one policy-gated command, then the demo's deterministic edit. Reviewer: the demo review."""

    async def script(thread, message):
        text = message["text"]
        authority = json.loads(text[text.index("{"): text.index("\n\nRules:")])
        role = authority["worker_role"]
        plan = fixture.review_plan if role == "review" else fixture.worker_plan
        worktree = Path(authority["worktree_path"])
        worker = WorkerInput(
            execution_id=authority["execution_id"], task=authority["immutable_ticket"], repository_path=worktree,
            worktree_path=worktree, context_packet={"mock_plan": plan}, permitted_tools=("filesystem.write",),
            timeout_seconds=60, maximum_attempts=1, role=role, input_sha=authority["input_sha"],
            candidate_sha=authority["candidate_sha"],
        )
        await thread.run_started()
        if role != "review":
            await thread.ask("req-1", "command", command=" ".join(plan["commands"][0]["command"][:3]))
            assert await thread.wait_decision("req-1") == "accept"
        outcome = await asyncio.to_thread(
            DeterministicMockProvider(plan=plan, process_runner=runner).invoke_raw,
            ProviderRequest("i", worker, "mock"), CancellationToken(),
        )
        assert outcome.adapter_status is AdapterStatus.COMPLETED
        output = worker.worktree_path / ".orchid" / "worker-output.json"
        await thread.finish(json.loads(output.read_text()))

    return script


def test_a_task_reaches_done_on_t3_threads_for_both_roles(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    test = fixture.ticket["required_tests"][0]["command"]
    PolicyStore(store).set("truth-slice-demo", {
        "allowed_engines": [ENGINE_ALIAS], "allowed_providers": [provider_alias("claudeAgent"), provider_alias("codex")],
        "test_commands": [" ".join(test[:3])], "max_runtime_seconds": 3600,
    }, actor="owner", reason="test")
    runner = LocalProcessRunner(tmp_path / "logs")
    with FakeT3Server(demo_t3_worker(fixture, runner)) as server:
        engine = T3Engine(parse_t3_config(table(url=server.url, provider_timeout_seconds=60)), Secret(TOKEN))
        ctx = SimpleNamespace(root=tmp_path / "home", store=store)
        supervisor = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo"))
        outcome = supervisor.run(fixture.ticket)
        launches = list(server.launches)
    assert outcome.state == "DONE", outcome
    assert [launch["modelSelection"]["instanceId"] for launch in launches] == ["claudeAgent", "codex"]
    assert all(launch["runtimeMode"] == "approval-required" for launch in launches)
    executions = store.list_executions(fixture.ticket["task_id"])
    assert {row["provider_org"] for row in executions} == {"anthropic", "openai"}
    assert all(TOKEN not in path.read_text(errors="ignore") for path in (tmp_path / "home" / "t3").rglob("*") if path.is_file())
    assert os.environ.get("ORCHID_T3_TOKEN") != TOKEN


def test_the_auto_resume_guard_still_refuses_through_the_served_engine(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)

    async def never(thread, message):  # pragma: no cover - the guard stops the attempt before any message
        raise AssertionError("no message may be dispatched")

    with FakeT3Server(never, server_config={"settings": {"autoResumeLimitedThreads": True}}) as server:
        engine = T3Engine(parse_t3_config(table(url=server.url, provider_timeout_seconds=30)), Secret(TOKEN))
        ctx = SimpleNamespace(root=tmp_path / "home", store=store)
        supervisor = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo"))
        outcome = supervisor.run(fixture.ticket)
        assert server.launches == []
    assert outcome.state in {"BLOCKED", "RETRYABLE", "ESCALATED"}, outcome


# -- review regressions: policy before dispatch, no retry beside a running thread, family case ----------------------


def demo_policy(fixture, **overrides):
    test = fixture.ticket["required_tests"][0]["command"]
    document = {
        "allowed_engines": [ENGINE_ALIAS], "allowed_providers": [provider_alias("claudeAgent"), provider_alias("codex")],
        "test_commands": [" ".join(test[:3])], "max_runtime_seconds": 3600,
    }
    document.update(overrides)
    return document


@pytest.mark.parametrize("overrides", [
    {"allowed_engines": ["mock_local"]},                       # engine t3 not allowed
    {"allowed_providers": [provider_alias("codex")]},          # the implementer's alias not allowed
    {"max_runtime_seconds": 60},                               # the attempt may run longer than the policy allows
    None,                                                      # no standing policy at all
])
def test_a_provider_call_outside_the_standing_policy_never_reaches_t3(tmp_path, overrides):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    if overrides is not None:
        PolicyStore(store).set("truth-slice-demo", demo_policy(fixture, **overrides), actor="owner", reason="test")
    with FakeT3Server(demo_t3_worker(fixture, LocalProcessRunner(tmp_path / "logs"))) as server:
        engine = T3Engine(parse_t3_config(table(url=server.url, provider_timeout_seconds=120)), Secret(TOKEN))
        ctx = SimpleNamespace(root=tmp_path / "home", store=store)
        supervisor = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo"))
        outcome = supervisor.run(fixture.ticket)
        assert server.calls == [] and server.launches == []  # not even a connection's first call
    assert outcome.state == "BLOCKED", outcome  # a refusal needs a human; it is not retried
    artifacts = [a for a in store.list_artifacts(fixture.ticket["task_id"]) if a["kind"] == "policy_authorization"]
    assert artifacts and artifacts[0]["payload"]["subject"]["engine"] == ENGINE_ALIAS


def test_a_thread_that_may_still_run_blocks_the_task_instead_of_starting_a_second_worker(tmp_path, monkeypatch):
    import providers.t3_adapter as t3_adapter_module

    monkeypatch.setattr(t3_adapter_module, "STOP_CONFIRM_SECONDS", 1.0)
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    PolicyStore(store).set("truth-slice-demo", demo_policy(fixture), actor="owner", reason="test")

    async def stuck(thread, _message):
        await thread.run_started()
        await asyncio.sleep(60)

    with FakeT3Server(stuck, honor_interrupts=False) as server:
        engine = T3Engine(parse_t3_config(table(url=server.url, provider_timeout_seconds=2)), Secret(TOKEN))
        ctx = SimpleNamespace(root=tmp_path / "home", store=store)
        supervisor = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo"))
        outcome = supervisor.run(fixture.ticket)
        assert len(server.launches) == 1 and server.threads["thread-1"].interrupts
    assert outcome.state == "BLOCKED", outcome
    assert store.get_task(fixture.ticket["task_id"])["retry_count"] == 0


def test_reviewer_independence_ignores_the_case_of_the_organisation(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    runner = LocalProcessRunner(tmp_path / "logs")
    from providers import ProviderGateway, ProviderRegistry

    registry = ProviderRegistry()
    registry.register("worker", DeterministicMockProvider("worker", "Acme-Org", process_runner=runner, plan=fixture.worker_plan))
    registry.register("reviewer", DeterministicMockProvider("reviewer", " acme-org", process_runner=runner, plan=fixture.review_plan))
    supervisor = TruthSliceSupervisor(
        store, fixture.repo, fixture.artifacts, implementation_plan=fixture.worker_plan, review_plan=fixture.review_plan,
        gateway=ProviderGateway(registry), implementation_provider="worker", review_provider="reviewer",
        provider_timeout_seconds=20,
    )
    outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "BLOCKED" and outcome.reason == "reviewer_not_independent", outcome


# -- an unapproved T3 version: the refusal names the code and the version it saw --------------------------------------


def test_an_unapproved_server_version_blocks_with_a_visible_reason(tmp_path):
    nightly = "0.1.15-nightly.20261205.5786"
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    PolicyStore(store).set("truth-slice-demo", demo_policy(fixture), actor="owner", reason="test")

    async def never(thread, message):  # pragma: no cover - the version check stops the attempt before any launch
        raise AssertionError("no message may be dispatched")

    served = {"settings": {"snoozeLimitedThreads": False}, "environment": {"serverVersion": nightly}}
    with FakeT3Server(never, server_config=served) as server:
        engine = T3Engine(parse_t3_config(table(url=server.url, provider_timeout_seconds=30)), Secret(TOKEN))
        ctx = SimpleNamespace(root=tmp_path / "home", store=store)
        supervisor = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo"))
        outcome = supervisor.run(fixture.ticket)
        assert server.launches == []
    task_id = fixture.ticket["task_id"]
    expected = f"provider_provider_failed:needs_human:t3_version_not_pinned server_version={nightly}"
    assert outcome.state == "BLOCKED" and outcome.reason == expected, outcome
    # execution-result.json keeps the routing class and, beside it, the adapter's code and the version it saw.
    result_artifact = next(a for a in store.list_artifacts(task_id) if a["kind"] == "execution_result")
    result_text = Path(result_artifact["path"]).read_text()
    result = json.loads(result_text)
    assert result["failure_kind"] == "provider_unavailable"
    assert result["failure_reason"] == "t3_version_not_pinned"
    assert result["failure_detail"] == {"server_version": nightly}
    assert TOKEN not in result_text
    # ``orchidctl events`` prints the BLOCKED event's reason.
    blocked = [e for e in service.event_page(SimpleNamespace(store=store), task_id)["events"] if e["type"] == "blocked"]
    assert blocked and blocked[-1]["payload"]["reason"] == expected
    assert expected in cli._event_line(blocked[-1])


def test_the_accepted_version_list_lets_a_vetted_nightly_through_the_served_engine(tmp_path):
    nightly = "0.1.15-nightly.20261205.5786"
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    PolicyStore(store).set("truth-slice-demo", demo_policy(fixture), actor="owner", reason="test")
    runner = LocalProcessRunner(tmp_path / "logs")
    served = {"settings": {"snoozeLimitedThreads": False}, "environment": {"serverVersion": nightly}}
    with FakeT3Server(demo_t3_worker(fixture, runner), server_config=served) as server:
        document = table(url=server.url, provider_timeout_seconds=60, accepted_server_versions=["0.1.13", nightly])
        engine = T3Engine(parse_t3_config(document), Secret(TOKEN))
        ctx = SimpleNamespace(root=tmp_path / "home", store=store)
        supervisor = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo"))
        outcome = supervisor.run(fixture.ticket)
    assert outcome.state == "DONE", outcome


def test_retry_exhaustion_keeps_the_t3_failure_code_in_the_blocked_reason(tmp_path):
    """Review of PR #25: with no retry left, the BLOCKED reason was ``retry_exhausted:provider_provider_failed`` although the
    execution result named ``t3_run_failed``. The opted-in code now reaches that reason too."""

    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    PolicyStore(store).set("truth-slice-demo", demo_policy(fixture), actor="owner", reason="test")

    async def failing(thread, _message):
        await thread.run_started()
        await thread.emit("run.updated", {"id": "run-1", "ordinal": 1, "status": "failed"})

    with FakeT3Server(failing) as server:
        engine = T3Engine(parse_t3_config(table(url=server.url, provider_timeout_seconds=30)), Secret(TOKEN))
        ctx = SimpleNamespace(root=tmp_path / "home", store=store)
        supervisor = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **engine.options_for(ctx, "truth-slice-demo"))
        outcome = supervisor.run({**fixture.ticket, "max_retries": 0})
    task_id = fixture.ticket["task_id"]
    result_artifact = next(a for a in store.list_artifacts(task_id) if a["kind"] == "execution_result")
    assert json.loads(Path(result_artifact["path"]).read_text())["failure_reason"] == "t3_run_failed"
    assert outcome.state == "BLOCKED", outcome
    assert outcome.reason == "retry_exhausted:provider_provider_failed:t3_run_failed", outcome
    assert store.get_task(task_id)["state_reason"] == outcome.reason


def test_worker_settings_are_live_persistent_and_validate_choices(tmp_path, monkeypatch):
    from orchidctl.worker_settings import WorkerSettings
    doc = table()
    doc["t3"]["instances"][0]["models"].append("claude-opus-5")
    base = T3Engine(parse_t3_config(doc), Secret(TOKEN))
    settings = WorkerSettings(base, tmp_path)

    async def discover():
        return [dict(instance=i.instance_id, model=m, family=i.provider_family, controls=[])
                for i in base.config.instances for m in i.models], []

    monkeypatch.setattr(settings, "discover", discover)
    previous = settings.document()["settings"]
    updated = dict(previous, settle=False, timeout=900, implementation=dict(instance="claudeAgent", model="claude-opus-5"))
    for bad in [dict(updated, timeout=-1), dict(updated, settle="yes"),
                dict(updated, implementation=dict(instance="claudeAgent", model="undeclared")),
                dict(updated, reviewers=[dict(instance="claude_second", model="claude-haiku-5-5")])]:
        with pytest.raises(ValueError):
            settings.document({"previous": previous, "settings": bad})
    assert not settings.path.exists()
    assert settings.document({"previous": previous, "settings": updated})["settings"] == updated
    assert settings.current.implementation.model == "claude-opus-5"
    assert settings.current.config.settle_threads is False
    assert base.implementation.model == IMPL["model"]
    assert WorkerSettings(base, tmp_path).current.config.provider_timeout_seconds == 900
    with pytest.raises(ValueError, match="Stale"):
        settings.document({"previous": previous, "settings": previous})


def test_review_switch_survives_restart_and_preserves_unavailable_reviewers(tmp_path, monkeypatch):
    from orchidctl.worker_settings import WorkerSettings
    base = T3Engine(parse_t3_config(table()), Secret(TOKEN))
    legacy = WorkerSettings.selection(base)
    assert legacy.pop("review_enabled") is True
    (tmp_path / "worker-settings.json").write_text(json.dumps(legacy))
    settings = WorkerSettings(base, tmp_path)
    choices = [dict(instance=i.instance_id, model=m, family=i.provider_family, controls=[])
               for i in base.config.instances for m in i.models]

    async def discover():
        return [c for c in choices if c["instance"] != base.review.instance_id], []

    monkeypatch.setattr(settings, "discover", discover)
    before = settings.document()["settings"]
    assert before["review_enabled"] is True
    for bad in [False, None, "off", 0]:
        invalid = dict(before, review_enabled=bad)
        if bad is False:
            invalid["reviewers"] = []
        with pytest.raises(ValueError):
            settings.document({"previous": before, "settings": invalid})
    off = dict(before, review_enabled=False)
    assert settings.document({"previous": before, "settings": off})["settings"] == off
    assert not settings.review_enabled()
    restored = WorkerSettings(base, tmp_path)
    assert not restored.review_enabled() and restored.current.review_chain == base.review_chain
    with pytest.raises(ValueError, match="Stale"):
        settings.document({"previous": before, "settings": before})
    with pytest.raises(ValueError, match="unavailable"):
        settings.document({"previous": off, "settings": before})
    assert not settings.review_enabled()

    async def restored_choices():
        return choices, []

    monkeypatch.setattr(settings, "discover", restored_choices)
    assert settings.document({"previous": off, "settings": before})["settings"] == before
    assert settings.review_enabled()
