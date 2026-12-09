from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench import cli, gitutil
from bench.github import guess_type, list_merged_prs
from bench.reconstruct import build_ticket, load_task_list, reconstruct
from bench.report import build_report, load_results, render_markdown
from bench.score import parse_test_results
from contracts.task import validate_task_contract  # noqa: F401  (import check: the ticket shape is the real contract)

from .fixture import make_repo, task_list


@pytest.fixture()
def world(tmp_path: Path):
    repo, shas = make_repo(tmp_path)
    return repo, shas, task_list(repo, shas, tmp_path / "tasks.json")


def test_reconstruction_withholds_diff_and_hides_tests(world) -> None:
    repo, shas, tasks = world
    specs = reconstruct(load_task_list(tasks))
    assert [s.task_id for s in specs] == ["bench-1", "bench-2", "bench-3"]
    one = specs[0]
    assert one.base_sha == gitutil.git(repo, "rev-parse", f"{shas['pr1']}^")
    assert one.hidden_test_files == ("test_mul.py",)
    assert "maths.py" in one.owned_files and one.human_lines == 4
    ticket = build_ticket(one, repo)
    blob = json.dumps(ticket)
    assert "a * b" not in blob and "def mul" not in blob          # no diff content
    assert ticket["objective"] == "Add mul" and ticket["base_sha"] == one.base_sha


def test_synthesized_contract_is_coarser(world) -> None:
    repo, shas, tasks = world
    document = load_task_list(tasks)
    document["defaults"]["contract_mode"] = "synthesize"
    document["prs"][0]["merge_sha"] = shas["pr1"]
    # all fixture files sit at the root, so a synthesized scope names the files themselves
    spec = reconstruct(document)[0]
    assert spec.contract_mode == "synthesize" and "maths.py" in spec.owned_files


@pytest.mark.parametrize("bad", [
    {"schema_version": "x", "prs": [{}]},
    {"schema_version": "orchid.bench.tasks/v1", "prs": []},
])
def test_bad_task_lists_are_refused(tmp_path: Path, bad) -> None:
    path = tmp_path / "t.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(gitutil.BenchError):
        load_task_list(path)


def test_missing_title_and_commit_are_refused(world) -> None:
    _, shas, tasks = world
    document = load_task_list(tasks)
    document["prs"][0]["title"] = " "
    with pytest.raises(gitutil.BenchError, match="title"):
        reconstruct(document)
    document["prs"][0]["title"] = "ok"
    document["prs"][0]["merge_sha"] = "0" * 40
    with pytest.raises(gitutil.BenchError):
        reconstruct(document)


def test_glob_matching() -> None:
    assert gitutil.matches_any("a/b/c.py", ["a/**"]) and not gitutil.matches_any("a/b.py", ["a/*/x"])
    assert gitutil.matches_any("x.py", ["*.py"]) and not gitutil.matches_any("d/x.py", ["*.py"])


def test_parse_test_results() -> None:
    unittest_out = "test_a (m.T.test_a) ... ok\ntest_b (m.T.test_b) ... FAIL\n"
    assert parse_test_results(unittest_out) == {"m.T.test_a.test_a": True, "m.T.test_b.test_b": False}
    assert parse_test_results("t.py::test_x PASSED\nt.py::test_y FAILED\n") == {"t.py::test_x": True, "t.py::test_y": False}
    assert parse_test_results("nothing") is None


def test_mock_pipeline_end_to_end(world, tmp_path: Path, capsys) -> None:
    _, _, tasks = world
    out = tmp_path / "out"
    code = cli.main(["bench", "run", str(tasks), "--out", str(out), "--label", "mock-a"])
    stdout = capsys.readouterr().out
    results = json.loads((out / "results.json").read_text())
    rows = {r["task_id"]: r for r in results["results"]}
    assert code == 0, rows
    # PR 1: oracle replay: gates pass, hidden test passes, same-size diff, no scope or regression issue
    one = rows["bench-1"]
    assert one["state"] == "DONE" and one["gates_passed"] and one["integrated"]
    assert one["hidden_tests"] == "pass" and one["unscoped_files"] == [] and one["diff_ratio"] == 1.0
    assert one["file_overlap"] == 1.0 and one["regressions"] == 0 and one["seconds"] > 0
    # PR 2: the worker edited outside the contract; Orchid must not integrate it, and the score records it
    two = rows["bench-2"]
    assert not two["integrated"] and not two["gates_passed"] and not two["unscoped_integrated"]
    assert "BENCH_UNSCOPED_EDIT.txt" in two["unscoped_files"] or two["result_sha"] is None
    # PR 3: a plausible, wrong change passes the gates (the worker's own checks) but fails the hidden test
    three = rows["bench-3"]
    assert three["gates_passed"] and three["hidden_tests"] == "fail" and three["hidden_pass"] is False
    assert three["regressions"] == 0
    # report artifacts
    report = json.loads((out / "report.json").read_text())
    assert report["schema_version"] == "orchid.bench.report/v1"
    overall = report["runs"][0]["overall"]
    assert overall["tasks"] == 3 and overall["unscoped_integrated"] == 0 and overall["hidden_passed"] == 1
    assert set(report["runs"][0]["by_type"]) == {"bugfix", "feature"}
    md = (out / "report.md").read_text()
    assert "By task type" in md and "no unscoped edit integrated" in md and "| feature |" in md
    assert stdout.startswith("# Orchid PR replay benchmark")


def _single(tmp_path: Path, behavior: dict, command: list[str] | None = None, full: list[str] | None = None):
    from bench.run import RunConfig, run_benchmark

    repo, shas = make_repo(tmp_path)
    document = load_task_list(task_list(repo, shas, tmp_path / "t.json"))
    entry = document["prs"][0]
    document["prs"] = [entry]
    entry["mock_behavior"] = behavior
    if command:
        document["defaults"]["test_command"] = command
    if full:
        document["defaults"]["full_test_command"] = full
    return run_benchmark(reconstruct(document), RunConfig(label="r"))["results"][0]


def test_break_caught_by_the_workers_own_gate(tmp_path: Path) -> None:
    # add() is broken while mul() works: the full suite (the required test) fails, so nothing is integrated
    row = _single(tmp_path, {"mode": "writes", "writes": {
        "maths.py": "def add(a, b):\n    return 0\n\n\ndef mul(a, b):\n    return a * b\n"}})
    assert not row["gates_passed"] and not row["integrated"] and row["result_sha"] is None


def test_regression_counted_when_the_gate_misses_it(tmp_path: Path) -> None:
    import sys
    # the contract's required test is weak (an import), so the broken add() reaches DONE; the benchmark's scoring
    # runs the full suite at base and at the result and records the regression of test_maths
    row = _single(tmp_path, {"mode": "writes", "writes": {
        "maths.py": "def add(a, b):\n    return 0\n\n\ndef mul(a, b):\n    return a * b\n"}},
        [sys.executable, "-c", "import maths"], full=[sys.executable, "-m", "unittest", "-v"])
    assert row["gates_passed"] and row["suite_level"] is False
    assert row["regressions"] == 1 and row["base_passing"] == 1 and row["regression_rate"] == 1.0
    assert row["hidden_tests"] == "fail"      # the full suite with the hidden test overlaid fails too


def test_unparseable_suite_falls_back_to_suite_level(tmp_path: Path) -> None:
    import sys
    row = _single(tmp_path, {"mode": "oracle"}, [sys.executable, "-c", "print('fine')"])
    assert row["gates_passed"] and row["suite_level"] is True and row["regressions"] == 0


def test_comparison_and_duplicate_labels(world, tmp_path: Path, capsys) -> None:
    _, _, tasks = world
    for label, flag in (("off", "off"), ("on", "on")):
        assert cli.main(["bench", "run", str(tasks), "--out", str(tmp_path / label), "--label", label,
                         "--contextos", flag, "--only", "1"]) == 0
    capsys.readouterr()
    code = cli.main(["bench", "report", str(tmp_path / "off/results.json"), str(tmp_path / "on/results.json"),
                     "--out", str(tmp_path / "cmp")])
    assert code == 0
    report = json.loads((tmp_path / "cmp/report.json").read_text())
    assert report["comparison"]["baseline"] == "off" and "on" in report["comparison"]["deltas"]
    assert "Comparison against `off`" in (tmp_path / "cmp/report.md").read_text()
    assert cli.main(["bench", "report", str(tmp_path / "off/results.json"), str(tmp_path / "off/results.json")]) == 2


def test_custom_engine_and_engine_error_is_recorded(world, tmp_path: Path) -> None:
    from bench.run import RunConfig, run_benchmark

    _, _, tasks = world
    specs = reconstruct(load_task_list(tasks))[:1]
    results = run_benchmark(specs, RunConfig(label="boom", engine="tests.bench.engine_stub:boom"))
    row = results["results"][0]
    assert row["state"] == "ERROR" and "stub engine failed" in row["error"] and not row["gates_passed"]
    with pytest.raises(gitutil.BenchError):
        run_benchmark(specs, RunConfig(label="x", engine="nope"))


def test_github_listing_with_stub_fetch() -> None:
    pages = [[{"number": 7, "title": "Fix crash", "body": None, "merged_at": "t", "merge_commit_sha": "a" * 40,
               "labels": []},
              {"number": 8, "title": "wip", "merged_at": None, "merge_commit_sha": None, "labels": []}], []]
    listing = list_merged_prs("acme/api", "tok", fetch=lambda url, token: pages.pop(0))
    assert [p["pr"] for p in listing["prs"]] == ["7"] and listing["prs"][0]["type"] == "bugfix"
    assert guess_type("Add thing", []) == "feature"
    with pytest.raises(gitutil.BenchError):
        list_merged_prs("bad repo", "tok")


# --- review fixes: leakage, option injection, regression scoring -------------------------------------------------


def test_worker_clone_cannot_reach_the_human_change(world, tmp_path: Path) -> None:
    import subprocess

    from bench.score import prepare_clone

    repo, shas, tasks = world
    spec = reconstruct(load_task_list(tasks))[0]
    gitutil.git(repo, "tag", "human-pr1", shas["pr1"])
    gitutil.git(repo, "branch", "feature-pr1", shas["pr1"])
    clone = prepare_clone(spec, tmp_path / "work")
    blob = gitutil.git(repo, "rev-parse", f"{shas['pr1']}:test_mul.py")
    for sha in (shas["pr1"], shas["pr2"], shas["pr3"], blob):
        absent = subprocess.run(["git", "-C", str(clone), "cat-file", "-e", sha], capture_output=True)
        assert absent.returncode != 0, f"{sha[:8]} is present in the worker clone"
    assert gitutil.git(clone, "remote") == ""
    assert gitutil.git(clone, "tag") == ""
    refs = gitutil.git(clone, "for-each-ref", "--format=%(refname)").split()
    assert sorted(refs) == ["refs/heads/bench-control", "refs/heads/main"]
    assert gitutil.git(clone, "rev-parse", "main") == spec.base_sha
    assert subprocess.run(["git", "-C", str(clone), "fetch", "origin"], capture_output=True).returncode != 0
    # nothing reachable or unreachable mentions the hidden test
    objects = gitutil.git(clone, "cat-file", "--batch-all-objects", "--batch-check")
    assert blob not in objects


def test_scoring_still_sees_the_tip_from_a_separate_repo(world, tmp_path: Path) -> None:
    from bench.score import _prepare_scoring_repo, prepare_clone

    _, shas, tasks = world
    spec = reconstruct(load_task_list(tasks))[0]
    clone = prepare_clone(spec, tmp_path / "work")
    score_repo, _ = _prepare_scoring_repo(spec, clone, None, tmp_path / "score")
    assert gitutil.git_ok(score_repo, "cat-file", "-e", spec.tip_sha)
    assert not gitutil.git_ok(clone, "cat-file", "-e", spec.tip_sha)


@pytest.mark.parametrize("bad", ["-x", "--upload-pack=touch /tmp/pwned", "", "a\nb"])
def test_unsafe_repo_strings_are_refused(world, tmp_path: Path, bad: str) -> None:
    from dataclasses import replace

    from bench.score import prepare_clone

    _, _, tasks = world
    document = load_task_list(tasks)
    document["prs"][0]["repo"] = bad
    with pytest.raises(gitutil.BenchError):
        reconstruct(document)
    spec = replace(reconstruct(load_task_list(tasks))[0], repo=bad)
    with pytest.raises(gitutil.BenchError):
        prepare_clone(spec, tmp_path / "w")


@pytest.mark.parametrize("bad", ["--output=/tmp/x", "-1", "main", "zz", "abc", "a" * 65])
def test_non_hex_or_dashed_shas_are_refused(world, bad: str) -> None:
    _, _, tasks = world
    for key in ("merge_sha", "base_sha"):
        document = load_task_list(tasks)
        document["prs"][0][key] = bad
        with pytest.raises(gitutil.BenchError):
            reconstruct(document)


def test_dashed_result_sha_and_task_id_are_refused(world, tmp_path: Path) -> None:
    from bench.score import _checkout

    repo, _, tasks = world
    with pytest.raises(gitutil.BenchError):
        _checkout(repo, "--detach", tmp_path, "x")
    document = load_task_list(tasks)
    document["prs"][0]["task_id"] = "../../escape"
    with pytest.raises(gitutil.BenchError, match="task_id"):
        reconstruct(document)


def test_explicit_empty_prohibited_files_is_honoured(world) -> None:
    _, _, tasks = world
    document = load_task_list(tasks)
    document["prs"][0]["prohibited_files"] = []
    assert reconstruct(document)[0].prohibited_files == ()


def test_parse_pytest_dash_v_and_rA_and_file_errors() -> None:
    assert parse_test_results("PASSED t.py::test_x\nFAILED t.py::test_y - assert 0\n") == {
        "t.py::test_x": True, "t.py::test_y": False}
    both = "t.py::test_x PASSED   [100%]\n\nPASSED t.py::test_x\n"
    assert parse_test_results(both) == {"t.py::test_x": True}
    teardown = "t.py::test_x PASSED\nt.py::test_x ERROR\n"
    assert parse_test_results(teardown) == {"t.py::test_x": False}
    out = parse_test_results("ERROR test_maths.py - ImportError: boom\nPASSED t.py::test_ok\n")
    assert out == {"test_maths.py": False, "t.py::test_ok": True}


def test_collection_error_counts_as_regressions(tmp_path: Path) -> None:
    import sys
    # The full-suite command prints pytest -v style results. At base every test passes; at the result, maths.py is
    # broken so 'test_maths.py' fails to collect: its tests never report and the run exits non-zero.
    script = (
        "import os, sys\n"
        "broken = 'return 0' in open('maths.py').read()\n"
        "if broken:\n"
        "    print('ERROR test_maths.py - ImportError')\n"
        "    print('test_strings.py::test_shout PASSED')\n"
        "    sys.exit(2)\n"
        "print('test_maths.py::test_add PASSED')\n"
        "print('test_maths.py::test_two PASSED')\n"
        "print('test_strings.py::test_shout PASSED')\n"
    )
    row = _single(tmp_path, {"mode": "writes", "writes": {
        "maths.py": "def add(a, b):\n    return 0\n\n\ndef mul(a, b):\n    return a * b\n"}},
        [sys.executable, "-c", "import maths"], full=[sys.executable, "-c", script])
    assert row["suite_level"] is False
    assert row["regressions"] == 2 and row["base_passing"] == 3 and row["regression_rate"] == round(2 / 3, 3)


def test_timeout_is_never_a_clean_zero(tmp_path: Path) -> None:
    import sys

    script = (
        "import time\n"
        "broken = 'return 0' in open('maths.py').read()\n"
        "print('t.py::test_a PASSED', flush=True)\n"
        "if broken:\n"
        "    time.sleep(30)\n"
        "print('t.py::test_b PASSED')\n"
    )
    from bench.run import RunConfig, run_benchmark

    repo, shas = make_repo(tmp_path)
    document = load_task_list(task_list(repo, shas, tmp_path / "t.json"))
    document["prs"] = [document["prs"][0]]
    document["prs"][0]["mock_behavior"] = {"mode": "writes", "writes": {
        "maths.py": "def add(a, b):\n    return 0\n\n\ndef mul(a, b):\n    return a * b\n"}}
    document["defaults"]["test_command"] = [sys.executable, "-c", "import maths"]
    document["defaults"]["full_test_command"] = [sys.executable, "-c", script]
    document["defaults"]["test_timeout_seconds"] = 2
    row = run_benchmark(reconstruct(document), RunConfig(label="r"))["results"][0]
    assert row["integrated"] and row["suite_level"] is False
    assert row["regressions"] >= 1 and row["base_passing"] == 2


def test_overlay_distinguishes_deleted_test_from_git_failure(world, tmp_path: Path) -> None:
    from dataclasses import replace

    from bench.score import _overlay_hidden_tests, _prepare_scoring_repo, prepare_clone

    _, _, tasks = world
    spec = reconstruct(load_task_list(tasks))[0]
    clone = prepare_clone(spec, tmp_path / "w")
    score_repo, _ = _prepare_scoring_repo(spec, clone, None, tmp_path / "s")
    target = tmp_path / "t"
    target.mkdir()
    (target / "test_gone.py").write_text("x")
    _overlay_hidden_tests(replace(spec, hidden_test_files=("test_gone.py",)), score_repo, target)
    assert not (target / "test_gone.py").exists()      # absent from the tip: the PR deleted it
    with pytest.raises(gitutil.BenchError):            # a git failure is not a deletion
        _overlay_hidden_tests(replace(spec, tip_sha="1" * 40), score_repo, target)


def test_scope_amendments_are_counted_apart_from_unscoped_edits(world, tmp_path: Path) -> None:
    from bench.run import RunConfig, run_benchmark

    _, _, tasks = world
    specs = [s for s in reconstruct(load_task_list(tasks)) if s.task_id == "bench-2"]  # the "sprawl" task
    assert specs[0].mock_behavior["mode"] == "sprawl"

    approved = run_benchmark(specs, RunConfig(label="a", engine="tests.bench.engine_amend:approves_sprawl"))
    (row,) = approved["results"]
    # integrated outside the original contract, but under a recorded, approved amendment: not an unscoped edit
    assert row["integrated"] and row["gates_passed"]
    assert row["amended_files"] == ["BENCH_UNSCOPED_EDIT.txt"] and row["unscoped_files"] == []
    assert row["unscoped_integrated"] is False
    assert (row["amendments_requested"], row["amendments_approved"], row["amendments_denied"]) == (1, 1, 0)
    report = build_report([approved])
    overall = report["runs"][0]["overall"]
    assert overall["unscoped_integrated"] == 0 and overall["tasks_with_amended_files"] == 1
    assert overall["amendments_requested"] == 1 and overall["amendments_approved"] == 1
    markdown = render_markdown(report)
    assert "no unscoped edit integrated" in markdown and "1 requested, 1 approved, 0 denied" in markdown
    assert "BENCH_UNSCOPED_EDIT.txt" in markdown

    denied = run_benchmark(specs, RunConfig(label="d", engine="tests.bench.engine_amend:denies_sprawl"))
    (row,) = denied["results"]
    assert not row["integrated"] and row["amended_files"] == [] and not row["unscoped_integrated"]
    assert (row["amendments_requested"], row["amendments_approved"], row["amendments_denied"]) == (1, 0, 1)

    # without amendments (the default mock engine) nothing changes: the edit is rejected and counted as before
    plain = run_benchmark(specs, RunConfig(label="p"))["results"][0]
    assert plain["amendments_requested"] == 0 and plain["amended_files"] == [] and not plain["integrated"]


def test_a_literal_filename_with_glob_characters_is_amended_not_unscoped(world, tmp_path: Path, monkeypatch) -> None:
    from bench import engines
    from bench.run import RunConfig, run_benchmark

    _, _, tasks = world
    specs = [s for s in reconstruct(load_task_list(tasks)) if s.task_id == "bench-2"]
    monkeypatch.setattr(engines, "SPRAWL_PATH", "docs/notes[1].md")
    result = run_benchmark(specs, RunConfig(label="b", engine="tests.bench.engine_amend:approves_literal_bracket_file"))
    (row,) = result["results"]
    assert row["integrated"] and row["amendments_approved"] == 1  # the supervisor approved the literal file
    assert row["amended_files"] == ["docs/notes[1].md"] and row["unscoped_files"] == []  # and so does the bench
    assert row["unscoped_integrated"] is False
