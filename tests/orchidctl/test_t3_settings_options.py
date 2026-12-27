import json
from types import SimpleNamespace

import pytest

from execution.process import LocalProcessRunner
from orchidctl.t3_engine import T3Engine, provider_alias
from orchidctl.worker_settings import WorkerSettings
from policy import PolicyStore
from providers.t3_client import Secret
from providers.t3_config import parse_t3_config
from state import StateStore
from supervisor.demo import create_demo_fixture
from supervisor.supervisor import TruthSliceSupervisor
from tests.orchidctl.test_t3_engine import demo_t3_worker, table
from tests.providers.t3_fake import TOKEN, FakeT3Server


def make_settings(server, root):
    config = table(server.url, provider_timeout_seconds=60)
    desc = config["t3"]["instances"][0]
    desc["discover_models"] = True
    desc["options"] = [{"id": "locked", "value": True}]
    config["t3"]["roles"]["plan"] = dict(config["t3"]["roles"]["implementation"])
    controls = [
        {"id": "thought_level", "label": "Reasoning", "type": "select",
         "options": [{"id": "low"}, {"id": "high"}], "currentValue": "low"},
        {"id": "fast", "type": "boolean", "currentValue": True},
        {"id": "locked", "type": "boolean"},
        {"id": "untrusted", "type": "text", "currentValue": TOKEN},
    ]
    server.server_config["providers"] = [
        {"instanceId": d["instance_id"], "enabled": True, "status": "ready",
         "models": [{"slug": slug, "capabilities": {"optionDescriptors": controls}} for slug in [*d["models"], "new-model"]]}
        for d in config["t3"]["instances"]
    ] + [{"instanceId": "extra", "enabled": True, "status": "ready", "secret": TOKEN,
          "models": [{"slug": "gemini-4-neon", "secret": TOKEN}, {"slug": "invalid slug"}]},
         {"instanceId": "offline", "enabled": False}]
    return WorkerSettings(T3Engine(parse_t3_config(config), Secret(TOKEN)), root)


def test_safe_provider_options_round_trip_and_real_launch(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    test = fixture.ticket["required_tests"][0]["command"]
    PolicyStore(store).set("truth-slice-demo", {
        "allowed_engines": ["t3"], "allowed_providers": [provider_alias("claudeAgent"), provider_alias("codex")],
        "test_commands": [" ".join(test[:3])], "max_runtime_seconds": 3600,
    }, actor="owner", reason="test")
    with FakeT3Server(demo_t3_worker(fixture, LocalProcessRunner(tmp_path / "logs"))) as server:
        settings = make_settings(server, tmp_path)
        doc = settings.document()
        assert TOKEN not in json.dumps(doc)
        assert {p["instance"] for p in doc["unavailable"] if "allowlist" not in p["reason"]} == {"extra", "offline"}
        assert all(p["models"] == ["new-model"] for p in doc["unavailable"] if "allowlist" in p["reason"])
        assert next(p for p in doc["unavailable"] if p["instance"] == "extra")["models"] == ["gemini-4-neon"]
        assert [m["instance"] for m in doc["choices"] if m["model"] == "new-model"] == ["claudeAgent"]
        assert [o["id"] for o in doc["choices"][0]["controls"]] == ["thought_level", "fast"]
        old = doc["settings"]
        new = dict(old, implementation=dict(old["implementation"], model="new-model",
                                             options={"thought_level": "high", "fast": False}),
                   plan=dict(old["plan"], options={"thought_level": "low"}))
        assert settings.document({"previous": old, "settings": new})["settings"] == new
        restored = WorkerSettings(settings.base, tmp_path)
        assert restored.document()["settings"] == new
        engine = restored.current
        assert engine._adapter(engine.plan, engine.config).launch_options[-1] == {"id": "thought_level", "value": "low"}
        ctx = SimpleNamespace(root=tmp_path / "home", store=store)
        options = restored.options_for(ctx, "truth-slice-demo")
        outcome = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **options).run(fixture.ticket)
        assert outcome.state == "DONE", outcome
        assert server.launches[0]["modelSelection"] == {
            "instanceId": "claudeAgent", "model": "new-model",
            "options": [{"id": "locked", "value": True}, {"id": "fast", "value": False},
                        {"id": "thought_level", "value": "high"}],
        }
        assert "options" not in server.launches[1]["modelSelection"]


def test_invalid_options_do_not_persist(tmp_path):
    with FakeT3Server(None) as server:
        settings = make_settings(server, tmp_path)
        old = settings.document()["settings"]
        for options in [{"fast": 1}, {"fast": "false"}, {"thought_level": "invalid"}, {"locked": False},
                        {"other": "a"}, {"fast": {}}, None]:
            new = dict(old, implementation=dict(old["implementation"], options=options))
            with pytest.raises(ValueError):
                settings.document({"previous": old, "settings": new})
        assert not settings.path.exists()


@pytest.mark.parametrize("case", ["approved", "no_policy_grant", "no_guard", "overrun", "unknown", "ranked", "reviewer", "unaffordable", "unlimited"])
def test_metered_worker_requires_policy_and_reservation(tmp_path, case):
    from orchidctl.service import budget_guard_for

    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    project = "truth-slice-demo"
    ctx = SimpleNamespace(root=tmp_path / "home", store=store)
    grants = ["escalation", "deploy", "merge"]
    if case == "no_policy_grant":
        grants.append("paid_api_spend")
    PolicyStore(store).set(project, {
        "allowed_engines": ["t3"], "allowed_providers": [provider_alias("claudeAgent"), provider_alias("codex")],
        "test_commands": [" ".join(fixture.ticket["required_tests"][0]["command"][:3])],
        "max_runtime_seconds": 3600, "human_grant_required": grants,
        "budget": {} if case == "unlimited" else {"max_usd_per_task": 1, "max_usd_per_day": 3},
    }, actor="owner", reason="test")
    worker = demo_t3_worker(fixture, LocalProcessRunner(tmp_path / "logs"))

    async def script(thread, message):
        if case != "unknown":
            await thread.turn_usage("turn-1", inputTokens=10, cost=1.25 if case == "overrun" else 0.1)
        await worker(thread, message)

    with FakeT3Server(script) as server:
        config = table(server.url, provider_timeout_seconds=60)["t3"]
        config["instances"][1 if case == "reviewer" else 0].update(
            billing_mode="api", allow_estimated_spend=True, estimated_usd=0.4
        )
        if case == "unaffordable":
            config["instances"][1].update(billing_mode="api", allow_estimated_spend=True, estimated_usd=0.95)
        if case == "ranked":
            config["roles"]["implementation"] = {"candidates": [config["roles"]["implementation"]]}
        engine = T3Engine(parse_t3_config({"t3": config}), Secret(TOKEN))
        options = engine.options_for(ctx, project)
        if case != "no_guard":
            options["budget_guard"] = budget_guard_for(ctx, project)
        outcome = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **options).run(fixture.ticket)
        attempts = store.metered_attempts(fixture.ticket["task_id"])
        if case in ("no_policy_grant", "no_guard"):
            assert not server.launches and not attempts
            assert outcome.state == "BLOCKED", outcome
            return
        assert len(attempts) == 1, outcome
        assert attempts[0]["estimated_usd"] == 0.4
        assert attempts[0]["reported_usd"] == {"unknown": None, "overrun": 1.25}.get(case, 0.1), outcome
        if case in ("overrun", "unaffordable"):
            assert outcome.state == "BLOCKED" and len(server.launches) == 1, outcome
        else:
            assert outcome.state == "DONE", outcome

def test_option_withdrawn_after_save_blocks_launch(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    project = "truth-slice-demo"
    PolicyStore(store).set(project, {
        "allowed_engines": ["t3"], "allowed_providers": [provider_alias("claudeAgent"), provider_alias("codex")],
        "max_runtime_seconds": 3600,
    }, actor="owner", reason="test")
    with FakeT3Server(None) as server:
        settings = make_settings(server, tmp_path)
        old = settings.document()["settings"]
        new = dict(old, implementation=dict(old["implementation"], options={"fast": True}))
        settings.document({"previous": old, "settings": new})
        server.server_config["providers"][0]["models"][0]["capabilities"]["optionDescriptors"] = []
        options = settings.options_for(SimpleNamespace(root=tmp_path, store=store), project)
        result = TruthSliceSupervisor(store, fixture.repo, fixture.artifacts, **options).run(fixture.ticket)
        assert result.state == "BLOCKED" and not server.launches
        assert "t3_model_options_unavailable" in result.reason
