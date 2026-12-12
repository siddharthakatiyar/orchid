"""Plan validation (docs/PLANNER.md): the checks a draft passes before an owner can approve it."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from orchidctl import schema
from orchidctl.plans import validate_draft
from planner.model import check_draft, derive_plan_id, node_order, topological_order

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAN_ID = "plan-demo"


def submission(**overrides: object) -> dict:
    document = {
        "schema_version": "orchid.execution-api/v1", "kind": "plan_submission", "correlation_id": "DEMO-PLAN",
        "repo": {"url": "https://example.test/acme/demo.git", "base_ref": "main", "default_branch": "main"},
        "objective": "Add notes for every step.",
        "task_defaults": {
            "prohibited_files": ["README.md", ".gitignore"],
            "frozen_interfaces": [{"interface_id": "readme", "rule": "unchanged", "locations": ["README.md"]}],
            "non_goals": ["Nothing else."],
            "required_tests": [{"test_id": "unit", "command": ["python", "-m", "unittest"], "timeout_seconds": 10,
                                "required": True}],
            "required_commit": {"minimum_count": 1, "message_subject": "Plan step",
                                "trailers": {"Orchid-Task": "${task_id}", "Orchid-Execution": "${execution_id}"}},
            "required_report": {"schema": "worker_output/v1", "relative_path": ".orchid/worker-output.json"},
        },
        "provider": {"constraints": {"allow_switch": False}},
        "budget": {"attempts": 1},
    }
    document.update(overrides)
    return document


def node(node_id: str, *deps: str, scope: list[str] | None = None, **extra: object) -> dict:
    return {"id": node_id, "title": f"Step {node_id}", "description": f"Do {node_id}.", "acceptance": [f"{node_id} done"],
            "scope": scope or [f"notes/{node_id}.txt"], "depends_on": list(deps), "size": "s", **extra}


def draft(*nodes: dict) -> dict:
    return {"schema": "orchid.plan/v1", "summary": "steps", "nodes": list(nodes)}


def check(plan: dict, sub: dict | None = None):
    return validate_draft(PLAN_ID, sub or submission(), plan, 1)


def test_a_diamond_is_valid_and_ordered_by_dependency() -> None:
    result = check(draft(node("d", "b", "c"), node("b", "a"), node("c", "a"), node("a")))
    assert result.ok, result.errors
    assert result.order == ["a", "b", "c", "d"]
    assert [n["id"] for n in node_order(result.draft)] == ["a", "b", "c", "d"]
    # every node already is a valid task_submission, ${task_id} substituted
    sub = result.submissions["d"]
    assert schema.validate(sub, "task_submission") == []
    assert sub["task"]["required_commit"]["trailers"]["Orchid-Task"] == "plan-demo-d"
    assert sub["task"]["owned_files"] == ["notes/d.txt"]
    assert sub["correlation_id"] == "plan-demo/d"


@pytest.mark.parametrize("nodes, message", [
    ((node("a", "b"), node("b", "a")), "dependency cycle: a -> b -> a"),
    ((node("a", "c"), node("b", "a"), node("c", "b")), "dependency cycle"),
    ((node("a", "a"),), "depends on itself"),
    ((node("a", "zzz"),), "which is not a node of this plan"),
    ((node("a"), node("a")), "used more than once"),
    ((node("a"), node("b", "a", "a")), "lists a node twice"),
])
def test_bad_graphs_are_refused_with_a_clear_reason(nodes: tuple, message: str) -> None:
    result = check(draft(*nodes))
    assert not result.ok
    assert any(message in error for error in result.errors), result.errors


def test_the_node_count_is_bounded() -> None:
    nodes = [node(f"n{i}") for i in range(13)]
    result = check(draft(*nodes))
    assert not result.ok and any("12" in error for error in result.errors)
    result = check(draft(*nodes[:5]), submission(max_nodes=4))
    assert not result.ok and any("at most 4" in error for error in result.errors)
    assert check(draft(*nodes[:12])).ok


@pytest.mark.parametrize("scope, message", [
    (["**"], "too broad"),
    (["."], ""),
    (["**/*.py"], "too broad"),
    (["."], ""),
    ([".orchid/x"], "reserved"),
    (["README.md"], "prohibited_files"),
    (["notes/a.txt", "notes/a.txt"], "twice"),
    (["../x"], ""),
    (["/etc/passwd"], ""),
])
def test_scopes_must_be_narrow_safe_and_allowed(scope: list[str], message: str) -> None:
    result = check(draft(node("a", scope=scope)))
    assert not result.ok
    assert any(message in error for error in result.errors), result.errors


def test_independent_nodes_sharing_scope_are_a_warning_not_an_error() -> None:
    result = check(draft(node("a", scope=["src/pkg/**"]), node("b", scope=["src/pkg/mod.py"])))
    assert result.ok and len(result.warnings) == 1 and "a and b" in result.warnings[0]
    ordered = check(draft(node("a", scope=["src/pkg/**"]), node("b", "a", scope=["src/pkg/mod.py"])))
    assert ordered.ok and ordered.warnings == []


def test_schema_violations_are_reported_before_graph_checks() -> None:
    bad = draft(node("a"))
    bad["nodes"][0]["size"] = "xl"
    bad["nodes"][0]["extra"] = 1
    result = check(bad)
    assert not result.ok and result.draft is None
    assert any("size" in error for error in result.errors) and any("extra" in error for error in result.errors)
    assert not check({"nodes": []}).ok
    assert not check("not a plan").ok  # type: ignore[arg-type]


def test_a_node_that_cannot_be_a_task_is_refused() -> None:
    sub = submission()
    sub["task_defaults"] = {**sub["task_defaults"], "required_tests": [{"test_id": "unit"}]}
    result = check(draft(node("a")), sub)
    assert not result.ok and any(error.startswith("node a: $.task.required_tests") for error in result.errors)


def test_topological_order_reports_cycle_members_only() -> None:
    order, stuck = topological_order([node("a"), node("b", "c"), node("c", "b"), node("d", "a")])
    assert order == ["a", "d"] and stuck == ["b", "c"]


def test_plan_ids_are_deterministic_and_bounded() -> None:
    assert derive_plan_id("FRI-42") == "plan-FRI-42"
    long = derive_plan_id("x" * 300)
    assert long.startswith("plan-") and len(long) <= 95 and long == derive_plan_id("x" * 300)
    assert derive_plan_id("a b/c") != derive_plan_id("a-b-c")
    assert ".." not in derive_plan_id("a..b")


def test_check_draft_is_independent_of_the_transport() -> None:
    calls = []
    result = check_draft(draft(node("a")), submission(), plan_id=PLAN_ID, revision=1,
                         schema_errors=lambda *args: calls.append(args) or [], submission_errors=lambda doc: [])
    assert result.ok and calls


def test_the_contract_files_are_valid_json_schema() -> None:
    from jsonschema import Draft202012Validator

    for name in ("plan.v1.json", "execution-api.v1.json"):
        Draft202012Validator.check_schema(json.loads((REPO_ROOT / "contracts" / name).read_text()))
    # the stdlib validator agrees with jsonschema on a draft
    from jsonschema import Draft202012Validator as V

    plan_schema = json.loads((REPO_ROOT / "contracts" / "plan.v1.json").read_text())
    validator = V({"$schema": plan_schema["$schema"], "$defs": plan_schema["$defs"], "$ref": "#/$defs/plan_draft"})
    good, bad = draft(node("a")), copy.deepcopy(draft(*[node(f"n{i}") for i in range(13)]))
    assert list(validator.iter_errors(good)) == [] and schema.validate(good, "plan_draft", contract="plan") == []
    assert list(validator.iter_errors(bad)) and schema.validate(bad, "plan_draft", contract="plan")
