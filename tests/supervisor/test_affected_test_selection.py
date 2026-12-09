"""Affected-test selection through ContextOS impact (roadmap Phase 2).

Uses fake ``contextos`` executables only; never reads or touches ``~/.contextos``.
"""

from __future__ import annotations

import json
import shlex
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from contracts import CancellationToken
from orchidctl import service
from policy import PolicyError, normalize_policy, parse_policy, policy_sha256
from supervisor.contextos_provider import ContextOSProvider
from supervisor.demo import create_demo_fixture
from supervisor.test_selection import is_config_or_build_file, resolve_pytest_selector
from tests.orchidctl.conftest import assert_valid

PROJECT = "truth-slice-demo"


# --- helpers ----------------------------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _base_policy(test_commands: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "allowed_engines": ["codex_cli"],
        "allowed_providers": ["openai_primary"],
        "allowed_commands": ["git status"],
        "test_commands": test_commands,
        "max_runtime_seconds": 1800,
        **extra,
    }


def _ctx(fixture: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "orchid-home"
    monkeypatch.setenv(service.ROOT_ENV, str(root))
    return service.open_context(root, db=fixture.database)


def _fake_contextos(
    tmp_path: Path,
    *,
    impact_response: dict[str, Any] | str | None = None,
    impact_exit: int = 0,
    sleep_seconds: float = 0.0,
    name: str = "fake-contextos",
) -> tuple[Path, Path, Path]:
    """Fake ``contextos`` CLI: records args + stdin diff and returns the configured JSON for ``impact``."""

    script = tmp_path / name
    log_path = tmp_path / f"{name}.log"
    stdin_path = tmp_path / f"{name}.stdin"
    response_path = tmp_path / f"{name}.response"
    if isinstance(impact_response, str):
        response_path.write_text(impact_response, encoding="utf-8")
    elif impact_response is not None:
        response_path.write_text(json.dumps(impact_response), encoding="utf-8")
    else:
        response_path.write_text("{}", encoding="utf-8")

    body = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, sys, time
        with open({str(log_path)!r}, "a", encoding="utf-8") as log:
            log.write(json.dumps(sys.argv[1:]) + "\\n")
        data = sys.stdin.read()
        with open({str(stdin_path)!r}, "w", encoding="utf-8") as dump:
            dump.write(data)
        if sys.argv[1:2] == ["pack"]:
            # Fail closed for pack so ContextBuilder continues cleanly without needing a recorded pack fixture.
            sys.stdout.write(json.dumps({{"error": {{"code": "not_indexed"}}}}))
            sys.exit(1)
        if sys.argv[1:2] == ["impact"]:
            if {sleep_seconds!r} > 0:
                time.sleep({sleep_seconds!r})
            sys.stdout.write(open({str(response_path)!r}, encoding="utf-8").read())
            sys.exit({impact_exit!r})
        sys.exit(2)
        """
    )
    script.write_text(body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script, log_path, stdin_path


def _impact_ok(
    impacted: list[dict[str, Any]],
    *,
    changed_files: list[str] | None = None,
    warnings: list[str] | None = None,
    truncated: bool = False,
    truncation: dict[str, Any] | None = None,
    pagination: dict[str, Any] | None = None,
    coverage: dict[str, Any] | None = None,
    changes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if changes is None and changed_files is not None:
        changes = [
            {"viewId": "v1", "file": f, "status": "modified", "ranges": [], "refs": [f"v1:{f}:1-5"], "symbols": []}
            for f in changed_files
        ]
    return {
        "changes": changes if changes is not None else [],
        "impacted": impacted,
        "coverage": coverage
        if coverage is not None
        else {
            "basis": "indexed-imports-and-recorded-links",
            "repos": [{"repo": "demo", "viewId": "v1", "projectId": "p", "imports": 3, "links": 0, "eligibleLinks": 0, "hasData": True, "generation": 1}],
            "unknownRepos": [],
            "complete": False,
        },
        "warnings": warnings if warnings is not None else [],
        "truncated": truncated,
        "truncation": truncation if truncation is not None else {"resultLimit": False, "depthLimit": False},
        "pagination": pagination if pagination is not None else {"limit": 100, "offset": 0, "total": len(impacted), "hasMore": False},
        "summary": "impact summary",
    }


def _multi_test_fixture(tmp_path: Path, *, change_files: dict[str, str] | None = None):
    """Build a demo fixture repo with multiple pytest files that log every executed test case to disk."""

    fixture = create_demo_fixture(tmp_path / "f")
    runs_log = tmp_path / "test_runs.jsonl"
    repo = fixture.repo

    (repo / "alpha.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "beta.py").write_text("def mul(a: int, b: int) -> int:\n    return a * b\n", encoding="utf-8")
    (repo / "test_alpha.py").write_text(
        textwrap.dedent(
            f"""\
            import json
            from pathlib import Path
            from alpha import add

            def _record(name: str) -> None:
                with Path({str(runs_log)!r}).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{"test": name, "cwd": str(Path.cwd())}}) + "\\n")

            def _helper():
                return 2

            def test_alpha_one():
                _record("test_alpha_one")
                assert add(1, _helper()) == 3

            def test_alpha_two():
                _record("test_alpha_two")
                assert add(2, 2) == 4
            """
        ),
        encoding="utf-8",
    )
    (repo / "test_beta.py").write_text(
        textwrap.dedent(
            f"""\
            import json
            from pathlib import Path
            from beta import mul

            def test_beta_one():
                with Path({str(runs_log)!r}).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{"test": "test_beta_one", "cwd": str(Path.cwd())}}) + "\\n")
                assert mul(2, 3) == 6
            """
        ),
        encoding="utf-8",
    )
    (repo / "test_smoke.py").write_text(
        textwrap.dedent(
            f"""\
            import json
            from pathlib import Path

            def test_smoke_boot():
                with Path({str(runs_log)!r}).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{"test": "test_smoke_boot", "cwd": str(Path.cwd())}}) + "\\n")
                assert True
            """
        ),
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    (repo / ".gitignore").write_text(".worktrees/\n__pycache__/\n.orchid/\n.pytest_cache/\n", encoding="utf-8")
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add multi-file test suite")
    base_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "fixture-control")

    writes = change_files if change_files is not None else {
        "alpha.py": "def add(a: int, b: int) -> int:\n    return int(a) + int(b)\n",
    }
    owned = sorted(set(fixture.ticket["owned_files"]) | set(writes))
    task_id = fixture.ticket["task_id"]
    fixture.ticket["base_sha"] = base_sha
    fixture.ticket["owned_files"] = owned
    fixture.ticket["required_tests"] = [
        {
            "test_id": "unit",
            "command": [sys.executable, "-m", "pytest", "-q"],
            "required": True,
            "timeout_seconds": 30,
        }
    ]
    fixture.worker_plan["writes"] = writes
    fixture.worker_plan["commands"] = [
        {"command": ["git", "add", *sorted(writes)]},
        {
            "command": [
                "git",
                "commit",
                "-m",
                fixture.ticket["required_commit"]["message_subject"],
                "-m",
                f"Orchid-Task: {task_id}\nOrchid-Execution: ${{execution_id}}",
            ]
        },
    ]
    return fixture, runs_log


def _read_run_log(runs_log: Path) -> list[dict[str, str]]:
    if not runs_log.exists():
        return []
    return [json.loads(line) for line in runs_log.read_text(encoding="utf-8").splitlines() if line]


def _stage_runs(entries: list[dict[str, str]], store: Any, task_id: str) -> dict[str, list[str]]:
    worktrees = {str(Path(w["path"]).resolve()): w["role"] for w in store.list_worktrees(task_id)}
    by_role: dict[str, list[str]] = {"implement": [], "integration": []}
    for entry in entries:
        role = worktrees.get(str(Path(entry["cwd"]).resolve()), "other")
        by_role.setdefault(role, []).append(entry["test"])
    return by_role


def _build(ctx: Any, fixture: Any):
    return service.build_supervisor(
        ctx,
        PROJECT,
        fixture.repo,
        artifact_root=fixture.artifacts,
        implementation_plan=fixture.worker_plan,
        review_plan=fixture.review_plan,
        provider_timeout_seconds=10,
    )


def _verification_json(fixture: Any, store: Any) -> dict[str, Any]:
    tid = fixture.ticket["task_id"]
    artifact = next(a for a in store.list_artifacts(tid) if a["kind"] == "test_result")
    return json.loads(Path(artifact["path"]).read_text(encoding="utf-8"))


# --- 1. Policy validation ---------------------------------------------------------------------------------


def test_policy_without_test_selection_keeps_identical_hash() -> None:
    base = _base_policy(["pytest -q"])
    first = normalize_policy(base)
    assert "test_selection" not in first
    assert parse_policy(base).test_selection is None
    assert policy_sha256(first) == policy_sha256(normalize_policy(first))


def test_policy_accepts_valid_test_selection_and_round_trips() -> None:
    doc = _base_policy(
        ["pytest -q"],
        test_selection={
            "mode": "affected",
            "fallback": "full",
            "always_run": ["test_smoke.py", "smoke"],
            "full_run_patterns": ["config/*.yaml"],
            "depth": 4,
        },
    )
    parsed = parse_policy(doc)
    assert parsed.test_selection is not None
    assert parsed.test_selection.enabled is True
    assert parsed.test_selection.always_run == ("test_smoke.py", "smoke")
    assert parsed.test_selection.full_run_patterns == ("config/*.yaml",)
    assert parsed.test_selection.depth == 4
    assert normalize_policy(doc)["test_selection"] == {
        "mode": "affected",
        "fallback": "full",
        "always_run": ["test_smoke.py", "smoke"],
        "full_run_patterns": ["config/*.yaml"],
        "depth": 4,
    }


@pytest.mark.parametrize(
    ("bad", "fragment"),
    [
        ("affected", "test_selection must be an object"),
        ({"mode": "smart"}, "test_selection.mode"),
        ({"mode": "affected", "fallback": "skip"}, "test_selection.fallback"),
        ({"mode": "affected", "extra": 1}, "unknown field 'extra'"),
        ({"mode": "affected", "always_run": ["-k foo"]}, "not a safe test_id or relative selector"),
        ({"mode": "affected", "always_run": ["../escape.py"]}, "not a safe test_id or relative selector"),
        ({"mode": "affected", "always_run": ["/etc/passwd"]}, "not a safe test_id or relative selector"),
        ({"mode": "affected", "always_run": ["@args.txt"]}, "not a safe test_id or relative selector"),
        ({"mode": "affected", "always_run": ["a.py;rm -rf /"]}, "not a safe test_id or relative selector"),
        ({"mode": "affected", "full_run_patterns": ["/abs/*.yml"]}, "not a valid relative glob pattern"),
        ({"mode": "affected", "depth": 0}, "test_selection.depth"),
        ({"mode": "affected", "depth": 13}, "test_selection.depth"),
        ({"mode": "affected", "depth": True}, "test_selection.depth"),
    ],
)
def test_invalid_test_selection_policies_are_rejected(bad: Any, fragment: str) -> None:
    with pytest.raises(PolicyError) as caught:
        parse_policy(_base_policy(["pytest -q"], test_selection=bad))
    assert any(fragment in err for err in caught.value.errors), caught.value.errors


# --- 2. Default off is byte-identical ---------------------------------------------------------------------


def test_default_off_makes_no_impact_call_and_writes_no_selection_metadata(tmp_path, monkeypatch) -> None:
    fixture, runs_log = _multi_test_fixture(tmp_path)
    cli, cli_log, _ = _fake_contextos(tmp_path, impact_response=_impact_ok([]))
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    # ContextOS provider enabled, but test_selection NOT opted in -> zero impact calls, byte-identical output.
    service.policy_set(ctx, PROJECT, _base_policy([cmd], context_provider={"enabled": True, "binary": str(cli), "project": "p"}))

    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    verif = _verification_json(fixture, ctx.store)
    assert "test_selection" not in verif
    assert not [a for a in ctx.store.list_artifacts(tid) if a["kind"] == "test_selection"]
    assert not [e for e in ctx.store.list_events(task_id=tid) if e["event_type"] == "test_selection"]
    # CLI may have been called for `pack`, never for `impact`.
    calls = [json.loads(line) for line in cli_log.read_text().splitlines()] if cli_log.exists() else []
    assert all(call[:1] != ["impact"] for call in calls)
    # Full suite ran in both stages.
    by_role = _stage_runs(_read_run_log(runs_log), ctx.store, tid)
    assert set(by_role["integration"]) == {"test_alpha_one", "test_alpha_two", "test_beta_one", "test_smoke_boot"}


# --- 3. Happy path: affected in SELF_TEST, FULL in INTEGRATION -------------------------------------------


def test_affected_tests_run_in_self_test_and_full_suite_runs_in_integration(tmp_path, monkeypatch) -> None:
    fixture, runs_log = _multi_test_fixture(tmp_path)
    impact = _impact_ok(
        [{"file": "test_alpha.py", "symbol": "test_alpha_one", "relation": "imports", "confidence": "deterministic", "status": "verified"}],
        changed_files=["alpha.py"],
    )
    cli, cli_log, stdin_dump = _fake_contextos(tmp_path, impact_response=impact)
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [cmd],
            context_provider={"enabled": True, "binary": str(cli), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full", "always_run": ["test_smoke.py"]},
        ),
    )

    outcome = _build(ctx, fixture).run(fixture.ticket)
    assert outcome.state == "DONE"
    tid = fixture.ticket["task_id"]

    by_role = _stage_runs(_read_run_log(runs_log), ctx.store, tid)
    # SELF_TEST ran ONLY the affected node id + always_run test!
    assert sorted(by_role["implement"]) == ["test_alpha_one", "test_smoke_boot"]
    # INTEGRATION ran the FULL suite!
    assert sorted(by_role["integration"]) == ["test_alpha_one", "test_alpha_two", "test_beta_one", "test_smoke_boot"]

    # CLI was called with `impact --json --project p --diff-file - --depth 2` and received the git diff on stdin.
    impact_calls = [json.loads(line) for line in cli_log.read_text().splitlines() if json.loads(line)[:1] == ["impact"]]
    assert impact_calls == [["impact", "--json", "--project", "p", "--diff-file", "-", "--depth", "2"]]
    assert "alpha.py" in stdin_dump.read_text(encoding="utf-8")

    # Verification artifact records mode, reason, selectors, and per-test commands.
    verif = _verification_json(fixture, ctx.store)
    sel = verif["test_selection"]
    assert sel["mode"] == "affected"
    assert sel["reason"] == "affected_selected"
    assert sel["affected_tests"] == ["test_alpha.py::test_alpha_one"]
    assert sel["always_run"] == ["test_smoke.py"]
    assert sel["tests"]["unit"]["mode"] == "affected"
    assert sel["tests"]["unit"]["selectors"] == ["test_alpha.py::test_alpha_one", "test_smoke.py"]

    # Durable test_selection artifacts and events exist for BOTH candidate (affected) and integration (full).
    sel_artifacts = {a["stage"]: a["payload"] for a in ctx.store.list_artifacts(tid) if a["kind"] == "test_selection"}
    assert sel_artifacts["candidate"]["mode"] == "affected"
    assert sel_artifacts["integration"]["mode"] == "full"
    assert sel_artifacts["integration"]["reason"] == "integration_stage_always_full"

    # Execution API event page stays strictly valid and surfaces both test_selection events.
    page = service.global_event_page(ctx, 0)
    assert_valid(page, "event_page")
    sel_events = [
        e for e in page["events"]
        if e["type"] == "state_changed" and isinstance(e["payload"].get("reason"), str) and e["payload"]["reason"].startswith("test_selection:")
    ]
    assert len(sel_events) == 2
    assert sel_events[0]["payload"]["from"] == "SELF_TEST" and "mode=affected" in sel_events[0]["payload"]["reason"]
    assert sel_events[1]["payload"]["from"] == "INTEGRATION" and "integration_stage_always_full" in sel_events[1]["payload"]["reason"]


def test_always_run_by_test_id_keeps_that_required_test_full(tmp_path, monkeypatch) -> None:
    fixture, runs_log = _multi_test_fixture(tmp_path)
    fixture.ticket["required_tests"] = [
        {"test_id": "unit", "command": [sys.executable, "-m", "pytest", "-q"], "required": True, "timeout_seconds": 30},
        {"test_id": "smoke", "command": [sys.executable, "-m", "pytest", "-q", "test_smoke.py"], "required": True, "timeout_seconds": 30},
    ]
    impact = _impact_ok([{"file": "test_alpha.py", "symbol": "test_alpha_one"}], changed_files=["alpha.py"])
    cli, _, _ = _fake_contextos(tmp_path, impact_response=impact)
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [shlex.join([sys.executable, "-m", "pytest", "-q"])],
            context_provider={"enabled": True, "binary": str(cli), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full", "always_run": ["smoke"]},
        ),
    )

    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    verif = _verification_json(fixture, ctx.store)
    assert verif["test_selection"]["tests"]["unit"]["mode"] == "affected"
    assert verif["test_selection"]["tests"]["smoke"]["mode"] == "full"
    assert verif["test_selection"]["tests"]["smoke"]["reason"] == "always_run"
    by_role = _stage_runs(_read_run_log(runs_log), ctx.store, tid)
    assert sorted(by_role["implement"]) == ["test_alpha_one", "test_smoke_boot"]


# --- 4. Fail-closed fallbacks -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "impact_response", "impact_exit", "expected_reason", "expected_code"),
    [
        ("nonzero_exit", '{"error": {"code": "daemon_down"}}', 1, "contextos_unavailable", "nonzero_exit"),
        ("bad_json", "not-json", 0, "contextos_unavailable", "output_not_json"),
        ("truncated", _impact_ok([{"file": "test_alpha.py"}], truncated=True), 0, "impact_partial_or_unknown", "impact_truncated"),
        ("depth_limit", _impact_ok([{"file": "test_alpha.py"}], truncation={"resultLimit": False, "depthLimit": True}), 0, "impact_partial_or_unknown", "impact_truncated"),
        ("has_more", _impact_ok([{"file": "test_alpha.py"}], pagination={"limit": 100, "offset": 0, "total": 200, "hasMore": True}), 0, "impact_partial_or_unknown", "impact_truncated"),
        ("warnings", _impact_ok([{"file": "test_alpha.py"}], warnings=["No indexed chunks for demo:alpha.py; impact is unknown."]), 0, "impact_partial_or_unknown", "impact_warnings"),
        ("unknown_repos", _impact_ok([{"file": "test_alpha.py"}], coverage={"repos": [{"hasData": True}], "unknownRepos": ["v2"], "complete": False}), 0, "impact_partial_or_unknown", "unknown_repos"),
        ("no_index_data", _impact_ok([{"file": "test_alpha.py"}], coverage={"repos": [{"hasData": False}], "unknownRepos": [], "complete": False}), 0, "impact_partial_or_unknown", "no_index_data"),
        ("coverage_partial", _impact_ok([{"file": "test_alpha.py"}], coverage={"partial": True}), 0, "impact_partial_or_unknown", "coverage_partial"),
        ("stale_item", _impact_ok([{"file": "test_alpha.py", "status": "stale"}]), 0, "impact_partial_or_unknown", "unverified_impact_item"),
        ("unindexed_change", _impact_ok([{"file": "test_alpha.py"}], changes=[{"file": "alpha.py", "refs": []}]), 0, "impact_partial_or_unknown", "unindexed_changed_file"),
        ("empty_mapping", _impact_ok([], changed_files=["alpha.py"]), 0, "empty_mapping", None),
        ("non_test_only", _impact_ok([{"file": "beta.py"}], changed_files=["alpha.py"]), 0, "empty_mapping", None),
        ("path_traversal", _impact_ok([{"file": "../test_evil.py"}]), 0, "contextos_unavailable", "schema"),
    ],
)
def test_impact_failures_partial_and_empty_fall_back_to_full_suite(
    tmp_path, monkeypatch, case, impact_response, impact_exit, expected_reason, expected_code
) -> None:
    fixture, runs_log = _multi_test_fixture(tmp_path)
    cli, _, _ = _fake_contextos(tmp_path, impact_response=impact_response, impact_exit=impact_exit, name=f"ctx-{case}")
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [cmd],
            context_provider={"enabled": True, "binary": str(cli), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )

    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    verif = _verification_json(fixture, ctx.store)
    sel = verif["test_selection"]
    assert sel["mode"] == "full"
    assert sel["reason"] == expected_reason
    if expected_code is not None:
        assert sel["impact"]["code"] == expected_code
    by_role = _stage_runs(_read_run_log(runs_log), ctx.store, tid)
    assert sorted(by_role["implement"]) == ["test_alpha_one", "test_alpha_two", "test_beta_one", "test_smoke_boot"]


def test_config_or_build_change_forces_full_suite_without_calling_contextos(tmp_path, monkeypatch) -> None:
    fixture, runs_log = _multi_test_fixture(
        tmp_path,
        change_files={"pyproject.toml": '[project]\nname = "demo"\nversion = "0.2.0"\n'},
    )
    cli, cli_log, _ = _fake_contextos(tmp_path, impact_response=_impact_ok([{"file": "test_alpha.py"}]))
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [cmd],
            context_provider={"enabled": True, "binary": str(cli), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )

    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    verif = _verification_json(fixture, ctx.store)
    sel = verif["test_selection"]
    assert sel["mode"] == "full"
    assert sel["reason"] == "config_or_build_changed"
    assert sel["config_trigger_files"] == ["pyproject.toml"]
    impact_calls = [json.loads(line) for line in cli_log.read_text().splitlines() if json.loads(line)[:1] == ["impact"]] if cli_log.exists() else []
    assert impact_calls == []
    by_role = _stage_runs(_read_run_log(runs_log), ctx.store, tid)
    assert sorted(by_role["implement"]) == ["test_alpha_one", "test_alpha_two", "test_beta_one", "test_smoke_boot"]


def test_context_provider_disabled_falls_back_to_full_suite(tmp_path, monkeypatch) -> None:
    fixture, runs_log = _multi_test_fixture(tmp_path)
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [cmd],
            context_provider={"enabled": False},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )

    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    verif = _verification_json(fixture, ctx.store)
    assert verif["test_selection"]["mode"] == "full"
    assert verif["test_selection"]["reason"] == "context_provider_disabled"
    by_role = _stage_runs(_read_run_log(runs_log), ctx.store, fixture.ticket["task_id"])
    assert len(by_role["implement"]) == 4


def test_missing_binary_and_timeout_fall_back_to_full_suite(tmp_path, monkeypatch) -> None:
    fixture, _ = _multi_test_fixture(tmp_path / "missing")
    ctx = _ctx(fixture, tmp_path / "missing", monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [cmd],
            context_provider={"enabled": True, "binary": str(tmp_path / "does-not-exist"), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    verif = _verification_json(fixture, ctx.store)
    assert verif["test_selection"]["mode"] == "full"
    assert verif["test_selection"]["reason"] == "contextos_unavailable"
    assert verif["test_selection"]["impact"]["code"] == "binary_missing"

    fixture2, _ = _multi_test_fixture(tmp_path / "timeout")
    slow_cli, _, _ = _fake_contextos(tmp_path / "timeout", impact_response=_impact_ok([]), sleep_seconds=5.0, name="slow-ctx")
    ctx2 = _ctx(fixture2, tmp_path / "timeout", monkeypatch)
    cmd2 = shlex.join(fixture2.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx2,
        PROJECT,
        _base_policy(
            [cmd2],
            context_provider={"enabled": True, "binary": str(slow_cli), "project": "p", "timeout_seconds": 0.3},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    assert _build(ctx2, fixture2).run(fixture2.ticket).state == "DONE"
    verif2 = _verification_json(fixture2, ctx2.store)
    assert verif2["test_selection"]["mode"] == "full"
    assert verif2["test_selection"]["reason"] == "contextos_unavailable"
    assert verif2["test_selection"]["impact"]["code"] == "timeout"


def test_failing_affected_test_blocks_review_and_records_selection_metadata(tmp_path, monkeypatch) -> None:
    fixture, runs_log = _multi_test_fixture(
        tmp_path,
        change_files={"alpha.py": "def add(a: int, b: int) -> int:\n    return 999\n"},
    )
    impact = _impact_ok([{"file": "test_alpha.py", "symbol": "test_alpha_one"}], changed_files=["alpha.py"])
    cli, _, _ = _fake_contextos(tmp_path, impact_response=impact)
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [cmd],
            context_provider={"enabled": True, "binary": str(cli), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )

    outcome = _build(ctx, fixture).run(fixture.ticket)
    assert outcome.state == "RETRYABLE"
    tid = fixture.ticket["task_id"]
    assert not ctx.store.list_reviews(tid)
    verif = _verification_json(fixture, ctx.store)
    assert verif["passed"] is False
    assert verif["test_selection"]["mode"] == "affected"
    by_role = _stage_runs(_read_run_log(runs_log), ctx.store, tid)
    assert by_role["implement"] == ["test_alpha_one"]
    assert by_role["integration"] == []


def test_affected_selection_works_with_flaky_reruns(tmp_path, monkeypatch) -> None:
    fixture, _ = _multi_test_fixture(tmp_path)
    counter = tmp_path / "flaky_count.txt"
    repo = fixture.repo
    (repo / "test_flaky_alpha.py").write_text(
        textwrap.dedent(
            f"""\
            from pathlib import Path
            from alpha import add

            def test_flaky_affected():
                p = Path({str(counter)!r})
                n = len(p.read_text().splitlines()) + 1 if p.exists() else 1
                with p.open("a", encoding="utf-8") as fh:
                    fh.write("x\\n")
                assert n >= 2 and add(1, 2) == 3
            """
        ),
        encoding="utf-8",
    )
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", "test_flaky_alpha.py")
    _git(repo, "commit", "-m", "Add flaky affected test")
    fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "fixture-control")

    impact = _impact_ok([{"file": "test_flaky_alpha.py", "symbol": "test_flaky_affected"}], changed_files=["alpha.py"])
    cli, _, _ = _fake_contextos(tmp_path, impact_response=impact)
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [cmd],
            flaky_reruns=1,
            context_provider={"enabled": True, "binary": str(cli), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )

    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    # 2 runs in SELF_TEST (fail then pass) + 1 run in INTEGRATION (passes on first try).
    assert len(counter.read_text(encoding="utf-8").splitlines()) == 3
    verif = _verification_json(fixture, ctx.store)
    assert verif["test_selection"]["mode"] == "affected"
    assert any(a["kind"] == "flaky_test" for a in ctx.store.list_artifacts(fixture.ticket["task_id"]))


def test_missing_always_run_selector_falls_back_to_full_suite(tmp_path, monkeypatch) -> None:
    fixture, _ = _multi_test_fixture(tmp_path)
    cli, _, _ = _fake_contextos(tmp_path, impact_response=_impact_ok([{"file": "test_alpha.py"}]))
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [cmd],
            context_provider={"enabled": True, "binary": str(cli), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full", "always_run": ["test_nonexistent.py"]},
        ),
    )
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    verif = _verification_json(fixture, ctx.store)
    assert verif["test_selection"]["mode"] == "full"
    assert verif["test_selection"]["reason"] == "always_run_missing"


# --- 5. AST symbol resolution, helper fallback, recovery, and flaky_reruns --------------------------------


def test_ast_symbol_resolution_handles_functions_classes_and_helpers(tmp_path: Path) -> None:
    test_file = tmp_path / "test_mod.py"
    test_file.write_text(
        textwrap.dedent(
            """\
            def _helper():
                pass

            def test_top():
                pass

            class TestGroup:
                def test_method(self):
                    pass
            """
        ),
        encoding="utf-8",
    )
    assert resolve_pytest_selector(tmp_path, "test_mod.py", "test_top") == "test_mod.py::test_top"
    assert resolve_pytest_selector(tmp_path, "test_mod.py", "TestGroup") == "test_mod.py::TestGroup"
    assert resolve_pytest_selector(tmp_path, "test_mod.py", "TestGroup.test_method") == "test_mod.py::TestGroup::test_method"
    # Non-test helper symbol falls back safely to the whole test file instead of a broken node id.
    assert resolve_pytest_selector(tmp_path, "test_mod.py", "_helper") == "test_mod.py"
    assert resolve_pytest_selector(tmp_path, "test_mod.py", "nonexistent") == "test_mod.py"
    assert resolve_pytest_selector(tmp_path, "missing.py", "test_top") is None
    assert is_config_or_build_file("conftest.py")
    assert is_config_or_build_file("tests/unit/conftest.py")
    assert is_config_or_build_file("uv.lock")
    assert is_config_or_build_file("package-lock.json")
    assert is_config_or_build_file(".github/workflows/ci.yml")
    assert not is_config_or_build_file("src/alpha.py")


def test_recovery_reuses_recorded_selection_without_reinvoking_contextos(tmp_path, monkeypatch) -> None:
    fixture, runs_log = _multi_test_fixture(tmp_path)
    impact = _impact_ok([{"file": "test_alpha.py", "symbol": "test_alpha_one"}], changed_files=["alpha.py"])
    cli, cli_log, _ = _fake_contextos(tmp_path, impact_response=impact)
    ctx = _ctx(fixture, tmp_path, monkeypatch)
    cmd = shlex.join(fixture.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx,
        PROJECT,
        _base_policy(
            [cmd],
            context_provider={"enabled": True, "binary": str(cli), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )

    sup = _build(ctx, fixture)
    outcome = sup.run(fixture.ticket)
    assert outcome.state == "DONE"
    tid = fixture.ticket["task_id"]
    wt = Path(ctx.store.list_worktrees(tid)[0]["path"])

    # Re-invoking run_required_tests for the same (task, candidate, sha) must recover cleanly and NOT call impact again.
    calls_before = len([l for l in cli_log.read_text().splitlines() if json.loads(l)[:1] == ["impact"]])
    recovered = sup.verifier.run_required_tests(
        fixture.ticket,
        stage="candidate",
        candidate_sha=outcome.candidate_sha,
        worktree=wt,
        cancellation=CancellationToken(),
        changed_files=("alpha.py",),
    )
    calls_after = len([l for l in cli_log.read_text().splitlines() if json.loads(l)[:1] == ["impact"]])
    assert calls_before == 1 and calls_after == 1
    assert len(recovered) == 1 and recovered[0]["status"] == "succeeded"
    assert recovered[0]["command"][-1] == "test_alpha.py::test_alpha_one"
