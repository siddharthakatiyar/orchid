"""``orchid bench run|report|fetch-prs`` (docs/BENCH.md)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Sequence

from .gitutil import BenchError
from .reconstruct import load_task_list, reconstruct
from .report import build_report, load_results, render_markdown
from .run import RunConfig, run_benchmark, write_results

PROG = "orchid"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description="Orchid command line.")
    top = parser.add_subparsers(dest="command", required=True, metavar="command")
    bench = top.add_parser("bench", help="PR replay benchmark (docs/BENCH.md)")
    sub = bench.add_subparsers(dest="bench_command", required=True, metavar="action")

    run = sub.add_parser("run", help="reconstruct each PR as a task, run it through Orchid, score it")
    run.add_argument("tasks", help="task list JSON (schema orchid.bench.tasks/v1)")
    run.add_argument("--out", required=True, help="output directory for results.json, report.json and report.md")
    run.add_argument("--label", default=None, help="run label, the column name in comparisons (default: engine+provider)")
    run.add_argument("--engine", default="mock", help="'mock' or package.module:callable")
    run.add_argument("--provider", default="mock", help="provider name recorded in the results and handed to the engine")
    run.add_argument("--profile", default=None, help="control-plane profile handed to the engine")
    run.add_argument("--contextos", choices=("on", "off"), default="off", help="ablation flag handed to the engine")
    run.add_argument("--only", action="append", help="run only this PR/task id (repeatable)")
    run.add_argument("--workdir", help="keep per-task clones and state here (default: a temporary directory)")

    report = sub.add_parser("report", help="build report.json and report.md from one or more results.json files")
    report.add_argument("results", nargs="+", help="results.json files; more than one gives a comparison")
    report.add_argument("--out", help="directory for report.json and report.md (default: print the markdown)")

    fetch = sub.add_parser("fetch-prs", help="draft a task list from a GitHub repo's merged PRs (needs a token)")
    fetch.add_argument("repo", help="owner/name")
    fetch.add_argument("--local-repo", default=".", help="local clone the PRs resolve in")
    fetch.add_argument("--limit", type=int, default=50)
    fetch.add_argument("--token-env", default="GITHUB_TOKEN", help="environment variable holding the token")
    fetch.add_argument("--out", help="write the task list here (default: stdout)")
    return parser


def _write_report(documents: list[dict], out: Path | None) -> str:
    report = build_report(documents)
    markdown = render_markdown(report)
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (out / "report.md").write_text(markdown + "\n", encoding="utf-8")
    return markdown


def _run(args: argparse.Namespace) -> int:
    document = load_task_list(args.tasks)
    specs = reconstruct(document, base_dir=Path(args.tasks).resolve().parent)
    if args.only:
        wanted = set(args.only)
        specs = [s for s in specs if s.pr in wanted or s.task_id in wanted]
        if not specs:
            raise BenchError("--only matched no task")
    label = args.label or f"{args.engine}-{args.provider}-contextos-{args.contextos}"
    config = RunConfig(label=label, engine=args.engine, provider=args.provider, profile=args.profile,
                       contextos=args.contextos == "on")
    results = run_benchmark(specs, config, workdir=args.workdir)
    out = Path(args.out)
    write_results(results, out / "results.json")
    print(_write_report([results], out))
    bad = [r for r in results["results"] if r["unscoped_integrated"]]
    return 3 if bad else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.bench_command == "run":
            return _run(args)
        if args.bench_command == "report":
            out = Path(args.out) if args.out else None
            markdown = _write_report([load_results(p) for p in args.results], out)
            if out is None:
                print(markdown)
            return 0
        from .github import list_merged_prs

        token = os.environ.get(args.token_env)
        if not token:
            raise BenchError(f"set {args.token_env} to a GitHub token to fetch PRs")
        listing = list_merged_prs(args.repo, token, limit=args.limit, local_repo=args.local_repo)
        text = json.dumps(listing, indent=2) + "\n"
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        else:
            sys.stdout.write(text)
        return 0
    except BenchError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
