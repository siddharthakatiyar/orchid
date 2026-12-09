"""Aggregate results into the report (``orchid.bench.report/v1``) and render it as markdown.

Groups: per task type (the headline), plus per repo/language and size. Several results files give a comparison, one
column set per run label: that is the ContextOS on/off ablation and the provider comparison.
"""

from __future__ import annotations

import json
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
    costs = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    return {
        "tasks": len(rows),
        "gates_passed": sum(r["gates_passed"] for r in rows),
        "gates_pass_rate": _rate(sum(r["gates_passed"] for r in rows), len(rows)),
        "hidden_scored": len(hidden),
        "hidden_passed": sum(bool(r["hidden_pass"]) for r in hidden),
        "hidden_pass_rate": _rate(sum(bool(r["hidden_pass"]) for r in hidden), len(hidden)),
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
        "seconds_total": round(sum(r["seconds"] for r in rows), 3),
        "seconds_mean": round(sum(r["seconds"] for r in rows) / len(rows), 3) if rows else None,
        "cost_usd_total": round(sum(costs), 6) if costs else None,
        "errors": sum(r["state"] == "ERROR" for r in rows),
    }


def _group(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[str(row[key])].append(row)
    return {name: aggregate(items) for name, items in sorted(groups.items())}


def build_report(documents: Iterable[dict[str, Any]]) -> dict[str, Any]:
    runs = []
    labels: set[str] = set()
    for document in documents:
        run = document["run"]
        if run["label"] in labels:
            raise BenchError(f"two results files share the run label {run['label']!r}; labels name the columns")
        labels.add(run["label"])
        rows = document["results"]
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
        a, b = first["overall"], other["overall"]
        deltas: dict[str, Any] = {}
        for key in ("gates_pass_rate", "hidden_pass_rate", "regression_rate", "median_diff_ratio", "seconds_mean"):
            deltas[key] = None if a[key] is None or b[key] is None else round(b[key] - a[key], 3)
        deltas["cost_usd_total"] = (None if a["cost_usd_total"] is None or b["cost_usd_total"] is None
                                    else round(b["cost_usd_total"] - a["cost_usd_total"], 6))
        deltas["unscoped_integrated"] = b["unscoped_integrated"] - a["unscoped_integrated"]
        out["deltas"][other["run"]["label"]] = deltas
    return out


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.0f}%"


def _num(value: float | None, spec: str = ".2f") -> str:
    return "n/a" if value is None else format(value, spec)


def _table(groups: dict[str, dict[str, Any]], first_header: str) -> list[str]:
    lines = [
        f"| {first_header} | tasks | gates | hidden tests | unscoped edits (integrated) | diff ratio | regression rate | "
        "mean s | cost USD |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, g in groups.items():
        lines.append(
            f"| {name} | {g['tasks']} | {_pct(g['gates_pass_rate'])} | "
            f"{g['hidden_passed']}/{g['hidden_scored']} ({_pct(g['hidden_pass_rate'])}) | "
            f"{g['tasks_with_unscoped_edits']} ({g['unscoped_integrated']}) | {_num(g['median_diff_ratio'])} | "
            f"{_pct(g['regression_rate'])} | {_num(g['seconds_mean'], '.1f')} | {_num(g['cost_usd_total'], '.4f')} |"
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
                f"{r['regressions']}{' (suite)' if r['suite_level'] else ''} | {r['seconds']:.1f} |"
            )
        out.append("")
    comparison = report.get("comparison")
    if comparison:
        out += [f"## Comparison against `{comparison['baseline']}`", "",
                "| run | Δ gates | Δ hidden pass | Δ regression rate | Δ diff ratio | Δ mean s | Δ cost USD | Δ unscoped integrated |",
                "|---|---|---|---|---|---|---|---|"]
        for label, d in comparison["deltas"].items():
            out.append(
                f"| {label} | {_num(d['gates_pass_rate'], '+.3f')} | {_num(d['hidden_pass_rate'], '+.3f')} | "
                f"{_num(d['regression_rate'], '+.3f')} | {_num(d['median_diff_ratio'], '+.3f')} | "
                f"{_num(d['seconds_mean'], '+.1f')} | {_num(d['cost_usd_total'], '+.4f')} | {d['unscoped_integrated']:+d} |"
            )
        out.append("")
    return "\n".join(out)
