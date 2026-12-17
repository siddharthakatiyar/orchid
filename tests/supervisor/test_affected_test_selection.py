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
from supervisor.test_selection import (
    is_config_or_build_file,
    is_test_file,
    narrow_pytest_command,
    resolve_pytest_selector,
    split_pytest_command,
)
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
        import json, os, sys, time
        with open({str(log_path)!r}, "a", encoding="utf-8") as log:
            log.write(json.dumps(sys.argv[1:]) + "\\n")
        with open({str(tmp_path / f'{name}.cwd')!r}, "a", encoding="utf-8") as cwd_log:
            cwd_log.write(os.getcwd() + "\\n")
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


# --- 6. Review-finding regression tests (Findings 1, 2, 3, 4, 8, 9) --------------------------------------


def test_finding1_pytest_rewrite_rejects_ambiguous_options_and_separates_selectors(tmp_path: Path) -> None:
    policy = parse_policy(_base_policy(["pytest -q"]))

    # Bare --cov (takes optional nargs="?" value) followed by src and tests/ MUST NOT be rewritten into
    # `pytest -q --cov tests/test_a.py tests/test_b.py` (which would eat tests/test_a.py as --cov's arg).
    assert split_pytest_command(["pytest", "-q", "--cov", "src", "tests/"]) is None
    assert (
        narrow_pytest_command(
            ["pytest", "-q", "--cov", "src", "tests/"],
            ["tests/test_a.py", "tests/test_b.py"],
            worktree=tmp_path,
            policy=policy,
        )
        is None
    )

    # Unrecognised long option without =value must also fall back to full.
    assert split_pytest_command(["pytest", "-q", "--mystery-opt", "val", "tests/"]) is None

    # Unrecognised short option must fall back to full.
    assert split_pytest_command(["pytest", "-q", "-z", "val", "tests/"]) is None

    # -l (--showlocals) is a bare flag, NOT value-taking, so tests/ remains a positional scope.
    split_l = split_pytest_command(["pytest", "-q", "-l", "tests/"])
    assert split_l == (["pytest", "-q", "-l"], ["tests/"])

    # --opt=value form is unambiguous and selectors MUST follow `--` so no option can consume them.
    narrowed = narrow_pytest_command(
        ["pytest", "-q", "--cov=src", "tests/"],
        ["tests/test_a.py", "tests/test_b.py"],
        worktree=tmp_path,
        policy=policy,
    )
    assert narrowed is not None
    argv, used, _ = narrowed
    assert argv == ("pytest", "-q", "--cov=src", "--", "tests/test_a.py", "tests/test_b.py")
    assert used == ("tests/test_a.py", "tests/test_b.py")


def test_finding2_missing_changes_or_unlisted_non_test_file_falls_back_to_full(tmp_path, monkeypatch) -> None:
    # Case A: missing `changes` key entirely.
    fixture_a, runs_a = _multi_test_fixture(tmp_path / "missing_changes")
    payload_missing_changes = _impact_ok([{"file": "test_alpha.py", "symbol": "test_alpha_one"}])
    del payload_missing_changes["changes"]
    cli_a, _, _ = _fake_contextos(tmp_path / "missing_changes", impact_response=payload_missing_changes)
    ctx_a = _ctx(fixture_a, tmp_path / "missing_changes", monkeypatch)
    cmd_a = shlex.join(fixture_a.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_a,
        PROJECT,
        _base_policy(
            [cmd_a],
            context_provider={"enabled": True, "binary": str(cli_a), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    assert _build(ctx_a, fixture_a).run(fixture_a.ticket).state == "DONE"
    verif_a = _verification_json(fixture_a, ctx_a.store)
    assert verif_a["test_selection"]["mode"] == "full"
    assert verif_a["test_selection"]["reason"] == "impact_partial_or_unknown"
    assert verif_a["test_selection"]["impact"]["code"] == "unindexed_changed_file"
    assert len(_stage_runs(_read_run_log(runs_a), ctx_a.store, fixture_a.ticket["task_id"])["implement"]) == 4

    # Case B: `changes` present, but changed non-test file `alpha.py` is absent from `changes`.
    fixture_b, runs_b = _multi_test_fixture(tmp_path / "absent_file")
    payload_absent = _impact_ok(
        [{"file": "test_alpha.py", "symbol": "test_alpha_one"}],
        changes=[{"file": "beta.py", "refs": ["v1:beta.py:1-5"]}],
    )
    cli_b, _, _ = _fake_contextos(tmp_path / "absent_file", impact_response=payload_absent)
    ctx_b = _ctx(fixture_b, tmp_path / "absent_file", monkeypatch)
    cmd_b = shlex.join(fixture_b.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_b,
        PROJECT,
        _base_policy(
            [cmd_b],
            context_provider={"enabled": True, "binary": str(cli_b), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    assert _build(ctx_b, fixture_b).run(fixture_b.ticket).state == "DONE"
    verif_b = _verification_json(fixture_b, ctx_b.store)
    assert verif_b["test_selection"]["mode"] == "full"
    assert verif_b["test_selection"]["reason"] == "impact_partial_or_unknown"
    assert verif_b["test_selection"]["impact"]["code"] == "unindexed_changed_file"
    assert len(_stage_runs(_read_run_log(runs_b), ctx_b.store, fixture_b.ticket["task_id"])["implement"]) == 4

    # Case C: changed non-test file `alpha.py` IS in `changes` with non-empty refs, while newly added
    # test file `test_new.py` is absent from `changes` -> affected mode succeeds and runs both tests.
    fixture_c, runs_c = _multi_test_fixture(
        tmp_path / "new_test_ok",
        change_files={
            "alpha.py": "def add(a: int, b: int) -> int:\n    return int(a) + int(b)\n",
            "test_new.py": "def test_new_case():\n    assert True\n",
        },
    )
    payload_c = _impact_ok(
        [{"file": "test_alpha.py", "symbol": "test_alpha_one"}],
        changed_files=["alpha.py"],
    )
    cli_c, _, _ = _fake_contextos(tmp_path / "new_test_ok", impact_response=payload_c)
    ctx_c = _ctx(fixture_c, tmp_path / "new_test_ok", monkeypatch)
    cmd_c = shlex.join(fixture_c.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_c,
        PROJECT,
        _base_policy(
            [cmd_c],
            context_provider={"enabled": True, "binary": str(cli_c), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    assert _build(ctx_c, fixture_c).run(fixture_c.ticket).state == "DONE"
    verif_c = _verification_json(fixture_c, ctx_c.store)
    assert verif_c["test_selection"]["mode"] == "affected"
    assert set(verif_c["test_selection"]["affected_tests"]) == {"test_alpha.py::test_alpha_one", "test_new.py"}


def test_finding3_rename_exposes_old_path_to_test_selection(tmp_path, monkeypatch) -> None:
    fixture, runs_log = _multi_test_fixture(tmp_path)
    repo = fixture.repo
    (repo / "pytest.ini").write_text("[pytest]\naddopts = -q\n", encoding="utf-8")
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", "pytest.ini")
    _git(repo, "commit", "-m", "Add pytest.ini")
    fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "fixture-control")

    # Pure git mv of pytest.ini -> notes.txt: without --no-renames, `git diff --name-only` only reports
    # `notes.txt` and hides the removed `pytest.ini` config file!
    task_id = fixture.ticket["task_id"]
    fixture.ticket["owned_files"] = sorted(set(fixture.ticket["owned_files"]) | {"pytest.ini", "notes.txt"})
    fixture.worker_plan["writes"] = {}
    fixture.worker_plan["commands"] = [
        {"command": ["git", "mv", "pytest.ini", "notes.txt"]},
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

    cli, cli_log, _ = _fake_contextos(
        tmp_path,
        impact_response=_impact_ok([{"file": "test_alpha.py", "symbol": "test_alpha_one"}], changed_files=["notes.txt"]),
    )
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
    verif = _verification_json(fixture, ctx.store)
    sel = verif["test_selection"]
    assert sel["mode"] == "full"
    assert sel["reason"] == "config_or_build_changed"
    assert "pytest.ini" in sel["config_trigger_files"]
    assert "pytest.ini" in sel["changed_files"] and "notes.txt" in sel["changed_files"]


def test_finding4_pytest_python_files_config_and_tests_dir_and_pytest_toml(tmp_path, monkeypatch) -> None:
    assert is_config_or_build_file("pytest.toml")
    assert is_config_or_build_file(".pytest.toml")

    # Project configures custom python_files in pytest.toml.
    fixture, runs_log = _multi_test_fixture(tmp_path / "custom_cfg")
    repo = fixture.repo
    (repo / "pytest.toml").write_text('[pytest]\npython_files = ["check_*.py", "test_*.py"]\n', encoding="utf-8")
    (repo / "check_alpha.py").write_text(
        textwrap.dedent(
            f"""\
            import json
            from pathlib import Path
            from alpha import add

            def test_check_alpha():
                with Path({str(runs_log)!r}).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{"test": "test_check_alpha", "cwd": str(Path.cwd())}}) + "\\n")
                assert add(1, 2) == 3
            """
        ),
        encoding="utf-8",
    )
    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "add", "pytest.toml", "check_alpha.py")
    _git(repo, "commit", "-m", "Add pytest.toml with custom python_files")
    fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "fixture-control")

    impact = _impact_ok([{"file": "check_alpha.py", "symbol": "test_check_alpha"}], changed_files=["alpha.py"])
    cli, _, _ = _fake_contextos(tmp_path / "custom_cfg", impact_response=impact)
    ctx = _ctx(fixture, tmp_path / "custom_cfg", monkeypatch)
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
    verif = _verification_json(fixture, ctx.store)
    assert verif["test_selection"]["mode"] == "affected"
    assert verif["test_selection"]["affected_tests"] == ["check_alpha.py::test_check_alpha"]
    by_role = _stage_runs(_read_run_log(runs_log), ctx.store, fixture.ticket["task_id"])
    assert by_role["implement"] == ["test_check_alpha"]

    # Without python_files config, only pytest default test_* / *_test modules are treated as test files;
    # helper modules under tests/ (e.g. tests/helpers.py, tests/factories/x.py) are NOT exempted as test files.
    assert is_test_file("tests/test_alpha.py")
    assert is_test_file("tests/alpha_test.py")
    assert not is_test_file("tests/helpers.py")
    assert not is_test_file("tests/factories/x.py")
    assert not is_test_file("tests/conftest.py")
    assert not is_test_file("tests/__init__.py")
    assert not is_test_file("src/alpha.py")


def test_finding8_recovered_plan_rechecked_against_policy_and_malformed_payload_recovers(tmp_path, monkeypatch) -> None:
    import hashlib

    # Part A: Malformed persisted payload (missing required keys -> KeyError in from_dict) falls back cleanly.
    fixture_a, _ = _multi_test_fixture(tmp_path / "malformed")
    impact = _impact_ok([{"file": "test_alpha.py", "symbol": "test_alpha_one"}], changed_files=["alpha.py"])
    cli_a, _, _ = _fake_contextos(tmp_path / "malformed", impact_response=impact)
    ctx_a = _ctx(fixture_a, tmp_path / "malformed", monkeypatch)
    cmd_a = shlex.join(fixture_a.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_a,
        PROJECT,
        _base_policy(
            [cmd_a],
            context_provider={"enabled": True, "binary": str(cli_a), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    sup_a = _build(ctx_a, fixture_a)
    sup_a._create_or_load(fixture_a.ticket)
    tid_a = fixture_a.ticket["task_id"]
    sha_a = fixture_a.ticket["base_sha"]
    bad_payload = {"broken": True}
    bad_digest = hashlib.sha256(json.dumps(bad_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    ctx_a.store.record_artifact(
        artifact_id=f"test-selection-{tid_a}-candidate-{sha_a}",
        task_id=tid_a,
        kind="test_selection",
        stage="candidate",
        git_sha=sha_a,
        sha256=bad_digest,
        payload=bad_payload,
    )
    # Must NOT raise KeyError or ValidationError; recomputes and runs tests cleanly.
    wt_a = fixture_a.repo
    _git(wt_a, "checkout", fixture_a.ticket["default_branch"])
    res_a = sup_a.verifier.run_required_tests(
        fixture_a.ticket,
        stage="candidate",
        candidate_sha=sha_a,
        worktree=wt_a,
        cancellation=CancellationToken(),
        changed_files=("alpha.py",),
    )
    assert len(res_a) == 1 and res_a[0]["status"] == "succeeded"

    # Part B: Recorded plan contains a command no longer allowed by updated policy -> recomputed cleanly.
    fixture_b, _ = _multi_test_fixture(tmp_path / "policy_changed")
    cli_b, cli_log_b, _ = _fake_contextos(tmp_path / "policy_changed", impact_response=impact)
    ctx_b = _ctx(fixture_b, tmp_path / "policy_changed", monkeypatch)
    cmd_b = shlex.join(fixture_b.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_b,
        PROJECT,
        _base_policy(
            [cmd_b],
            context_provider={"enabled": True, "binary": str(cli_b), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    sup_b = _build(ctx_b, fixture_b)
    sup_b._create_or_load(fixture_b.ticket)
    tid_b = fixture_b.ticket["task_id"]
    sha_b = fixture_b.ticket["base_sha"]
    # Seed a persisted plan whose command includes a disallowed option (-p evilplugin).
    stale_plan = {
        "stage": "candidate",
        "candidate_sha": sha_b,
        "requested_mode": "affected",
        "mode": "affected",
        "reason": "affected_selected",
        "detail": "stale",
        "changed_files": ["alpha.py"],
        "config_trigger_files": [],
        "affected_tests": ["test_alpha.py::test_alpha_one"],
        "always_run": [],
        "tests": {
            "unit": {
                "mode": "affected",
                "reason": "affected_selected",
                "selectors": ["test_alpha.py::test_alpha_one"],
                "command": [sys.executable, "-m", "pytest", "-q", "-p", "evilplugin", "--", "test_alpha.py::test_alpha_one"],
            }
        },
    }
    stale_digest = hashlib.sha256(json.dumps(stale_plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    ctx_b.store.record_artifact(
        artifact_id=f"test-selection-{tid_b}-candidate-{sha_b}",
        task_id=tid_b,
        kind="test_selection",
        stage="candidate",
        git_sha=sha_b,
        sha256=stale_digest,
        payload=stale_plan,
    )
    wt_b = fixture_b.repo
    _git(wt_b, "checkout", fixture_b.ticket["default_branch"])
    res_b = sup_b.verifier.run_required_tests(
        fixture_b.ticket,
        stage="candidate",
        candidate_sha=sha_b,
        worktree=wt_b,
        cancellation=CancellationToken(),
        changed_files=("alpha.py",),
    )
    assert len(res_b) == 1 and res_b[0]["status"] == "succeeded"
    assert "evilplugin" not in res_b[0]["command"]
    # Confirm recomputation called impact!
    impact_calls_b = [json.loads(l) for l in cli_log_b.read_text().splitlines() if json.loads(l)[:1] == ["impact"]]
    assert len(impact_calls_b) == 1


def test_finding9_contextos_impact_runs_from_neutral_cwd_not_worktree(tmp_path, monkeypatch) -> None:
    fixture, _ = _multi_test_fixture(tmp_path)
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
    assert _build(ctx, fixture).run(fixture.ticket).state == "DONE"
    tid = fixture.ticket["task_id"]
    worktrees = [Path(w["path"]).resolve() for w in ctx.store.list_worktrees(tid)]
    calls = [json.loads(line) for line in cli_log.read_text().splitlines()]
    cwds = [Path(line).resolve() for line in (tmp_path / "fake-contextos.cwd").read_text().splitlines()]
    impact_cwds = [cwd for call, cwd in zip(calls, cwds) if call[:1] == ["impact"]]
    assert len(impact_cwds) == 1
    for wt in worktrees:
        assert impact_cwds[0] != wt and wt not in impact_cwds[0].parents


# --- 7. Second-review regression tests (MEDIUM 1, MEDIUM 2, MEDIUM 3) ------------------------------------


def test_medium1_submodule_bump_hidden_by_ignore_all_forces_full_suite(tmp_path, monkeypatch) -> None:
    assert is_config_or_build_file(".gitmodules")

    fixture, runs_log = _multi_test_fixture(tmp_path)
    repo = fixture.repo

    inner = tmp_path / "inner_sub"
    inner.mkdir()
    _git(inner, "init", "-q", "-b", "main")
    _git(inner, "config", "user.name", "Test")
    _git(inner, "config", "user.email", "test@example.invalid")
    (inner / "lib.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(inner, "add", "lib.py")
    _git(inner, "commit", "-q", "-m", "init submodule")

    _git(repo, "checkout", fixture.ticket["default_branch"])
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "vendor/sub")
    # Hide submodule changes via .gitmodules, .git/config, and global diff.ignoreSubmodules.
    for scope in ((), ("-f", ".gitmodules")):
        _git(repo, "config", *scope, "submodule.vendor/sub.ignore", "all")
    _git(repo, "config", "diff.ignoreSubmodules", "all")
    _git(repo, "add", ".gitmodules", "vendor/sub")
    _git(repo, "commit", "-q", "-m", "Add ignored submodule")
    base_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "fixture-control")

    # Advance the submodule to a newer commit and build a candidate commit touching alpha.py + vendor/sub.
    (inner / "lib.py").write_text("VALUE = 2\n", encoding="utf-8")
    _git(inner, "add", "lib.py")
    _git(inner, "commit", "-q", "-m", "bump submodule")
    newer_sub_sha = _git(inner, "rev-parse", "HEAD")

    task_id = fixture.ticket["task_id"]
    exec_id = "exec-medium1"
    fixture.ticket["base_sha"] = base_sha
    fixture.ticket["owned_files"] = sorted(set(fixture.ticket["owned_files"]) | {"alpha.py", "vendor/sub"})

    _git(repo, "checkout", "-q", "-b", "candidate-medium1", base_sha)
    (repo / "alpha.py").write_text("def add(a: int, b: int) -> int:\n    return int(a) + int(b)\n", encoding="utf-8")
    _git(repo, "add", "alpha.py")
    _git(repo, "update-index", "--cacheinfo", f"160000,{newer_sub_sha},vendor/sub")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        fixture.ticket["required_commit"]["message_subject"],
        "-m",
        f"Orchid-Task: {task_id}\nOrchid-Execution: {exec_id}",
    )
    candidate_sha = _git(repo, "rev-parse", "HEAD")

    # Confirm the fixture truly hides vendor/sub from a plain `git diff --no-renames --name-only`.
    plain_diff = _git(repo, "diff", "--no-renames", "--name-only", base_sha, candidate_sha).splitlines()
    assert plain_diff == ["alpha.py"]

    # Even if ContextOS would return an affected test for alpha.py (and even if vendor/sub had refs),
    # a gitlink/submodule change MUST force the full suite without relying on affected selection.
    impact = _impact_ok(
        [{"file": "test_alpha.py", "symbol": "test_alpha_one"}],
        changed_files=["alpha.py", "vendor/sub"],
    )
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
    sup._create_or_load(fixture.ticket)
    from contracts import WorkerOutput

    worker_output = WorkerOutput(
        execution_id=exec_id,
        task_id=task_id,
        role="implement",
        status="completed",
        input_sha=base_sha,
        head_sha=candidate_sha,
        commit_shas=(candidate_sha,),
        # Report order is incidental. Scope and test selection still use the exact Git diff.
        files_changed=("vendor/sub", "alpha.py"),
        summary="bump submodule and update alpha",
    )
    result = sup.verifier.verify_candidate(
        fixture.ticket,
        execution_id=exec_id,
        worktree=repo,
        worker_output=worker_output,
        cancellation=CancellationToken(),
    )
    assert result.passed is True
    assert result.changed_files == ("alpha.py", "vendor/sub")
    sel = result.test_selection
    assert sel is not None
    assert sel["mode"] == "full"
    assert sel["reason"] == "submodule_or_gitlink_changed"
    assert sel["changed_files"] == ["alpha.py", "vendor/sub"]
    impact_calls = (
        [json.loads(line) for line in cli_log.read_text().splitlines() if json.loads(line)[:1] == ["impact"]]
        if cli_log.exists()
        else []
    )
    assert impact_calls == []
    ran_tests = sorted(entry["test"] for entry in _read_run_log(runs_log))
    assert ran_tests == ["test_alpha_one", "test_alpha_two", "test_beta_one", "test_smoke_boot"]

    # Direct `_resolve_test_selection` with `changed_files=None` must also use the hardened diff and detect gitlinks.
    assert sup.verifier.changed_files(repo, base_sha, candidate_sha) == ("alpha.py", "vendor/sub")
    assert sup.verifier.changed_gitlinks(repo, base_sha, candidate_sha) == ("vendor/sub",)
    direct_ticket = {**fixture.ticket, "task_id": f"{task_id}-direct"}
    sup._create_or_load(direct_ticket)
    direct_plan = sup.verifier._resolve_test_selection(
        direct_ticket,
        stage="candidate",
        candidate_sha=candidate_sha,
        worktree=repo,
        changed_files=None,
        policy=sup.verifier._project_policy(direct_ticket).policy,
    )
    assert direct_plan.mode == "full"
    assert direct_plan.reason == "submodule_or_gitlink_changed"
    assert direct_plan.changed_files == ("alpha.py", "vendor/sub")


def test_medium2_doctest_and_collection_widening_options_force_full_suite(tmp_path, monkeypatch) -> None:
    policy = parse_policy(_base_policy(["pytest -q"]))

    # Any doctest or collection-widening option MUST make split_pytest_command / narrow_pytest_command return None.
    for bad_cmd in (
        ["pytest", "-q", "--doctest-modules"],
        ["pytest", "-q", "--doctest-glob=*.rst"],
        ["pytest", "-q", "--doctest-glob", "*.rst"],
        ["pytest", "-q", "--doctest-ignore-import-errors"],
        ["pytest", "-q", "--doctest-continue-on-failure"],
        ["pytest", "-q", "--doctest-report=udiff"],
        ["pytest", "-q", "--collect-in-virtualenv"],
        ["pytest", "-q", "--pyargs", "pkg"],
        ["pytest", "-q", "-o", "addopts=--doctest-modules"],
        ["pytest", "-q", "--override-ini=python_files=*.py"],
    ):
        assert split_pytest_command(bad_cmd) is None, bad_cmd
        assert (
            narrow_pytest_command(bad_cmd, ["tests/test_a.py"], worktree=tmp_path, policy=policy) is None
        ), bad_cmd

    # End-to-end Case A: required test passes --doctest-modules; a broken doctest in alpha.py MUST fail SELF_TEST
    # instead of being silently dropped by narrowing to test_alpha.py::test_alpha_one.
    fixture_a, runs_a = _multi_test_fixture(
        tmp_path / "cli_doctest",
        change_files={
            "alpha.py": (
                'def add(a: int, b: int) -> int:\n'
                '    """Add two integers.\n\n'
                '    >>> add(1, 2)\n'
                '    999\n'
                '    """\n'
                '    return int(a) + int(b)\n'
            ),
        },
    )
    fixture_a.ticket["required_tests"] = [
        {
            "test_id": "unit",
            "command": [sys.executable, "-m", "pytest", "-q", "--doctest-modules"],
            "required": True,
            "timeout_seconds": 30,
        }
    ]
    impact_a = _impact_ok([{"file": "test_alpha.py", "symbol": "test_alpha_one"}], changed_files=["alpha.py"])
    cli_a, _, _ = _fake_contextos(tmp_path / "cli_doctest", impact_response=impact_a)
    ctx_a = _ctx(fixture_a, tmp_path / "cli_doctest", monkeypatch)
    cmd_a = shlex.join(fixture_a.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_a,
        PROJECT,
        _base_policy(
            [cmd_a],
            context_provider={"enabled": True, "binary": str(cli_a), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )

    outcome_a = _build(ctx_a, fixture_a).run(fixture_a.ticket)
    assert outcome_a.state == "RETRYABLE"
    verif_a = _verification_json(fixture_a, ctx_a.store)
    assert verif_a["passed"] is False
    assert verif_a["test_selection"]["mode"] == "full"
    assert verif_a["test_selection"]["reason"] == "unsupported_runner_full"
    by_role_a = _stage_runs(_read_run_log(runs_a), ctx_a.store, fixture_a.ticket["task_id"])
    assert sorted(by_role_a["implement"]) == ["test_alpha_one", "test_alpha_two", "test_beta_one", "test_smoke_boot"]

    # End-to-end Case B: pyproject.toml sets addopts = "--doctest-modules" while command is plain `pytest -q`.
    fixture_b, runs_b = _multi_test_fixture(tmp_path / "cfg_doctest")
    repo_b = fixture_b.repo
    _git(repo_b, "checkout", fixture_b.ticket["default_branch"])
    (repo_b / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n[tool.pytest.ini_options]\naddopts = "--doctest-modules"\n',
        encoding="utf-8",
    )
    _git(repo_b, "add", "pyproject.toml")
    _git(repo_b, "commit", "-m", "Enable doctest-modules in addopts")
    fixture_b.ticket["base_sha"] = _git(repo_b, "rev-parse", "HEAD")
    _git(repo_b, "checkout", "fixture-control")

    impact_b = _impact_ok([{"file": "test_alpha.py", "symbol": "test_alpha_one"}], changed_files=["alpha.py"])
    cli_b, cli_log_b, _ = _fake_contextos(tmp_path / "cfg_doctest", impact_response=impact_b)
    ctx_b = _ctx(fixture_b, tmp_path / "cfg_doctest", monkeypatch)
    cmd_b = shlex.join(fixture_b.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_b,
        PROJECT,
        _base_policy(
            [cmd_b],
            context_provider={"enabled": True, "binary": str(cli_b), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )

    assert _build(ctx_b, fixture_b).run(fixture_b.ticket).state == "DONE"
    verif_b = _verification_json(fixture_b, ctx_b.store)
    assert verif_b["test_selection"]["mode"] == "full"
    assert verif_b["test_selection"]["reason"] == "collection_widening_option"
    by_role_b = _stage_runs(_read_run_log(runs_b), ctx_b.store, fixture_b.ticket["task_id"])
    assert sorted(by_role_b["implement"]) == ["test_alpha_one", "test_alpha_two", "test_beta_one", "test_smoke_boot"]


def test_medium3_tests_dir_helpers_require_impact_refs_and_test_mapping(tmp_path, monkeypatch) -> None:
    def _setup_helper_fixture(base: Path, writes: dict[str, str]):
        fixture, runs_log = _multi_test_fixture(base)
        repo = fixture.repo
        (repo / "tests" / "factories").mkdir(parents=True)
        (repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (repo / "tests" / "helpers.py").write_text("def make_num() -> int:\n    return 2\n", encoding="utf-8")
        (repo / "tests" / "factories" / "__init__.py").write_text("", encoding="utf-8")
        (repo / "tests" / "factories" / "x.py").write_text("def make_factor() -> int:\n    return 3\n", encoding="utf-8")
        (repo / "tests" / "test_consumer.py").write_text(
            textwrap.dedent(
                f"""\
                import json
                from pathlib import Path
                from tests.helpers import make_num
                from tests.factories.x import make_factor

                def test_uses_helper():
                    with Path({str(runs_log)!r}).open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({{"test": "test_uses_helper", "cwd": str(Path.cwd())}}) + "\\n")
                    assert make_num() + make_factor() == 5
                """
            ),
            encoding="utf-8",
        )
        _git(repo, "checkout", fixture.ticket["default_branch"])
        _git(repo, "add", "tests")
        _git(repo, "commit", "-m", "Add tests helpers and consumer")
        fixture.ticket["base_sha"] = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "fixture-control")

        task_id = fixture.ticket["task_id"]
        fixture.ticket["owned_files"] = sorted(set(fixture.ticket["owned_files"]) | set(writes))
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

    # Case A: Changed helper `tests/helpers.py` has NO indexed refs in ContextOS -> MUST force full suite.
    fixture_a, runs_a = _setup_helper_fixture(
        tmp_path / "unindexed_helper",
        {"tests/helpers.py": "def make_num() -> int:\n    return 1 + 1\n"},
    )
    cli_a, _, _ = _fake_contextos(tmp_path / "unindexed_helper", impact_response=_impact_ok([], changes=[]))
    ctx_a = _ctx(fixture_a, tmp_path / "unindexed_helper", monkeypatch)
    cmd_a = shlex.join(fixture_a.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_a,
        PROJECT,
        _base_policy(
            [cmd_a],
            context_provider={"enabled": True, "binary": str(cli_a), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    assert _build(ctx_a, fixture_a).run(fixture_a.ticket).state == "DONE"
    verif_a = _verification_json(fixture_a, ctx_a.store)
    assert verif_a["test_selection"]["mode"] == "full"
    assert verif_a["test_selection"]["reason"] == "impact_partial_or_unknown"
    assert verif_a["test_selection"]["impact"]["code"] == "unindexed_changed_file"
    by_role_a = _stage_runs(_read_run_log(runs_a), ctx_a.store, fixture_a.ticket["task_id"])
    assert "test_uses_helper" in by_role_a["implement"]
    assert len(by_role_a["implement"]) == 5

    # Case B: Changed helper `tests/factories/x.py` IS indexed, AND a test file `tests/test_other.py` also changed,
    # but ContextOS impact maps to NO test files -> MUST force full suite instead of running only test_other.py.
    fixture_b, runs_b = _setup_helper_fixture(
        tmp_path / "helper_empty_mapping",
        {
            "tests/factories/x.py": "def make_factor() -> int:\n    return 1 + 2\n",
            "tests/test_other.py": "def test_other_case():\n    assert True\n",
        },
    )
    cli_b, _, _ = _fake_contextos(
        tmp_path / "helper_empty_mapping",
        impact_response=_impact_ok([], changed_files=["tests/factories/x.py"]),
    )
    ctx_b = _ctx(fixture_b, tmp_path / "helper_empty_mapping", monkeypatch)
    cmd_b = shlex.join(fixture_b.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_b,
        PROJECT,
        _base_policy(
            [cmd_b],
            context_provider={"enabled": True, "binary": str(cli_b), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    assert _build(ctx_b, fixture_b).run(fixture_b.ticket).state == "DONE"
    verif_b = _verification_json(fixture_b, ctx_b.store)
    assert verif_b["test_selection"]["mode"] == "full"
    assert verif_b["test_selection"]["reason"] == "empty_mapping"
    by_role_b = _stage_runs(_read_run_log(runs_b), ctx_b.store, fixture_b.ticket["task_id"])
    assert "test_uses_helper" in by_role_b["implement"]
    assert len(by_role_b["implement"]) == 5

    # Case C: Changed helper `tests/helpers.py` IS indexed AND impact maps it to `tests/test_consumer.py`
    # -> affected selection runs `tests/test_consumer.py::test_uses_helper` and does NOT select `tests/helpers.py`.
    fixture_c, runs_c = _setup_helper_fixture(
        tmp_path / "helper_mapped_ok",
        {"tests/helpers.py": "def make_num() -> int:\n    return 1 + 1\n"},
    )
    cli_c, _, _ = _fake_contextos(
        tmp_path / "helper_mapped_ok",
        impact_response=_impact_ok(
            [{"file": "tests/test_consumer.py", "symbol": "test_uses_helper"}],
            changed_files=["tests/helpers.py"],
        ),
    )
    ctx_c = _ctx(fixture_c, tmp_path / "helper_mapped_ok", monkeypatch)
    cmd_c = shlex.join(fixture_c.ticket["required_tests"][0]["command"])
    service.policy_set(
        ctx_c,
        PROJECT,
        _base_policy(
            [cmd_c],
            context_provider={"enabled": True, "binary": str(cli_c), "project": "p"},
            test_selection={"mode": "affected", "fallback": "full"},
        ),
    )
    assert _build(ctx_c, fixture_c).run(fixture_c.ticket).state == "DONE"
    verif_c = _verification_json(fixture_c, ctx_c.store)
    assert verif_c["test_selection"]["mode"] == "affected"
    assert verif_c["test_selection"]["affected_tests"] == ["tests/test_consumer.py::test_uses_helper"]
    by_role_c = _stage_runs(_read_run_log(runs_c), ctx_c.store, fixture_c.ticket["task_id"])
    assert by_role_c["implement"] == ["test_uses_helper"]
