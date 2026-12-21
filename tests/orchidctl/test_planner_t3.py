"""The plan role on the T3 engine (``[t3.roles.plan]``; docs/PLANNER.md), against the fake T3 server only."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from contracts import ContractValidationError, ProviderRequest, WorkerInput, validate_worker_output
from orchidctl.t3_engine import ENGINE_ALIAS, T3Engine, provider_alias
from planner.generate import ReadOnlyCheckout, plan_request
from policy import PolicyStore
from providers.t3_adapter import build_t3_prompt
from providers.t3_client import Secret
from providers.t3_config import parse_t3_config
from state import StateStore
from supervisor.demo import create_demo_fixture
from tests.orchidctl.test_planner import DIAMOND
from tests.orchidctl.test_t3_engine import IMPL, table
from tests.providers.t3_fake import TOKEN, FakeT3Server

PLAN = {"instance_id": "claudeAgent", "model": "claude-sonnet-5-5"}


def plan_output(authority: dict, plan: dict) -> dict:
    return {"contract_version": "1", "schema": "worker_output/v1", "execution_id": authority["execution_id"],
            "task_id": authority["task_id"], "role": "plan", "status": "completed", "summary": "planned",
            "input_sha": authority["input_sha"], "head_sha": authority["input_sha"], "commit_shas": [],
            "changed_files": [], "requirements_addressed": [], "tests_claimed": [], "findings": [], "blockers": [],
            "open_questions": [], "plan": plan}


def test_the_plan_role_is_an_optional_configured_role():
    engine = T3Engine(parse_t3_config(table()), Secret(TOKEN))
    assert engine.plan is None and "plan" not in engine.describe()
    assert engine.planner_for(SimpleNamespace(root=Path("/nonexistent"), store=None), "p") is None
    cfg = parse_t3_config(table(roles={"implementation": dict(IMPL), "review": {"instance_id": "codex",
                                                                                "model": "gpt-5-codex"},
                                       "plan": dict(PLAN)}))
    engine = T3Engine(cfg, Secret(TOKEN))
    assert engine.plan.model == "claude-sonnet-5-5" and engine.describe().endswith("plan t3-claudeAgent/claude-sonnet-5-5")
    with pytest.raises(ContractValidationError, match="not declared"):
        parse_t3_config(table(roles={"implementation": dict(IMPL), "review": {"instance_id": "codex", "model": "gpt-5-codex"},
                                     "plan": {"instance_id": "ghost", "model": "m"}}))


def test_plan_reports_are_read_only_and_carry_a_plan():
    authority = {"execution_id": "e", "task_id": "plan-x", "input_sha": "a" * 40}
    assert validate_worker_output(plan_output(authority, DIAMOND)).plan["nodes"][0]["id"] == "a"
    for change in ({"head_sha": "b" * 40}, {"commit_shas": ["b" * 40]}, {"changed_files": ["x"]}, {"plan": None}):
        with pytest.raises(ContractValidationError):
            validate_worker_output({**plan_output(authority, DIAMOND), **change})
    implement = {**plan_output(authority, DIAMOND), "role": "implement", "commit_shas": ["b" * 40], "head_sha": "b" * 40}
    with pytest.raises(ContractValidationError, match="only in plan output"):
        validate_worker_output(implement)


def test_a_plan_runs_on_a_t3_thread_through_the_engine(tmp_path):
    fixture = create_demo_fixture(tmp_path / "fixture")
    store = StateStore(fixture.database)
    store.create_project("acme", str(fixture.repo), "main")
    PolicyStore(store).set("acme", {"allowed_engines": [ENGINE_ALIAS], "allowed_providers": [provider_alias("claudeAgent")],
                                    "max_runtime_seconds": 3600}, actor="owner", reason="test")
    prompts: list[dict] = []

    async def script(thread, message):
        text = message["text"]
        authority = json.loads(text[text.index("{"): text.index("\n\nRules:")])
        prompts.append({"authority": authority, "text": text})
        await thread.run_started()
        await thread.finish(plan_output(authority, DIAMOND))

    cfg = table(provider_timeout_seconds=60, roles={
        "implementation": dict(IMPL), "review": {"instance_id": "codex", "model": "gpt-5-codex"}, "plan": dict(PLAN)})
    with FakeT3Server(script) as server:
        cfg["t3"]["url"] = server.url
        engine = T3Engine(parse_t3_config(cfg), Secret(TOKEN))
        ctx = SimpleNamespace(root=tmp_path / "home", store=store)
        planner = engine.planner_for(ctx, "acme")
        plan = {"plan_id": "plan-x", "project_id": "acme", "base_sha": fixture.base_sha,
                "submission": {"objective": "Write notes.", "task_defaults": {"prohibited_files": ["README.md"]}}}
        request = plan_request(plan, revision=1, attempt=1, owner_notes="keep it small", previous_plan=None,
                               validation_errors=[])
        with ReadOnlyCheckout(fixture.repo, tmp_path / "checkout", fixture.base_sha) as checkout:
            run = planner.run(plan=plan, revision=1, attempt=1, checkout=checkout.path, repository=fixture.repo,
                              request=request)
            assert checkout.changes() == []
        launches = list(server.launches)
    assert run.failure is None and run.plan == DIAMOND, run
    assert run.provider == "t3-claudeAgent" and launches[0]["runtimeMode"] == "approval-required"
    authority = prompts[0]["authority"]
    assert authority["worker_role"] == "plan" and authority["plan_request"]["owner_notes"] == "keep it small"
    assert authority["plan_request"]["plan_schema"]["$ref"] == "#/$defs/plan_draft"
    assert "You are the planner" in prompts[0]["text"] and "do not edit or create files" in prompts[0]["text"]
    assert "Do not add code comments unless the owner explicitly asks" in prompts[0]["text"]


def test_the_prompt_of_other_roles_is_unchanged_by_the_plan_role(tmp_path):
    worker = WorkerInput(
        execution_id="e1", task={"task_id": "t1", "owned_files": ["a"]}, repository_path=tmp_path,
        worktree_path=tmp_path, context_packet={"plan_request": {"objective": "ignored"}}, permitted_tools=(),
        timeout_seconds=10, maximum_attempts=1, role="implement", input_sha="a" * 40,
    )
    prompt = build_t3_prompt(ProviderRequest("i", worker, "p"))
    assert "plan_request" not in prompt and "You are the planner" not in prompt


def test_the_plan_role_is_read_only_whatever_the_policy(tmp_path):
    from providers.t3_approvals import ApprovalQuery, ReadOnlyApprovalGate, read_only_authorizer_factory

    gate = ReadOnlyApprovalGate(tmp_path)
    (tmp_path / "src").mkdir()

    def decide(kind, command=None, paths=(), inner=None):
        return gate.decide(ApprovalQuery("r", kind, command, tuple(paths), inner)).accept

    assert decide("file-read", paths=["src/x.py"]) and decide("file-read", paths=[str(tmp_path / "README.md")])
    assert not decide("file-read", paths=["../outside"]) and not decide("file-read", paths=[".git/config"])
    assert not decide("file-read") and not decide("file-change", paths=["src/x.py"])
    assert decide("command", ("git", "log", "--oneline", "-5")) and decide("command", ("git", "grep", "-n", "def"))
    assert decide("command", ("git", "log", "-p", "main..HEAD", "--", "src/x.py"))
    assert decide("command", ("git", "show", f"HEAD:{tmp_path / 'src'}".replace(str(tmp_path) + "/", "")))
    assert decide("command", ("git", "diff", "HEAD~1", "--", str(tmp_path / "src")))
    assert decide("command", ("/bin/bash", "-lc", "git status"), inner=("git", "status"))
    for refused in (("git", "update-ref", "refs/heads/main", "x"), ("git", "commit", "-m", "x"),
                    ("git", "-C", "/elsewhere", "log"), ("git", "diff", "--output=/tmp/x"),
                    ("git", "grep", "-Ovim", "x"), ("git", "log", "--ext-diff"), ("rm", "-rf", "src"),
                    ("python3", "-c", "print(1)"), (),
                    ("git", "diff", "--no-index", "/etc/passwd", "x"), ("git", "blame", "--contents=/etc/passwd", "x"),
                    ("git", "blame", "--contents", "/etc/passwd", "x"), ("git", "grep", "-nf", "/etc/passwd"),
                    ("git", "grep", "--file=/etc/passwd"), ("git", "ls-files", "--exclude-from=/etc/passwd"),
                    ("git", "ls-files", "-X", "/etc/passwd"), ("git", "log", "--pathspec-from-file=/etc/passwd"),
                    ("git", "blame", "--ignore-revs-file", "/etc/passwd", "x"), ("git", "rev-list", "--stdin"),
                    ("git", "show", "HEAD", "--", "/etc/passwd"), ("git", "log", "--", "../outside"),
                    ("git", "log", "--", "~/secret")):
        assert not decide("command", refused), refused
    assert not decide("mcp-tool")
    # the engine wires this gate, never the project's policy gate, for the plan binding
    request = SimpleNamespace(worker=SimpleNamespace(worktree_path=tmp_path))
    assert isinstance(read_only_authorizer_factory()(request), ReadOnlyApprovalGate)


def test_the_engine_gives_the_planner_the_read_only_gate(tmp_path):
    from providers.t3_approvals import ReadOnlyApprovalGate

    cfg = parse_t3_config(table(roles={"implementation": dict(IMPL), "review": {"instance_id": "codex",
                                                                                "model": "gpt-5-codex"},
                                       "plan": dict(PLAN)}))
    store = StateStore(tmp_path / "state.db")
    planner = T3Engine(cfg, Secret(TOKEN)).planner_for(SimpleNamespace(root=tmp_path, store=store), "acme")
    adapter = planner.gateway._registry.get("t3-claudeAgent")
    request = SimpleNamespace(worker=SimpleNamespace(worktree_path=tmp_path))
    assert isinstance(adapter._authorizer(request), ReadOnlyApprovalGate)
