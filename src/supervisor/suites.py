"""Recognize test invocations and interpret the pinned runner's terminal summary.

Classification never grants permission. The exact original argv must pass the project policy.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

_NO_RUN = {"--collect-only", "--collectonly", "--co", "--help", "-h", "--version", "--listTests",
           "-list", "--list", "--no-run", "--dry-run", "--showConfig", "--test-only", "--setup-only",
           "--fixtures", "--fixtures-per-test", "--markers", "--trace-config", "--durations-only"}


def runner(command: Sequence[str]) -> str | None:
    if not command or any(arg.split("=", 1)[0] in _NO_RUN for arg in command[1:]):
        return None
    name, *args = command
    name = Path(name).name
    if name == "uv" and args[:1] == ["run"]:
        args = args[1:]
        while args and args[0] in {"--frozen", "--locked", "--offline", "--no-sync", "--no-project"}:
            args = args[1:]
        if not args or Path(args[0]).name == "uv":
            return None
        return runner(args) if Path(args[0]).name == "pytest" or Path(args[0]).name.startswith("python") else None
    if re.fullmatch(r"python(?:[23](?:\.\d+)?)?", name) and args[:1] == ["-m"] and args[1:2] in (["pytest"], ["unittest"]):
        return args[1]
    if name in {"pytest", "vitest", "jest"}:
        return name
    if name == "node" and args[:1] == ["--test"]:
        return "node"
    if name in {"npm", "pnpm", "yarn", "bun"} and (args[:1] == ["test"] or args[:2] == ["run", "test"]):
        return "javascript"
    if name in {"go", "cargo"} and args[:1] == ["test"]:
        return name
    return None


def evidence(row: Mapping[str, Any]) -> dict[str, Any] | None:
    kind = runner(row["command"])
    if not kind:
        return None
    chunks = []
    for key in ("stdout_path", "stderr_path"):
        if not row.get(key):
            continue
        try:
            with Path(row[key]).open("rb") as stream:
                stream.seek(0, 2)
                stream.seek(max(0, stream.tell() - 65536))
                chunks.append(stream.read(65536).decode("utf8", "replace"))
        except OSError:
            continue
    return summary(kind, "\n".join(chunks), row.get("exit_code"))


def _go_counts(text: str) -> tuple[int, int, int]:
    """Count leaf results in completed packages. Go reports 'ok' even for all-skipped packages."""
    events = []
    complete = set()
    package_index = 0
    for line in text.splitlines():
        if line.startswith("{"):
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict) or not isinstance(event.get("Package"), str):
                continue
            package = event["Package"]
            action = event.get("Action")
            name = event.get("Test")
            if isinstance(name, str) and name and action in ("pass", "skip", "fail"):
                events.append((package, name, action))
            elif action == "pass" and name is None:
                complete.add(package)
        elif match := re.match(r"^[ \t]*--- (PASS|SKIP|FAIL): (\S+) \(", line):
            events.append((package_index, match[2], match[1].lower()))
        elif re.match(r"^ok\s+\S+", line):
            if "[no tests" not in line:
                complete.add(package_index)
            package_index += 1

    # A parent with only skipped subtests can itself report PASS.
    parents = {(pkg, name.rpartition("/")[0]) for pkg, name, _ in events if "/" in name}
    leaves = [action for pkg, name, action in events if pkg in complete and (pkg, name) not in parents]
    return leaves.count("pass"), leaves.count("skip"), len(complete)


def summary(kind: str, text: str, exit_code: int | None) -> dict[str, Any]:
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    def matches(pattern: str) -> list[int]:
        return [int(v) for v in re.findall(pattern, text, flags=re.I | re.M)]

    passed = skipped = collected = None
    if kind == "unittest":
        counts = matches(r"^Ran (\d+) tests?\b")
        if counts:
            collected = counts[-1]
            text = re.split(r"^Ran \d+ tests?\b", text, flags=re.M)[-1]
            skipped = sum(matches(r"\b(?:skipped|expected failures)=(\d+)"))
            passed = max(0, collected - skipped) if re.search(r"^OK(?:\s|$)", text, re.M) else 0
    elif kind == "pytest":
        lines = [line for line in text.splitlines() if re.search(r"\b\d+ (?:passed|failed|skipped|xfailed|deselected)\b", line)]
        text = lines[-1] if lines else ""
        passed = sum(matches(r"(\d+) passed\b"))
        skipped = sum(matches(r"(\d+) (?:skipped|xfailed)\b"))
        collected = passed + skipped + sum(matches(r"(\d+) (?:failed|error|xpassed)"))
    elif kind == "cargo":
        passed = sum(matches(r"^test result: ok\. (\d+) passed"))
        skipped = sum(matches(r"\b(\d+) ignored\b"))
        collected = passed + skipped + sum(matches(r"\b(\d+) failed\b"))
    elif kind == "go":
        passed, skipped, packages = _go_counts(text)
        return {"runner": kind, "passed": passed, "skipped": skipped, "collected": None, "packages": packages,
                "exit_code": exit_code, "exercised": bool(passed) and exit_code == 0}
    else:
        # node:test (TAP or spec), Jest, Vitest, Mocha and Bun.
        summaries = [s for s in text.splitlines() if re.match(r"^\s*Tests(?::|\s)", s)]
        if summaries:
            text = summaries[-1]
        passed = sum(matches(r"^(?:#|ℹ)\s+pass\s+(\d+)\b")) or sum(matches(r"\b(\d+) (?:passed|passing|pass)\b"))
        skipped = sum(matches(r"^(?:#|ℹ)\s+skipped\s+(\d+)\b")) or sum(matches(r"\b(\d+) (?:skipped|pending|skip)\b"))
        counts = matches(r"^(?:#|ℹ)\s+tests\s+(\d+)\b")
        collected = counts[-1] if counts else passed + skipped
    return {"runner": kind, "passed": passed, "skipped": skipped, "collected": collected, "exit_code": exit_code,
            "exercised": bool(passed) and exit_code == 0}


def eligibility(tests, policy, *, require_policy=False) -> str | None:
    """Validate each required test unchanged. Wrappers do not inherit the inner command's grant."""
    from .verification import GO_SUITE
    if policy is None and require_policy:
        return "verification_unavailable: configure the project's exact required test command and timeout"
    authorized = []
    for test in tests:
        if not test.get("required", True):
            continue
        command = tuple(test["command"])
        if policy and (command not in policy.test_commands or test.get("timeout_seconds", 0) > policy.max_runtime_seconds):
            return f"verification_unavailable: authorize the exact command and runtime for {test['test_id']} or keep local"
        authorized.append(command)
    if any(runner(command) for command in authorized):
        return None
    if policy and GO_SUITE in policy.test_commands and any(cmd and cmd[0] == "gofmt" for cmd in authorized):
        return None
    return "verification_unavailable: authorize a behavioral suite with a test summary or keep local"


def gate(tests, results) -> dict:
    """Require every selected behavioral suite to exercise tests, including after a restart."""
    required = {test["test_id"] for test in tests if test["required"]}
    details = {row["test_id"]: item for row in results if (item := evidence(row)) is not None}
    missing = required - {row["test_id"] for row in results}
    expected = {test["test_id"] for test in tests if test["required"] and runner(test["command"])}
    return {"name": "behavioral_suite", "passed": bool(expected) and not missing and expected <= details.keys()
            and all(details[k]["exercised"] for k in expected),
            "details": {"suites": details, "missing": sorted(missing)}}
