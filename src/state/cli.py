"""Small CLI over the durable state layer; it contains no provider integration."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from supervisor.provider_wait import TickReport

from .store import StateStore, StateStoreError


def _json_argument(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"invalid JSON: {exc.msg}") from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="orchid-state")
    parser.add_argument("--db", required=True, type=Path, help="SQLite database path")
    subcommands = parser.add_subparsers(dest="command", required=True)

    subcommands.add_parser("init", help="apply state migrations")

    project = subcommands.add_parser("project-create", help="register a project")
    project.add_argument("--project", required=True)
    project.add_argument("--repo-path", required=True)
    project.add_argument("--default-branch", required=True)
    project.add_argument("--metadata-json", type=_json_argument, default={})

    create = subcommands.add_parser("task-create", help="create a DRAFT task")
    create.add_argument("--task", required=True)
    create.add_argument("--project", required=True)
    create.add_argument("--title", required=True)
    create.add_argument("--base-sha", required=True)
    create.add_argument("--contract-json", type=_json_argument, default={})
    create.add_argument("--max-retries", type=int, default=3)

    listing = subcommands.add_parser("task-list", help="list tasks")
    listing.add_argument("--project")
    listing.add_argument("--state")

    show = subcommands.add_parser("task-show", help="show one task")
    show.add_argument("task")

    claim = subcommands.add_parser("task-claim", help="atomically claim a READY task")
    claim.add_argument("task")
    claim.add_argument("--worker", required=True)

    transition = subcommands.add_parser("task-transition", help="validate and transition a task")
    transition.add_argument("task")
    transition.add_argument("state")
    transition.add_argument("--evidence-json", required=True, type=_json_argument)
    transition.add_argument("--reason")
    transition.add_argument("--actor", default="supervisor")

    subcommands.add_parser(
        "provider-wait-tick",
        help="run one PROVIDER_WAIT reconcile pass (idempotent; safe from cron/launchd)",
    )

    events = subcommands.add_parser("event-list", help="list immutable events")
    events.add_argument("--task")
    return parser


def _provider_wait_tick(store: StateStore, clock: Callable[[], datetime] | None) -> dict[str, Any]:
    from supervisor.provider_wait import ProviderWaitReconciler, RetryAtElapsedProber

    from .availability import AvailabilityStore

    mode = store.get_control_mode()["mode"]
    if mode != "RUNNING":  # PAUSED / STOPPED: do nothing, not even crash recovery
        return {**asdict(TickReport(skipped=f"control_mode:{mode}")), "recovered": []}
    reconciler = ProviderWaitReconciler(AvailabilityStore(store, clock=clock), RetryAtElapsedProber())
    recovered = reconciler.recover()
    return {**asdict(reconciler.tick()), "recovered": recovered}


def main(argv: list[str] | None = None, *, clock: Callable[[], datetime] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        store = StateStore(args.db)
        if args.command == "init":
            result: Any = {"database": str(args.db), "status": "ready"}
        elif args.command == "project-create":
            result = store.create_project(
                args.project, args.repo_path, args.default_branch, metadata=args.metadata_json
            )
        elif args.command == "task-create":
            result = store.create_task(
                args.task,
                args.project,
                args.title,
                args.base_sha,
                contract=args.contract_json,
                max_retries=args.max_retries,
            )
        elif args.command == "task-list":
            result = store.list_tasks(project_id=args.project, state=args.state)
        elif args.command == "task-show":
            result = store.get_task(args.task)
        elif args.command == "task-claim":
            result = store.claim_task(args.task, args.worker)
        elif args.command == "task-transition":
            transition_evidence = (
                args.evidence_json
                if isinstance(args.evidence_json, list)
                else [args.evidence_json]
            )
            result = store.transition_task(
                args.task,
                args.state,
                evidence=transition_evidence,
                reason=args.reason,
                actor=args.actor,
            )
        elif args.command == "provider-wait-tick":
            result = _provider_wait_tick(store, clock)
        elif args.command == "event-list":
            result = store.list_events(task_id=args.task)
        else:  # pragma: no cover - argparse keeps this unreachable.
            raise AssertionError(f"unhandled command {args.command}")
    except (StateStoreError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
