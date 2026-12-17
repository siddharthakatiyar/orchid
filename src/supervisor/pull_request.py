"""Publish the approved commit to a stable GitHub pull request branch."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from git.mirror import MirrorError, normalize_repo_url, select_github_identity

_GITHUB_CREDENTIALS = {"CREDENTIALS_DIRECTORY", "ORCHID_GITHUB_CREDENTIAL_REPO", "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
_HEAD_UPDATE_TIMEOUT = 10.0
_HEAD_POLL_INTERVAL = 1.0
_GIT_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_BRANCH = re.compile(r"(?!-)(?!.*\.\.)[A-Za-z0-9._/-]{1,255}")  # execution-api.v1 branch_name


class PullRequestError(RuntimeError):
    """A retryable publication failure. The message contains no child output."""


def worker_environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in _GITHUB_CREDENTIALS}


def publish(
    repo_path: Path,
    task: Mapping[str, Any],
    *,
    candidate: str,
    previous: Mapping[str, Any] | None,
    timeout: float,
    active: Callable[[], bool],
) -> dict[str, Any] | None:
    """Return verified GitHub metadata, or pause at a command boundary."""

    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("GIT_TRACE", "ORCHID_")) and key not in {"GH_DEBUG", "GH_FORCE_TTY", "GIT_CURL_VERBOSE"}
    }
    env.update(GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", SSH_ASKPASS="true")
    git = ("git", "-C", str(repo_path))

    def run(operation: str, *argv: str, deadline: float | None = None) -> str:
        command_timeout = timeout if deadline is None else min(timeout, deadline - time.monotonic())
        if command_timeout <= 0:
            raise PullRequestError(f"{operation} timed out")
        try:
            process = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, errors="replace", env=env, start_new_session=True,
            )
        except OSError:
            raise PullRequestError(f"{operation} could not start") from None
        with process:
            try:
                output, _ = process.communicate(timeout=command_timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                raise PullRequestError(f"{operation} timed out") from None
        if process.returncode:
            raise PullRequestError(f"{operation} failed (exit {process.returncode})")
        return output

    try:
        remote = normalize_repo_url(run("reading origin", *git, "config", "--get-all", "remote.origin.url").strip())
    except ValueError:
        raise PullRequestError("origin must be a single GitHub repository URL") from None
    if remote.host != "github.com" or len(remote.path.split("/")) != 2:
        raise PullRequestError("origin must be a github.com repository")
    try:
        select_github_identity(remote, env)
    except MirrorError as error:
        raise PullRequestError(str(error)) from None
    if not (env.get("GH_TOKEN") or env.get("GITHUB_TOKEN")):
        raise PullRequestError("set GH_TOKEN or GITHUB_TOKEN for GitHub publication")
    if not _GIT_OID.fullmatch(candidate):
        raise PullRequestError("approved commit is not a full Git object ID")

    owner = remote.path.split("/")[0]
    branch = f"orchid/{task['task_id']}"
    base = str(task["default_branch"])
    ref = f"refs/heads/{branch}"
    if base == branch:
        raise PullRequestError("publication branch matches the target branch")
    endpoint = f"repos/{remote.path}/pulls"

    def api(operation: str, method: str, resource: str, *args: str, deadline: float | None = None) -> Any:
        output = run(operation, "gh", "api", "--hostname", "github.com", "--method", method, resource, *args,
                     deadline=deadline)
        try:
            return json.loads(output)
        except ValueError:
            raise PullRequestError(f"{operation} returned invalid JSON") from None

    def lookup(*, deadline: float | None = None) -> dict[str, Any] | None:
        rows = api("looking up the pull request", "GET", endpoint, "-f", f"head={owner}:{branch}",
                   "-f", f"base={base}", "-f", "state=all", "-F", "per_page=2", deadline=deadline)
        if not isinstance(rows, list) or len(rows) > 1:
            raise PullRequestError("pull request lookup did not identify a unique result")
        return metadata(rows[0], deadline=deadline) if rows else None

    def metadata(row: Any, *, deadline: float | None = None) -> dict[str, Any]:
        try:
            number = row["number"]
            sha = row["head"]["sha"]
            draft = row["draft"]
            expected_url = f"https://github.com/{remote.path}/pull/{number}"
            if (type(number) is not int or number < 1 or not _GIT_OID.fullmatch(sha)
                    or type(draft) is not bool or row["html_url"].lower() != expected_url.lower()
                    or row["head"]["ref"] != branch or row["base"]["ref"] != base
                    or row["head"]["repo"]["full_name"].lower() != remote.path.lower()
                    or row["state"] not in {"open", "closed"}):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError):
            raise PullRequestError("GitHub did not return a matching pull request") from None
        if row["state"] == "closed":
            # List results omit merge metadata. Query the matching PR by number.
            detail = api("reading the closed pull request", "GET", f"{endpoint}/{number}", deadline=deadline)
            merged = isinstance(detail, dict) and (detail.get("merged") is True or bool(detail.get("merged_at")))
            raise PullRequestError(f"pull request #{number} is {'merged' if merged else 'closed'}")
        return {"url": expected_url, "number": number, "branch": branch, "head_sha": sha, "draft": draft}

    def previous_base() -> str | None:
        """The base branch the previously published pull request targets, when it can be read and is a plain branch
        name (it goes into the task's reason). A task published before each task kept its own branch may have opened
        it against another branch than the one it targets now."""

        number = previous.get("number") if previous is not None else None
        if type(number) is not int or number < 1:
            return None
        try:
            detail = api("reading the previous pull request", "GET", f"{endpoint}/{number}")
            old = detail["base"]["ref"]
        except (PullRequestError, KeyError, TypeError):
            return None
        return old if isinstance(old, str) and _BRANCH.fullmatch(old) else None

    if not active():
        return None
    existing = lookup()
    if previous is not None and (existing is None or existing["url"].lower() != str(previous["url"]).lower()):
        old_base = previous_base() if existing is None else None
        if old_base is not None and old_base != base:
            raise PullRequestError(
                f"pull request #{previous['number']} targets {old_base}, not this task's branch {base} (it was opened "
                "before each task kept its own branch); cancel the task and submit it again"
            )
        raise PullRequestError("the previously published pull request is unavailable")
    if not active():
        return None

    # An empty lease requires a new branch. Only the durable prior SHA can authorize rewriting
    # a published branch. Git also accepts a no-op push when a previous run already pushed this SHA.
    expected_head = previous["head_sha"] if previous else ""
    if remote.canonical.startswith("ssh:"):
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    run("pushing the task branch", *git, "-c", "credential.helper=",
        "-c", "credential.https://github.com.helper=!gh auth git-credential",
        "-c", "http.followRedirects=false", "-c", "push.recurseSubmodules=no",
        "push", "--no-follow-tags", "--no-verify", f"--force-with-lease={ref}:{expected_head}",
        "--", remote.canonical, f"{candidate}:{ref}")

    if not active():
        return None
    if existing is None:
        pr = metadata(api("opening the pull request", "POST", endpoint, "-f", f"head={branch}", "-f", f"base={base}",
                          "-f", f"title=Orchid task {task['task_id']}",
                          "-f", f"body=Published by Orchid after validation for task `{task['task_id']}`."))
        if pr["head_sha"] == candidate:
            return pr
        number = pr["number"]
    else:
        number = existing["number"]

    # GitHub may reflect a successful push in the pull request head asynchronously.
    deadline = time.monotonic() + _HEAD_UPDATE_TIMEOUT
    while active():
        if time.monotonic() >= deadline:
            raise PullRequestError("the pull request does not yet point at the approved commit")
        updated = lookup(deadline=deadline)
        if updated is not None:
            if updated["number"] != number:
                raise PullRequestError("the pull request changed during publication")
            if updated["head_sha"] == candidate:
                return updated
        time.sleep(min(_HEAD_POLL_INTERVAL, max(0, deadline - time.monotonic())))
    return None
