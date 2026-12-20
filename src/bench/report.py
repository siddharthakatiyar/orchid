"""Aggregate results into the report (``orchid.bench.report/v1``) and render it as markdown.

Groups: per task type (the headline), plus per repo/language and size. Several results files give a comparison, one
column set per run label: that is the ContextOS on/off ablation and the provider comparison.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from . import REPORT_SCHEMA, RESULTS_SCHEMA
from .gitutil import BenchError


def load_results(path: str | Path) -> dict[str, Any]:
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BenchError(f"cannot read results {path}: {error}") from None
    if not isinstance(document, dict) or document.get("schema_version") != RESULTS_SCHEMA:
        raise BenchError(f"{path}: not a {RESULTS_SCHEMA} document")
    return document


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 3) if denominator else None


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    hidden = [r for r in rows if r["hidden_pass"] is not None]
    ratios = [r["diff_ratio"] for r in rows if r["diff_ratio"] is not None]
    reg_rates = [r["regression_rate"] for r in rows if r["regression_rate"] is not None]
    costs = [v for row in rows if type(v := row.get("cost_usd")) in (float, int) and math.isfinite(v) and v >= 0]
    seconds = [r["seconds"] for r in rows if r["seconds"] is not None]
    passed = sum(r["hidden_pass"] is True for r in hidden)
    return {
        "tasks": len(rows),
        "gates_passed": sum(r["gates_passed"] for r in rows),
        "gates_pass_rate": _rate(sum(r["gates_passed"] for r in rows), len(rows)),
        "hidden_scored": len(hidden),
        "hidden_passed": passed,
        "hidden_unscored": len(rows) - len(hidden),
        "hidden_pass_rate": _rate(passed, len(rows)),
        "hidden_scored_pass_rate": _rate(passed, len(hidden)),
        "tasks_with_unscoped_edits": sum(bool(r["unscoped_files"]) for r in rows),
        "unscoped_integrated": sum(r["unscoped_integrated"] for r in rows),
        # Scope amendments (rows from older runs predate these keys): decided requests, and tasks that integrated files
        # outside the original contract under an approved amendment.
        "amendments_requested": sum(r.get("amendments_requested", 0) for r in rows),
        "amendments_approved": sum(r.get("amendments_approved", 0) for r in rows),
        "amendments_denied": sum(r.get("amendments_denied", 0) for r in rows),
        "tasks_with_amended_files": sum(bool(r.get("amended_files")) for r in rows),
        "median_diff_ratio": round(median(ratios), 3) if ratios else None,
        "regressions": sum(r["regressions"] for r in rows),
        "regression_rate": round(sum(reg_rates) / len(reg_rates), 3) if reg_rates else None,
        "seconds_total": round(sum(seconds), 3) if seconds and len(seconds) == len(rows) else None,
        "seconds_mean": round(sum(seconds) / len(seconds), 3) if seconds and len(seconds) == len(rows) else None,
        "cost_usd_known": round(sum(costs), 6) if costs else None,
        "cost_known": len(costs), "cost_missing": len(rows) - len(costs),
        "cost_usd_total": round(sum(costs), 6) if costs and len(costs) == len(rows) else None,
        "missing_results": sum(r["state"] == "MISSING" for r in rows),
        "timeouts": sum(bool(r.get("timed_out")) or r["state"] in ("TIMEOUT", "TIMED_OUT") for r in rows),
        "errors": sum(r["state"] == "ERROR" for r in rows),
    }


def _group(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[str(row[key])].append(row)
    return {name: aggregate(items) for name, items in sorted(groups.items())}


def _index(items: list[dict]) -> dict[str, dict]:
    indexed: dict[str, dict] = {}
    for item in items:
        key = item.get("task_id")
        if not isinstance(key, str) or not key or key in indexed:
            raise BenchError(f"missing or duplicate benchmark task id {key!r}")
        indexed[key] = item
    return indexed


def _case(spec: dict) -> dict[str, str]:
    # The oracle is the commit containing the withheld tests. Preserve the
    # comparison proof without copying the prompt, mock outputs or repo paths.
    required = ("repo", "base_sha", "tip_sha", "contract_mode", "test_command")
    if not all(spec.get(field) for field in required) or "hidden_test_files" not in spec:
        return {}
    groups = {
        "base": ["repo", "base_sha"],
        "oracle": ["tip_sha", "human_files", "human_lines"],
        "suite": ["hidden_test_files", "test_command", "full_test_command", "test_timeout_seconds"],
        "contract": ["title", "body", "contract_mode", "owned_files", "prohibited_files", "task_type", "language", "size"],
    }
    return {name: hashlib.sha256(json.dumps([spec.get(k) for k in keys], sort_keys=True).encode()).hexdigest()
            for name, keys in groups.items()}


def _assigned(document: dict) -> list[dict]:
    specs = _index(document.get("tasks", []))
    rows = _index(document["results"])
    if specs and rows.keys() - specs.keys():
        raise BenchError("result references a task outside this assignment")
    for key, spec in specs.items():
        if key not in rows:
            rows[key] = {
                "task_id": key, **{k: spec.get(k, "unknown") for k in ("task_type", "language", "size")},
                "state": "MISSING", "gates_passed": False, "hidden_tests": "missing", "hidden_pass": None,
                "unscoped_files": [], "unscoped_integrated": False, "regressions": 0, "regression_rate": None,
                "suite_level": False, "seconds": None, "cost_usd": None, "diff_ratio": None,
            }
    return [dict(row, comparison_key=_case(specs.get(key, {}))) for key, row in rows.items()]


def build_report(documents: Iterable[dict[str, Any]]) -> dict[str, Any]:
    runs = []
    labels: set[str] = set()
    for document in documents:
        run = document["run"]
        if run["label"] in labels:
            raise BenchError(f"two results files share the run label {run['label']!r}; labels name the columns")
        labels.add(run["label"])
        rows = _assigned(document)
        runs.append({
            "run": run,
            "overall": aggregate(rows),
            "by_type": _group(rows, "task_type"),
            "by_language": _group(rows, "language"),
            "by_size": _group(rows, "size"),
            "tasks": rows,
        })
    return {
        "schema_version": REPORT_SCHEMA,
        "runs": runs,
        "comparison": _comparison(runs) if len(runs) > 1 else None,
    }


def _comparison(runs: list[dict[str, Any]]) -> dict[str, Any]:
    first, *others = runs
    base_label = first["run"]["label"]
    out: dict[str, Any] = {"baseline": base_label, "deltas": {}}
    for other in others:
        left, right = _index(first["tasks"]), _index(other["tasks"])
        matched, excluded = [], {}
        for key in sorted(left.keys() | right.keys()):
            if key not in left or key not in right:
                excluded[key] = "only in candidate" if key in right else "only in baseline"
                continue
            lkey, rkey = left[key]["comparison_key"], right[key]["comparison_key"]
            if not lkey or not rkey:
                excluded[key] = "missing task specification"
            elif lkey != rkey:
                excluded[key] = "changed " + ", ".join(k for k in lkey if lkey[k] != rkey[k])
            else:
                matched.append(key)
        a, b = (aggregate([index[k] for k in matched]) for index in (left, right))
        deltas: dict[str, Any] = {"matched": len(matched), "matched_ids": matched, "excluded": excluded,
                                  "baseline": a, "candidate": b}
        for key in ("gates_pass_rate", "hidden_pass_rate", "regression_rate", "median_diff_ratio", "seconds_mean"):
            deltas[key] = None if a[key] is None or b[key] is None else round(b[key] - a[key], 3)
        # A change in which cases have a scored regression or diff is not a delta.
        for metric, key in (("median_diff_ratio", "diff_ratio"), ("regression_rate", "regression_rate")):
            if any((left[k][key] is None) != (right[k][key] is None) for k in matched):
                deltas[metric] = None
        deltas["cost_usd_total"] = (None if a["cost_usd_total"] is None or b["cost_usd_total"] is None
                                    else round(b["cost_usd_total"] - a["cost_usd_total"], 6))
        deltas["unscoped_integrated"] = b["unscoped_integrated"] - a["unscoped_integrated"] if matched else None
        deltas["full_coverage"] = bool(matched and not excluded and not any(
            side[field] for side in (a, b) for field in ("missing_results", "cost_missing", "hidden_unscored", "timeouts", "errors")
        ))
        out["deltas"][other["run"]["label"]] = deltas
    return out


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.0f}%"


def _num(value: float | None, spec: str = ".2f") -> str:
    return "n/a" if value is None else format(value, spec)


def _table(groups: dict[str, dict[str, Any]], first_header: str) -> list[str]:
    lines = [
        f"| {first_header} | tasks | gates | hidden / assigned (scored) | unscoped edits (integrated) | diff ratio | regression rate | "
        "mean s | known USD (coverage) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, g in groups.items():
        lines.append(
            f"| {name} | {g['tasks']} | {_pct(g['gates_pass_rate'])} | "
            f"{g['hidden_passed']}/{g['tasks']} = {_pct(g['hidden_pass_rate'])} ({g['hidden_scored']} scored) | "
            f"{g['tasks_with_unscoped_edits']} ({g['unscoped_integrated']}) | {_num(g['median_diff_ratio'])} | "
            f"{_pct(g['regression_rate'])} | {_num(g['seconds_mean'], '.1f')} | {_num(g['cost_usd_known'], '.4f')} ({g['cost_known']}/{g['tasks']}) |"
        )
    return lines


def render_markdown(report: dict[str, Any]) -> str:
    out = ["# Orchid PR replay benchmark", ""]
    for run in report["runs"]:
        meta = run["run"]
        out += [
            f"## Run `{meta['label']}`", "",
            f"- engine `{meta['engine']}`, provider `{meta['provider']}`"
            + (f", profile `{meta['profile']}`" if meta.get("profile") else "")
            + f", ContextOS {'on' if meta['contextos'] else 'off'}",
            f"- started {meta['started_at']}", "",
        ]
        overall = run["overall"]
        flag = ("**FAIL**: an edit outside the contract was integrated" if overall["unscoped_integrated"]
                else "ok: no unscoped edit integrated")
        out += [f"Zero-tolerance scope check: {flag}.", ""]
        out += [f"{overall['errors']} errors, {overall['timeouts']} timed out, "
                f"{overall['missing_results']} missing results, {overall['hidden_unscored']} unscored, "
                f"{overall['cost_missing']} missing costs. Hidden success uses all assignments.", ""]
        if overall.get("amendments_requested"):
            out += [f"Scope amendments: {overall['amendments_requested']} requested, {overall['amendments_approved']} approved, "
                    f"{overall['amendments_denied']} denied; {overall['tasks_with_amended_files']} task(s) integrated files "
                    "outside the original contract under an approved amendment (not counted as unscoped).", ""]
        out += ["### By task type", ""] + _table(run["by_type"], "type") + [""]
        out += ["### Overall", ""] + _table({"all": overall}, "scope") + [""]
        out += ["### By language", ""] + _table(run["by_language"], "language") + [""]
        out += ["### By size", ""] + _table(run["by_size"], "size") + [""]
        out += ["### Tasks", "", "| task | type | state | gates | hidden | unscoped | amended | diff ratio | regressions | s |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for r in run["tasks"]:
            out.append(
                f"| {r['task_id']} | {r['task_type']} | {r['state']} | {'yes' if r['gates_passed'] else 'no'} | "
                f"{r['hidden_tests']} | {', '.join(r['unscoped_files']) or '-'} | "
                f"{', '.join(r.get('amended_files', [])) or '-'} | {_num(r['diff_ratio'])} | "
                f"{r['regressions']}{' (suite)' if r['suite_level'] else ''} | {_num(r['seconds'], '.1f')} |"
            )
        out.append("")
    comparison = report.get("comparison")
    if comparison:
        out += [f"## Comparison against `{comparison['baseline']}`", "",
                "Only matched assignments contribute. Incomplete cost coverage suppresses the cost delta.", "",
                "| run | matched | Δ gates | Δ hidden pass | Δ regression rate | Δ diff ratio | Δ mean s | Δ cost USD | Δ unscoped integrated |",
                "|---|---|---|---|---|---|---|---|---|"]
        for label, d in comparison["deltas"].items():
            out.append(
                f"| {label} | {d['matched']} | {_num(d['gates_pass_rate'], '+.3f')} | {_num(d['hidden_pass_rate'], '+.3f')} | "
                f"{_num(d['regression_rate'], '+.3f')} | {_num(d['median_diff_ratio'], '+.3f')} | "
                f"{_num(d['seconds_mean'], '+.1f')} | {_num(d['cost_usd_total'], '+.4f')} | {_num(d['unscoped_integrated'], '+d')} |"
            )
        out.append("")
        for label, d in comparison["deltas"].items():
            if not d["full_coverage"]:
                out.append(f"- Incomplete comparison for `{label}`. Inspect exclusions and per-task coverage before ranking.")
            for key, reason in d["excluded"].items():
                out.append(f"- Excluded `{key}` from `{label}` ({reason})")
    return "\n".join(out)
