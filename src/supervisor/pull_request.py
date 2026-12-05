"""Publish the approved commit to a stable GitHub pull request branch."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from git.mirror import normalize_repo_url

_GITHUB_CREDENTIALS = {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
_GIT_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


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
    if not (env.get("GH_TOKEN") or env.get("GITHUB_TOKEN")):
        raise PullRequestError("set GH_TOKEN or GITHUB_TOKEN for GitHub publication")
    env.update(GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", SSH_ASKPASS="true")
    git = ("git", "-C", str(repo_path))

    def run(operation: str, *argv: str) -> str:
        try:
            process = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, errors="replace", env=env, start_new_session=True,
            )
        except OSError:
            raise PullRequestError(f"{operation} could not start") from None
        with process:
            try:
                output, _ = process.communicate(timeout=timeout)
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
    if not _GIT_OID.fullmatch(candidate):
        raise PullRequestError("approved commit is not a full Git object ID")

    owner = remote.path.split("/")[0]
    branch = f"orchid/{task['task_id']}"
    base = str(task["default_branch"])
    ref = f"refs/heads/{branch}"
    if base == branch:
        raise PullRequestError("publication branch matches the target branch")
    endpoint = f"repos/{remote.path}/pulls"

    def api(operation: str, method: str, *args: str) -> Any:
        output = run(operation, "gh", "api", "--hostname", "github.com", "--method", method, endpoint, *args)
        try:
            return json.loads(output)
        except ValueError:
            raise PullRequestError(f"{operation} returned invalid JSON") from None

    def lookup() -> dict[str, Any] | None:
        rows = api("looking up the pull request", "GET", "-f", f"head={owner}:{branch}",
                   "-f", f"base={base}", "-f", "state=all", "-F", "per_page=2")
        if not isinstance(rows, list) or len(rows) > 1:
            raise PullRequestError("pull request lookup did not identify a unique result")
        return metadata(rows[0]) if rows else None

    def metadata(row: Any) -> dict[str, Any]:
        try:
            number = row["number"]
            sha = row["head"]["sha"]
            draft = row["draft"]
            expected_url = f"https://github.com/{remote.path}/pull/{number}"
            if (type(number) is not int or number < 1 or not _GIT_OID.fullmatch(sha)
                    or type(draft) is not bool or row["html_url"].lower() != expected_url.lower()
                    or row["head"]["ref"] != branch or row["base"]["ref"] != base
                    or row["head"]["repo"]["full_name"].lower() != remote.path.lower()
                    or row["state"] != "open"):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError):
            raise PullRequestError("GitHub did not return a matching open pull request") from None
        return {"url": expected_url, "number": number, "branch": branch, "head_sha": sha, "draft": draft}

    if not active():
        return None
    existing = lookup()
    if previous is not None and (existing is None or existing["url"].lower() != str(previous["url"]).lower()):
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
        pr = metadata(api("opening the pull request", "POST", "-f", f"head={branch}", "-f", f"base={base}",
                          "-f", f"title=Orchid task {task['task_id']}",
                          "-f", f"body=Published by Orchid after validation for task `{task['task_id']}`."))
    else:
        updated = lookup()
        if updated is None or updated["number"] != existing["number"]:
            raise PullRequestError("the pull request changed during publication")
        pr = updated
    if pr["head_sha"] != candidate:
        raise PullRequestError("the pull request does not yet point at the approved commit")
    return pr
