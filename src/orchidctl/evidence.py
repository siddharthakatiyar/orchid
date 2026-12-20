"""A task document describes a single execution lineage. Old outcomes remain accessible on demand."""
from __future__ import annotations

import re
from typing import Any, Mapping

OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
TEST_STATUS = {"succeeded": "passed", "failed": "failed", "timed_out": "failed", "start_failed": "failed", "cancelled": "blocked"}
REVIEW_STATUS = {"APPROVED": "passed", "CHANGES_REQUESTED": "failed", "REJECTED": "failed", "BLOCKED": "blocked"}


def _execution_key(execution: dict, artifacts: dict) -> str:
    snapshot = execution["metadata"].get("configuration_snapshot") or {}
    name = snapshot.get("execution_id") or str(execution.get("external_id") or "").removeprefix("invoke-")
    selection = artifacts.get(f"implementation-selection-{name}")
    return (selection["payload"].get("attempt_execution_id") or name) if selection else name


def projection(task: Mapping[str, Any], *, history: bool = False) -> dict:
    evidence = task["evidence"]
    rows = task["attempts"]
    rounds = evidence["rounds"]
    start = rounds[-1] if rounds else 1
    used = sum(row["attempt_number"] >= start for row in rows)
    artifacts = {a["id"]: a for a in evidence["artifacts"]}
    trees = {w["execution_id"]: w for w in evidence["worktrees"]}
    executions = {e["id"]: e for e in evidence["executions"]}
    contract = task["contract"].get("execution_api", {}).get("task", {})
    required = {t["test_id"] for t in contract.get("required_tests", []) if t.get("required")}
    candidates, sha_by_attempt, last_verified = {}, {}, None
    current = rows[-1] if used and task["state"] not in ("READY", "RUNNING", "DRAFT") else None
    for row in rows:
        attempt = row["attempt_number"]
        writes = [e for e in executions.values() if e["task_attempt_id"] == row["id"] and e["role"] in ("implement", "revise")]
        if not writes:
            continue
        writer = writes[-1]
        key = _execution_key(writer, artifacts)
        tree = trees.get(key)
        sha = writer.get("output_sha")
        if (writer["status"] != "succeeded" or not OID.fullmatch(str(sha)) or not tree or not tree.get("branch")
                or tree["role"] not in ("implement", "revise") or row["status"] != "COMPLETED"):
            continue
        candidate = {"sha": sha, "branch": tree["branch"], "attempt_number": attempt, "execution_id": key}
        report = artifacts.get(f"verification-{key}")
        if report and report["git_sha"] != sha:
            continue
        sha_by_attempt[attempt] = sha
        candidates[attempt] = candidate
        if report and report["payload"].get("passed") is True:
            last_verified = candidate

    # The writer finishes BEFORE verification. The next attempt starts a new evidence window.
    until = {a["id"]: b["started_at"] for a, b in zip(rows, rows[1:])}

    def gates(row, candidate):
        sha, key = candidate["sha"], candidate["execution_id"]
        base = {"candidate_sha": sha, "attempt_number": row["attempt_number"]}
        report = artifacts.get(f"verification-{key}")
        suites = {"candidate": ((report or {}).get("payload") or {}).get("suite_summary", {}).get("suites", {})}
        integration = artifacts.get(f"integration-suite-{row['id']}")
        if integration and integration["git_sha"] == sha:
            suites["integration"] = integration["payload"]["details"]["suites"]
        reruns = {(a["stage"], a["payload"].get("test_id")): a for a in artifacts.values()
                  if a["kind"] == "flaky_test" and a["git_sha"] == sha and a["created_at"] >= row["started_at"]
                  and (row["id"] not in until or a["created_at"] < until[row["id"]])}
        result, checked = [], set()
        for test in evidence["tests"]:
            if test["candidate_sha"] != sha or test["created_at"] < row["started_at"]:
                continue
            if row["id"] in until and test["created_at"] >= until[row["id"]]:
                continue
            name, stage = test["test_id"], test["stage"]
            if stage == "candidate":
                checked.add(name)
            gate = {**base, "gate": f"test:{name}", "command_id": name, "stage": stage, "required": True,
                    "exit_code": test["exit_code"], "status": TEST_STATUS.get(test["status"], "blocked")}
            if item := suites.get(stage, {}).get(name):
                gate.update({k: item[k] for k in ("runner", "collected", "skipped", "passed") if item.get(k) is not None})
                if not item["exercised"]:
                    gate["status"] = "failed"
            if rerun := reruns.get((stage, name)):
                gate.update(rerun=rerun["payload"]["verdict"], runs=rerun["payload"]["attempts"], report_sha256=rerun["sha256"])
            result.append(gate)
        for name in sorted(required - checked):
            result.append({**base, "gate": f"test:{name}", "command_id": name, "stage": "candidate",
                           "required": True, "status": "not_run"})
        if report:
            result.append({**base, "gate": "verification", "stage": "candidate",
                           "status": "passed" if report["payload"].get("passed") else "failed", "report_sha256": report["sha256"]})
        review_gate = {**base, "gate": "review", "stage": "review", "status": "not_run"}
        for review in evidence["reviews"]:
            reviewer = executions.get(review["execution_id"])
            if (review["candidate_sha"] != sha or not reviewer or reviewer["role"] != "review"
                    or reviewer["task_attempt_id"] != row["id"] or reviewer["status"] != "succeeded"):
                continue
            slot = _execution_key(reviewer, artifacts)
            selected = (artifacts.get(f"review-selection-{slot}") or {}).get("payload", {})
            review_gate.update(status=REVIEW_STATUS.get(review["verdict"], "blocked"), reviewer=reviewer["provider"],
                               verdict=review["verdict"], fallback=bool(selected.get("fallover_from") or selected.get("skipped")),
                               review_id=review["id"])
        return [*result, review_gate]

    active = candidates.get(current["attempt_number"]) if current else None
    status = ("available" if active else "building" if task["state"] in {"READY", "RUNNING", "SELF_TEST"}
              else "unknown" if used else "none")
    return {
        "used": used, "candidate": active, "candidate_status": status, "sha_by_attempt": sha_by_attempt,
        "last_verified": last_verified, "gates": gates(current, active) if active else [],
        "allowance": {"lifetime_attempts": len(rows), "revision_attempts": used, "feedback_revision": len(rounds),
                      "retries_remaining": max(0, task["max_retries"] - task["retry_count"])},
        "history": [
            {"attempt_number": row["attempt_number"], "candidate": candidate,
             "gates": gates(row, candidate) if candidate else []}
            for row in rows for candidate in (candidates.get(row["attempt_number"]),)
        ] if history else [],
    }
