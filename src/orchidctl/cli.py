"""``orchidctl`` command line: the Execution API v1 contract over local durable state."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from collections.abc import Callable, Sequence
from typing import Any

from git.mirror import redact
from state import StateStoreError, ValidationError

from . import service
from .service import CliError, Context

PROG = "orchidctl"


def _common() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable JSON on stdout")
    common.add_argument("--root", help="durable root (default: $ORCHID_HOME or ~/.orchid)")
    common.add_argument("--db", help="SQLite state database (default: <root>/state/orchid.db)")
    return common


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Orchid Execution API v1 as a CLI. Exit codes: 0 ok, 1 unexpected error, 2 invalid input, "
        "3 not found, 4 refused/conflict, 5 repository error, 6 durable root unusable.",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    common = _common()

    init = commands.add_parser(
        "init", parents=[common], help="create or vet the durable root (mode 0700) and its state database"
    )
    init.add_argument(
        "--fix-permissions", action="store_true",
        help="narrow the root's mode to 0700 if you own it (never changes ownership or follows symlinks)",
    )

    submit = commands.add_parser("submit", parents=[common], help="submit a task_submission document")
    submit.add_argument("task", help="path to a JSON file, '-' for stdin, or an inline JSON object")

    status = commands.add_parser("status", parents=[common], help="show one task")
    status.add_argument("task_id")

    events = commands.add_parser("events", parents=[common], help="show a task's event log")
    events.add_argument("task_id")
    events.add_argument("--since", help="cursor from a previous page's next_cursor (default: from the start)")
    events.add_argument("--follow", action="store_true", help="keep polling until the task is terminal")
    events.add_argument("--interval", type=float, default=1.0, help="seconds between polls with --follow")
    events.add_argument("--idle-timeout", type=float, help="with --follow, stop after this many seconds without events")

    listing = commands.add_parser("list", parents=[common], help="list tasks")
    listing.add_argument("--project")
    listing.add_argument("--state")

    cancel = commands.add_parser("cancel", parents=[common], help="cancel a task")
    cancel.add_argument("task_id")
    cancel.add_argument("--reason")
    cancel.add_argument("--idempotency-key", help="deduplicates a retried cancel (same key and reason replays the recorded outcome)")
    retry = commands.add_parser("retry", parents=[common], help="retry a BLOCKED or RETRYABLE task (intake; the loop applies it)")
    retry.add_argument("task_id")
    retry.add_argument("--reason")
    retry.add_argument("--idempotency-key", help="deduplicates a retried request (same key and reason replays the outcome)")

    approve = commands.add_parser(
        "approve", parents=[common],
        help="answer an approval_required event (a scope_amendment:<id> gate): approve or reject (intake; the supervisor applies it)",
    )
    approve.add_argument("task_id")
    approve.add_argument("--gate", required=True, help="the gate named by the approval_required event, e.g. scope_amendment:3")
    approve.add_argument("--decision", required=True, choices=["approve", "reject"])
    approve.add_argument("--reason")
    approve.add_argument("--idempotency-key", help="deduplicates a retried decision (same key and body replays the outcome)")

    pause = commands.add_parser(
        "pause", parents=[common], help="pause the supervisor (global control mode), or one task with --task"
    )
    resume = commands.add_parser(
        "resume", parents=[common], help="resume the supervisor (global control mode), or one task with --task"
    )
    for hold_parser in (pause, resume):
        hold_parser.add_argument("--reason")
        hold_parser.add_argument("--task", dest="task_id", help="act on this task only instead of the global mode")
        hold_parser.add_argument("--idempotency-key", help="with --task: a retried command with this key applies once")

    revise = commands.add_parser(
        "revise", parents=[common], help="queue a revision: a new attempt on a DONE, BLOCKED or ESCALATED task"
    )
    revise.add_argument("task_id")
    feedback = revise.add_mutually_exclusive_group(required=True)
    feedback.add_argument("--feedback", help="revision instructions (untrusted text, passed to the worker as data)")
    feedback.add_argument("--feedback-file", help="read the feedback from this file, or '-' for stdin")
    revise.add_argument("--idempotency-key", help="a retried command with this key applies once")

    recover = commands.add_parser(
        "recover", parents=[common],
        help="reconcile tasks, jobs and worktrees with what survived a reboot or crash (idempotent)",
    )
    recover.add_argument(
        "--log-root", action="append",
        help="directory holding <execution-id>/process.json journals (repeatable; default <root>/journals and <root>/logs)",
    )

    policy = commands.add_parser(
        "policy", help="standing per-project execution policy (docs/POLICY.md)"
    )
    policy_commands = policy.add_subparsers(dest="policy_command", required=True, metavar="action")
    show = policy_commands.add_parser("show", parents=[common], help="show one project's policy, or all of them")
    show.add_argument("--project", help="project id (default: every project that has a policy)")
    show.add_argument("--history", action="store_true", help="include the journal of changes")
    pset = policy_commands.add_parser("set", parents=[common], help="set (replace) a project's standing policy")
    pset.add_argument("--project", required=True)
    pset.add_argument("policy", help="path to a JSON file, '-' for stdin, or an inline JSON object")
    pset.add_argument("--reason", help="why; recorded in the journal")
    pclear = policy_commands.add_parser("clear", parents=[common], help="remove the policy (back to per-call grants)")
    pclear.add_argument("--project", required=True)
    pclear.add_argument("--reason")

    commands.add_parser("capacity", parents=[common], help="worker slots and provider availability")

    plan = commands.add_parser("plan", help="plans: an objective decomposed into a DAG of tasks (docs/PLANNER.md)")
    plan_commands = plan.add_subparsers(dest="plan_command", required=True, metavar="action")
    pcreate = plan_commands.add_parser(
        "create", parents=[common],
        help="submit a plan_submission (with a hand-written draft, or for the plan role to draft)")
    pcreate.add_argument("plan", help="path to a JSON file, '-' for stdin, or an inline JSON object")
    pshow = plan_commands.add_parser("show", parents=[common], help="show one plan: its nodes and, once approved, their tasks")
    pshow.add_argument("plan_id")
    plist = plan_commands.add_parser("list", parents=[common], help="list plans")
    plist.add_argument("--status", help="only plans in this status")
    for name, text in (("approve", "approve the current draft: its tasks are created and run in dependency order"),
                       ("reject", "reject the current draft"),
                       ("revise", "ask for a new draft (owner notes for the plan role, or a hand-written draft)")):
        action = plan_commands.add_parser(name, parents=[common], help=text)
        action.add_argument("plan_id")
        action.add_argument("--revision", type=int,
                            help="the revision you decide on (default: the current one; a stale revision is refused)")
        action.add_argument("--idempotency-key", help="deduplicates a retried command")
        if name == "reject":
            action.add_argument("--reason", help="why; recorded with the revision")
        if name == "revise":
            source = action.add_mutually_exclusive_group(required=True)
            source.add_argument("--notes", help="what to change, for the plan role")
            source.add_argument("--notes-file", help="file with the notes, or '-' for stdin")
            source.add_argument("--draft", help="a hand-written plan_draft: JSON file, '-' or inline JSON")
    pevents = plan_commands.add_parser("events", parents=[common], help="the plan's events and its tasks' events")
    pevents.add_argument("plan_id")
    pevents.add_argument("--since", help="cursor: a previous page's next_cursor")

    serve = commands.add_parser(
        "serve", parents=[common],
        help="serve the Execution API over HTTP on a loopback address (docs/EXECUTION_API.md)",
    )
    serve.add_argument("--host", default="127.0.0.1", help="loopback address to bind (non-loopback is refused)")
    serve.add_argument("--port", type=int, default=8765, help="port (0 picks a free one)")
    serve.add_argument("--token-file", help="file holding the bearer token, mode 0600 (else $ORCHID_API_TOKEN_FILE or $ORCHID_API_TOKEN)")
    serve.add_argument("--slots", type=int, default=1, help="worker slots reported by /v1/capacity")
    serve.add_argument("--loop", action="store_true",
                       help="also run the supervisor reconcile loop that drives submitted tasks (off by default; docs/SUPERVISOR_LOOP.md)")
    serve.add_argument("--loop-plan", help="JSON file {implementation_plan, review_plan[, provider_timeout_seconds]}: "
                       "the deterministic mock engine the loop drives tasks with (--loop needs this or --t3-config)")
    serve.add_argument("--t3-config", help="TOML/JSON file with a [t3] table: the loop drives tasks on T3 Code threads "
                       "instead of --loop-plan (docs/T3_ENGINE.md); the token comes from $ORCHID_T3_TOKEN or a 0600 token_file")
    serve.add_argument("--loop-interval", type=float, default=2.0, help="seconds between idle reconcile passes")
    serve.add_argument("--loop-grace", type=float, default=30.0,
                       help="seconds to wait for the task in flight on SIGTERM/Ctrl-C before exiting")

    commands.add_parser("provider-wait-tick", parents=[common], help="run one PROVIDER_WAIT reconcile pass")
    topped = commands.add_parser(
        "topped-up", parents=[common],
        help="say a provider out of credit was topped up (t3-<instance> or a tracker provider); waiting tasks resume",
    )
    topped.add_argument("provider")
    topped.add_argument("--account", help="only this account of the provider")
    return parser


# --- rendering ------------------------------------------------------------------------------


def _dump(document: dict[str, Any], *, compact: bool = False) -> str:
    if compact:
        return json.dumps(document, sort_keys=True, separators=(",", ":"))
    return json.dumps(document, indent=2, sort_keys=True)


def _task_text(task: dict[str, Any]) -> str:
    lines = [
        f"task: {task['task_id']}",
        f"state: {task['state']}" + (f" ({task['state_reason']})" if task.get("state_reason") else ""),
        f"project: {task['project_id']}",
        f"title: {task['title']}",
        f"revision: {task['revision']}",
        f"attempts: {task['attempts']['used']}/{task['attempts']['limit']}",
        f"created: {task['created_at']}",
        f"updated: {task['updated_at']}",
    ]
    if task.get("correlation_id"):
        lines.insert(2, f"correlation: {task['correlation_id']}")
    if task.get("candidate"):
        lines.append(f"candidate: {task['candidate']['branch']} @ {task['candidate']['sha']}")
    for gate in task.get("gates", []):
        lines.append(f"gate: {gate['gate']} {gate['status']}")
    return "\n".join(lines)


def _event_line(event: dict[str, Any]) -> str:
    payload = event["payload"]
    if event["type"] == "state_changed":
        summary = f"{payload['from']} -> {payload['to']}"
    elif event["type"] == "accepted":
        summary = f"revision {payload['revision']}"
    elif event["type"] == "gate_result":
        summary = f"{payload['gate']} {payload['status']}"
    elif event["type"] == "approval_required":
        summary = f"{payload['gate']}: {payload['summary']}"
    elif event["type"] == "plan_status_changed":
        summary = f"{payload['plan_id']} r{payload['revision']} {payload['from'] or '-'} -> {payload['to']}" + (
            f" ({payload['reason']})" if payload.get("reason") else "")
    elif event["type"].startswith("scope_amendment_"):
        by = payload.get("decided_by")
        summary = f"#{payload['amendment_id']} {', '.join(payload['paths'])}" + (
            f" ({by['kind']}{': ' + by['rule'] if by.get('rule') else ''})" if by else "")
    else:
        summary = str(payload.get("reason") or payload.get("summary") or "")
    return "\t".join([str(event["sequence"]), event["timestamp"], event["type"], summary]).rstrip("\t")


def _out(text: str) -> None:
    print(text, flush=True)


# --- commands -------------------------------------------------------------------------------


def _read_submission(argument: str) -> Any:
    try:
        if argument == "-":
            text = sys.stdin.read()
        elif argument.lstrip().startswith("{"):
            text = argument
        else:
            with open(argument.removeprefix("@"), encoding="utf-8") as handle:
                text = handle.read()
    except OSError as error:
        raise CliError("unreadable_input", f"cannot read {argument!r}: {error.strerror}", service.EXIT_INVALID) from None
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise CliError("invalid_json", f"submission is not valid JSON: {error.msg} (line {error.lineno})", service.EXIT_INVALID) from None


def _cmd_init(args: argparse.Namespace) -> int:
    result = service.init_root(args.root, fix_permissions=args.fix_permissions)
    if args.json:
        _out(_dump({"schema_version": service.schema.SCHEMA_VERSION, **result}))
    else:
        verb = "created" if result["created"] else ("fixed permissions of" if result["fixed"] else "verified")
        _out(f"{verb} durable root {result['resolved']} (mode {result['mode']})")
        _out(f"state database: {result['database']}")
    return service.EXIT_OK


def _cmd_submit(ctx: Context, args: argparse.Namespace) -> int:
    task, created = service.submit(ctx, _read_submission(args.task))
    if args.json:
        _out(_dump(task))
    else:
        _out(("submitted " if created else "already submitted ") + task["task_id"])
        _out(_task_text(task))
    return service.EXIT_OK


def _cmd_status(ctx: Context, args: argparse.Namespace) -> int:
    task = service.task_document(ctx, args.task_id)
    _out(_dump(task) if args.json else _task_text(task))
    return service.EXIT_OK


def _cmd_list(ctx: Context, args: argparse.Namespace) -> int:
    listing = service.task_list(ctx, project=args.project, state=args.state)
    if args.json:
        _out(_dump(listing))
    else:
        for task in listing["tasks"]:
            _out("\t".join([task["task_id"], task["state"], task["project_id"], task["title"]]))
    return service.EXIT_OK


def _cmd_events(ctx: Context, args: argparse.Namespace) -> int:
    cursor = service.parse_cursor(args.since)
    if not args.follow:
        page = service.event_page(ctx, args.task_id, cursor)
        if args.json:
            _out(_dump(page))
        else:
            for event in page["events"]:
                _out(_event_line(event))
        return service.EXIT_OK
    if args.interval <= 0:
        raise CliError("invalid_interval", "--interval must be positive", service.EXIT_INVALID)
    idle_since = time.monotonic()
    try:
        while True:
            # Sample "terminal" before reading, so events written just before the final
            # transition are drained rather than missed.
            finished = service.is_terminal(ctx, args.task_id)
            page = service.event_page(ctx, args.task_id, cursor)
            if page["next_cursor"] is not None:
                cursor = int(page["next_cursor"])
            if page["events"]:
                idle_since = time.monotonic()
                if args.json:
                    _out(_dump(page, compact=True))  # one event_page per line
                else:
                    for event in page["events"]:
                        _out(_event_line(event))
            elif finished:
                return service.EXIT_OK
            if args.idle_timeout is not None and time.monotonic() - idle_since >= args.idle_timeout:
                return service.EXIT_OK
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return service.EXIT_OK


def _cmd_retry(ctx: Context, args: argparse.Namespace) -> int:
    result = service.retry(ctx, args.task_id, reason=args.reason, idempotency_key=args.idempotency_key)
    if args.json:
        _out(_dump(result))
    elif result["accepted"]:
        _out(f"retry requested for {result['task_id']} (state {result['state']}; the supervisor loop applies it)")
    else:
        _out(f"retry refused for {result['task_id']}: {result.get('reason')}")
    return service.EXIT_OK if result["accepted"] else service.EXIT_REFUSED


def _cmd_approve(ctx: Context, args: argparse.Namespace) -> int:
    result = service.approve(ctx, args.task_id, gate=args.gate, decision=args.decision, reason=args.reason,
                             idempotency_key=args.idempotency_key)
    return _print_action(args, result, f"{args.decision} queued for {args.gate} on")


def _cmd_cancel(ctx: Context, args: argparse.Namespace) -> int:
    result = service.cancel(ctx, args.task_id, reason=args.reason, idempotency_key=args.idempotency_key)
    if args.json:
        _out(_dump(result))
    elif result["accepted"] and result.get("status") == "pending":
        _out(f"cancel requested for {result['task_id']} (state {result['state']}; the supervisor applies it)")
    elif result["accepted"]:
        _out(f"cancelled {result['task_id']} (state {result['state']})")
    else:
        _out(f"refused: {result.get('reason', 'action refused')} (state {result['state']})")
    return service.EXIT_OK if result["accepted"] else service.EXIT_REFUSED


def _print_action(args: argparse.Namespace, result: dict[str, Any], done: str) -> int:
    if args.json:
        _out(_dump(result))
    elif result["accepted"]:
        _out(f"{done} {result['task_id']} (state {result['state']})")
    else:
        _out(f"refused: {result.get('reason', 'action refused')} (state {result['state']})")
    return service.EXIT_OK if result["accepted"] else service.EXIT_REFUSED


def _cmd_revise(ctx: Context, args: argparse.Namespace) -> int:
    if args.feedback_file is not None:
        try:
            text = sys.stdin.read() if args.feedback_file == "-" else Path(args.feedback_file).read_text(encoding="utf-8")
        except OSError as error:
            raise CliError("invalid_feedback", f"cannot read feedback file: {error.strerror}", service.EXIT_INVALID) from None
    else:
        text = args.feedback
    result = service.revise(ctx, args.task_id, feedback=text, idempotency_key=args.idempotency_key)
    return _print_action(args, result, "revision queued for")


def _cmd_recover(ctx: Context, args: argparse.Namespace) -> int:
    report = service.recover(ctx, args.log_root)
    if args.json:
        _out(_dump({"schema_version": service.schema.SCHEMA_VERSION, **report}))
    else:
        rebooted = {True: "yes", False: "no", None: "unknown"}[report["rebooted"]]
        _out(f"rebooted: {rebooted}")
        for task in report["tasks"]:
            _out(f"task {task['task_id']}: {task['action']} ({task['from_state']} -> {task['to_state']}) {task['reason']}")
        for tree in report["worktrees"]:
            _out(f"worktree {tree['execution_id']}: {tree['action']} ({tree['reason']})")
        for error in report["errors"]:
            _out(f"error: {error}")
        if not (report["tasks"] or report["worktrees"] or report["errors"]):
            _out("nothing to reconcile")
    return service.EXIT_ERROR if report["errors"] else service.EXIT_OK


def _cmd_policy(ctx: Context, args: argparse.Namespace) -> int:
    if args.policy_command == "show":
        document = service.policy_show(ctx, args.project, history=args.history)
    elif args.policy_command == "set":
        document = service.policy_set(ctx, args.project, _read_submission(args.policy), reason=args.reason)
    else:
        document = service.policy_clear(ctx, args.project, reason=args.reason)
    if args.json:
        _out(_dump(document))
        return service.EXIT_OK
    for entry in document.get("policies", [document]):
        if entry.get("policy") is None:
            _out(f"project: {entry['project_id']}\npolicy: none (every call needs its own grant)"
                 + ("\ncleared: " + ("yes" if entry.get("cleared") else "nothing to clear") if "cleared" in entry else ""))
            continue
        policy = entry["policy"]
        _out(f"project: {entry['project_id']} (version {entry['version']}, sha256 {entry['sha256'][:12]}, "
             f"set {entry['updated_at']} by {entry['updated_by']})")
        for key in ("allowed_engines", "allowed_providers", "allowed_commands", "test_commands", "human_grant_required"):
            _out(f"  {key}: {', '.join(policy[key]) or '-'}")
        network = policy["network"]
        _out(f"  network: {network['mode']}" + (f" ({', '.join(network['allowlist'])})" if network["allowlist"] else ""))
        _out(f"  max_runtime_seconds: {policy['max_runtime_seconds']}")
        _out(f"  budget: ${policy['budget']['max_usd_per_task']}/task, ${policy['budget']['max_usd_per_day']}/day")
    if not document.get("policies", [1]):
        _out("no standing policies")
    for change in document.get("history", []):
        _out(f"#{change['sequence']} {change['created_at']} {change['action']} {change['project_id']} by "
             f"{change['actor']}" + (f": {change['reason']}" if change["reason"] else ""))
    return service.EXIT_OK


def _control(mode: str) -> Callable[[Context, argparse.Namespace], int]:
    def run(ctx: Context, args: argparse.Namespace) -> int:
        if args.task_id is not None:
            result = service.hold(ctx, args.task_id, paused=mode == "PAUSED", reason=args.reason,
                                  idempotency_key=args.idempotency_key)
            return _print_action(args, result, "paused" if mode == "PAUSED" else "resumed")
        if args.idempotency_key is not None:
            raise CliError("invalid_argument", "--idempotency-key needs --task", service.EXIT_INVALID)
        result = service.set_control(ctx, mode, reason=args.reason)
        _out(_dump(result) if args.json else f"control mode: {result['mode']}")
        return service.EXIT_OK

    return run


def _cmd_tick(ctx: Context, args: argparse.Namespace) -> int:
    result = service.provider_wait_tick(ctx)
    if args.json:
        _out(_dump(result))
    elif result.get("skipped"):
        _out(f"skipped: {result['skipped']}")
    else:
        _out(
            f"probes: {len(result['probes'])} released: {len(result['released'])} "
            f"still waiting: {len(result['still_waiting'])} recovered: {len(result['recovered'])} "
            f"errors: {len(result['errors'])}"
        )
    return service.EXIT_OK


def _cmd_topped_up(ctx: Context, args: argparse.Namespace) -> int:
    document = service.topped_up(ctx, args.provider, args.account)
    if args.json:
        _out(_dump(document))
    else:
        released = document["released"]
        _out(f"available again: {', '.join(released)}" if released else f"{args.provider}: nothing was out of credit")
    return service.EXIT_OK


def _cmd_capacity(ctx: Context, args: argparse.Namespace) -> int:
    document = service.capacity_document(ctx)
    if args.json:
        _out(_dump(document))
    else:
        workers = document["workers"]
        _out(f"configured slots: {workers['slots_total']} ({workers['running']} running). "
             "Use the server capacity endpoint for live dispatch readiness.")
        for entry in document["providers"]:
            key = entry["key"]
            _out(f"{key['provider']}/{key.get('account', '-')}\t{entry['status']}\t{entry.get('retry_at', '')}".rstrip("\t"))
    return service.EXIT_OK


def _plan_text(plan: dict[str, Any]) -> str:
    lines = [
        f"plan: {plan['plan_id']}",
        f"status: {plan['status']}" + (f" ({plan['status_reason']})" if plan.get("status_reason") else ""),
        f"revision: {plan['revision']}" + (f" (approved: {plan['approved_revision']})" if plan.get("approved_revision") else ""),
        f"project: {plan['project_id']}",
        f"objective: {plan['objective'].splitlines()[0][:200]}",
    ]
    if plan.get("counts"):
        counts = plan["counts"]
        lines.append(f"tasks: {counts['done']}/{counts['total']} done, {counts['active']} active, "
                     f"{counts['waiting']} waiting, {counts['blocked']} blocked")
    for node in plan["nodes"]:
        deps = ",".join(node["depends_on"]) or "-"
        line = f"node: {node['id']} [{node['size']}] {node['title']} (after: {deps})"
        if node.get("task_id"):
            line += f" -> {node['task_id']} {node['state']}" + (" held" if node.get("held") else "")
            if node.get("hold_reason"):
                line += f" ({node['hold_reason'][:200]})"
        lines.append(line)
    lines.extend(f"warning: {warning}" for warning in plan.get("warnings", []))
    return "\n".join(lines)


def _cmd_plan(ctx: Context, args: argparse.Namespace) -> int:
    from . import plans

    command = args.plan_command
    if command in {"create", "show"}:
        if command == "create":
            document, created = plans.create(ctx, _read_submission(args.plan))
        else:
            document, created = plans.plan_document(ctx, args.plan_id), None
        if args.json:
            _out(_dump(document))
        else:
            if created is not None:
                _out(("created " if created else "already created ") + document["plan_id"])
            _out(_plan_text(document))
        return service.EXIT_OK
    if command == "list":
        listing = plans.plan_list(ctx, status=args.status)
        if args.json:
            _out(_dump(listing))
        else:
            for item in listing["plans"]:
                _out("\t".join([item["plan_id"], item["status"], f"r{item['revision']}", item["project_id"],
                                item["objective"].splitlines()[0][:100]]))
        return service.EXIT_OK
    if command == "events":
        page = service.global_event_page(ctx, service.parse_cursor(args.since), plan_id=args.plan_id)
        if args.json:
            _out(_dump(page))
        else:
            for event in page["events"]:
                _out(_event_line(event))
        return service.EXIT_OK
    if command == "approve":
        result = plans.approve(ctx, args.plan_id, revision=args.revision, idempotency_key=args.idempotency_key)
    elif command == "reject":
        result = plans.reject(ctx, args.plan_id, revision=args.revision, notes=args.reason,
                              idempotency_key=args.idempotency_key)
    else:
        notes, draft = args.notes, None
        if args.notes_file is not None:
            try:
                notes = sys.stdin.read() if args.notes_file == "-" else Path(args.notes_file).read_text(encoding="utf-8")
            except OSError as error:
                raise CliError("invalid_notes", f"cannot read notes file: {error.strerror}", service.EXIT_INVALID) from None
        if args.draft is not None:
            draft = _read_submission(args.draft)
        result = plans.revise(ctx, args.plan_id, revision=args.revision, notes=notes, draft=draft,
                              idempotency_key=args.idempotency_key)
    if args.json:
        _out(_dump(result))
    elif result["accepted"]:
        _out(f"{command}: {result['plan_id']} is {result['status']} (revision {result['revision']})"
             + (f": {result['reason']}" if result.get("reason") else ""))
    else:
        _out(f"refused: {result.get('reason', 'action refused')} (status {result['status']}, revision {result['revision']})")
    return service.EXIT_OK if result["accepted"] else service.EXIT_REFUSED


def _loop_options(path: str | None, t3_config: str | None = None) -> Callable[[Context, str], dict[str, Any]]:
    if t3_config:
        if path:
            raise CliError("invalid_server_config", "--loop-plan and --t3-config are alternatives; pass one",
                           service.EXIT_INVALID)
        from .t3_engine import T3EngineError, load_engine

        try:
            engine = load_engine(t3_config)
        except T3EngineError as error:
            raise CliError("invalid_server_config", f"cannot use --t3-config {t3_config}: {error}",
                           service.EXIT_INVALID) from None
        print(engine.describe(), file=sys.stderr, flush=True)
        return engine.options_for
    if not path:
        raise CliError("invalid_server_config", "--loop needs --loop-plan or --t3-config (see docs/SUPERVISOR_LOOP.md)",
                       service.EXIT_INVALID)
    try:
        plans = json.loads(Path(path).read_text(encoding="utf-8"))
        options = {"implementation_plan": plans["implementation_plan"], "review_plan": plans["review_plan"],
                   "provider_timeout_seconds": float(plans.get("provider_timeout_seconds", 30))}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise CliError("invalid_server_config", f"cannot use --loop-plan {path}: {error}", service.EXIT_INVALID) from None
    return lambda ctx, project_id: dict(options)


def _loop_planner(path: str | None, engine: Any) -> Callable[[Context, str], Any] | None:
    """The loop's plan role (docs/PLANNER.md): ``[t3.roles.plan]`` under ``--t3-config``, or the mock fed by the
    ``plan_outputs`` list of a ``--loop-plan`` file. ``None`` when neither configures one."""

    if engine is not None:
        return engine.planner_for if getattr(engine, "plan", None) is not None else None
    if not path:
        return None
    try:
        outputs = json.loads(Path(path).read_text(encoding="utf-8")).get("plan_outputs")
    except (OSError, ValueError, AttributeError) as error:
        raise CliError("invalid_server_config", f"cannot use --loop-plan {path}: {error}", service.EXIT_INVALID) from None
    if outputs is None:
        return None
    if not isinstance(outputs, list) or not outputs or not all(isinstance(item, dict) for item in outputs):
        raise CliError("invalid_server_config", f"--loop-plan {path}: plan_outputs must be a non-empty list of objects",
                       service.EXIT_INVALID)
    from planner.generate import mock_planner

    return mock_planner(outputs)


def _cmd_serve(ctx: Context, args: argparse.Namespace) -> int:
    import signal
    import threading

    from . import server
    from .loop import SupervisorLoop

    if args.loop_interval <= 0 or args.loop_grace < 0:
        raise CliError("invalid_server_config", "--loop-interval must be positive and --loop-grace non-negative", service.EXIT_INVALID)
    if args.t3_config and not args.loop:
        raise CliError("invalid_server_config", "--t3-config selects the loop's engine: it needs --loop", service.EXIT_INVALID)
    loop = None
    settings = None
    if args.loop:
        options_for = _loop_options(args.loop_plan, args.t3_config)
        engine = getattr(options_for, "__self__", None)  # the T3 engine, when --t3-config chose it
        if args.t3_config and engine is not None:
            from .worker_settings import WorkerSettings
            settings = WorkerSettings(engine, Path(ctx.root))
            options_for = settings.options_for
        loop = SupervisorLoop(
            ctx, options_for, interval=args.loop_interval,
            review_enabled=settings.review_enabled if settings else None,
            remote_run_prober=getattr(engine, "remote_run_prober", None),
            planner_for=settings.planner_for if settings and engine.plan else _loop_planner(args.loop_plan, engine),
        )
    try:
        token = server.read_token(args.token_file)
        server.scrub_token_environment()  # never inherited by git or any other subprocess
        httpd = server.make_server(ctx, host=args.host, port=args.port, token=token, slots_total=args.slots,
                                   on_intake=loop.wake if loop is not None else None)
        httpd.worker_settings = settings
        httpd.loop = loop
    except server.ServerConfigError as error:
        raise CliError("invalid_server_config", str(error), service.EXIT_INVALID) from None
    except OSError as error:
        raise CliError("bind_failed", f"cannot listen on {args.host}:{args.port}: {error.strerror}", service.EXIT_ERROR) from None
    # SIGTERM stops the listener from a helper thread (shutdown() would deadlock inside the serving thread's handler).
    # Installed before the URL is announced, so a client that signals right after reading it is never too early.
    previous = signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=httpd.shutdown, daemon=True).start())
    if loop is not None:
        loop.start()
    if args.json:
        _out(_dump({"schema_version": service.schema.SCHEMA_VERSION, "kind": "server", "url": httpd.url}, compact=True))
    else:
        _out(f"listening on {httpd.url} (loopback only, bearer token required)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, previous)
        httpd.server_close()
        if loop is not None and not loop.stop(args.loop_grace):
            print("orchid loop: the task in flight is left as is; the next start resumes it", file=sys.stderr)
    return service.EXIT_OK


_COMMANDS: dict[str, Callable[[Context, argparse.Namespace], int]] = {
    "submit": _cmd_submit,
    "status": _cmd_status,
    "events": _cmd_events,
    "list": _cmd_list,
    "cancel": _cmd_cancel,
    "retry": _cmd_retry,
    "approve": _cmd_approve,
    "revise": _cmd_revise,
    "pause": _control("PAUSED"),
    "resume": _control("RUNNING"),
    "recover": _cmd_recover,
    "policy": _cmd_policy,
    "capacity": _cmd_capacity,
    "plan": _cmd_plan,
    "serve": _cmd_serve,
    "provider-wait-tick": _cmd_tick,
    "topped-up": _cmd_topped_up,
}


def _report(error: CliError, as_json: bool) -> None:
    message = redact(str(error))
    if as_json:
        _out(_dump({"schema_version": service.schema.SCHEMA_VERSION, "kind": "error", "code": error.code,
                    "message": message, "details": [redact(item) for item in error.details],
                    "exit_code": error.exit_code}))
    else:
        print(f"error: {message}", file=sys.stderr)
        for item in error.details:
            print(f"  {redact(item)}", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init":  # runs before any state is opened, and may repair the root
            return _cmd_init(args)
        ctx = service.open_context(args.root, args.db)
        return _COMMANDS[args.command](ctx, args)
    except CliError as error:
        _report(error, args.json)
        return error.exit_code
    except ValidationError as error:
        _report(CliError("invalid_argument", str(error), service.EXIT_INVALID), args.json)
        return service.EXIT_INVALID
    except StateStoreError as error:
        _report(CliError("state_error", str(error), service.EXIT_REFUSED), args.json)
        return service.EXIT_REFUSED
    except BrokenPipeError:  # e.g. `orchidctl events --follow | head`
        return service.EXIT_OK
    except Exception as error:  # noqa: BLE001 - last-resort: stable code, no traceback, no secrets
        _report(CliError("internal_error", f"{type(error).__name__}: {error}", service.EXIT_ERROR), args.json)
        return service.EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
