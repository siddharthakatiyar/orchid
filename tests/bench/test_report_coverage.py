from copy import deepcopy

import pytest

from bench.gitutil import BenchError
from bench.report import build_report, render_markdown


def document(label):
    tasks, results = [], []
    for name in ("one", "two"):
        tasks.append(dict(task_id=name, repo="sample", base_sha="base", tip_sha="oracle",
                          test_command=["check"], hidden_test_files=["tests/check"], contract_mode="oracle"))
        results.append(dict(task_id=name, task_type="bugfix", size="S", language="python", state="DONE",
                            hidden_pass=True, hidden_tests="pass", gates_passed=True, unscoped_files=[],
                            unscoped_integrated=False, regression_rate=0, regressions=0, suite_level=False,
                            seconds=10, cost_usd=1, diff_ratio=0.5))
    return {"run": dict(label=label, engine="mock", provider="fake", contextos=False, started_at="fixture"),
            "tasks": tasks, "results": results}


def test_missing_telemetry_never_saves_a_dollar():
    a, b = document("a"), document("b")
    b["results"][0]["cost_usd"] = None
    report = build_report([a, b])
    row = report["runs"][1]["overall"]
    assert (row["cost_missing"], row["cost_usd_known"], row["cost_usd_total"]) == (1, 1, None)
    delta = report["comparison"]["deltas"]["b"]
    assert delta["matched"] == 2 and delta["cost_usd_total"] is None and not delta["full_coverage"]
    assert "1.0000 (1/2)" in render_markdown(report)
    b["results"][0]["cost_usd"] = 0
    delta = build_report([a, b])["comparison"]["deltas"]["b"]
    assert delta["cost_usd_total"] == -1 and delta["full_coverage"]


def test_missing_result_stays_in_denominator():
    a, b = document("a"), document("b")
    b["results"].pop()
    report = build_report([a, b])
    row = report["runs"][1]["overall"]
    assert row["tasks"] == 2 and row["hidden_unscored"] == row["missing_results"] == 1
    assert row["hidden_pass_rate"] == row["gates_pass_rate"] == 0.5
    delta = report["comparison"]["deltas"]["b"]
    assert delta["hidden_pass_rate"] == -0.5 and delta["seconds_mean"] is delta["cost_usd_total"] is None
    assert "MISSING" in render_markdown(report)


@pytest.mark.parametrize("field,reason", [("base_sha", "base"), ("tip_sha", "oracle"),
                                          ("hidden_test_files", "suite"), ("title", "contract")])
def test_excludes_changed_and_absent_assignments(field, reason):
    a, b = document("a"), document("b")
    a["results"][0]["cost_usd"] = 900
    b["tasks"][0][field] = ["changed"]
    b["results"].reverse()
    report = build_report([a, b])
    delta = report["comparison"]["deltas"]["b"]
    assert delta["matched_ids"] == ["two"] and delta["excluded"] == {"one": "changed " + reason}
    assert delta["cost_usd_total"] == 0 and not delta["full_coverage"]
    assert f"changed {reason}" in render_markdown(report)
    b["tasks"].pop()
    b["results"].pop(0)
    report = build_report([a, b])
    delta = report["comparison"]["deltas"]["b"]
    assert delta["matched"] == 0 and delta["excluded"]["two"] == "only in baseline"
    assert delta["cost_usd_total"] is delta["unscoped_integrated"] is None
    assert "Incomplete comparison" in render_markdown(report)


def test_missing_spec_errors_timeouts_and_duplicate():
    a, b = document("a"), document("b")
    del b["tasks"]
    b["results"][0].update(state="ERROR", timed_out=True, hidden_pass=None, gates_passed=False)
    report = build_report([a, b])
    assert report["comparison"]["deltas"]["b"]["matched"] == 0
    assert "1 errors, 1 timed out" in render_markdown(report)
    b["results"].append(deepcopy(b["results"][0]))
    with pytest.raises(BenchError, match="duplicate"):
        build_report([b])
