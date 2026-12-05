"""Optional: list merged PRs of a GitHub repository as a task list (needs a token; never run by the tests' network).

The output is a draft: ``type`` is guessed from labels and the title, and every PR needs the repo cloned locally so
``merge_sha`` resolves. Review it before running. Only title, body and merge commit are fetched, never the diff.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any, Callable

from . import TASKS_SCHEMA
from .gitutil import BenchError

Fetch = Callable[[str, str], Any]


def _fetch(url: str, token: str) -> Any:
    request = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "orchid-bench",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 (https api.github.com only)
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise BenchError(f"GitHub API returned HTTP {error.code} for {url}") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise BenchError(f"GitHub API request failed for {url}: {error}") from None


def guess_type(title: str, labels: list[str]) -> str:
    text = " ".join([title, *labels]).lower()
    for kind, words in (("bugfix", r"\b(fix|bug|hotfix|regression)\b"), ("refactor", r"\b(refactor|cleanup|rename)\b"),
                        ("migration", r"\b(migrat|schema)\w*"), ("config", r"\b(config|bump|dependenc|upgrade|deps)\w*"),
                        ("feature", r"\b(feat|add|support|implement|new)\w*")):
        if re.search(words, text):
            return kind
    return "unknown"


def list_merged_prs(repo: str, token: str, *, limit: int = 50, local_repo: str = ".",
                    fetch: Fetch = _fetch) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise BenchError("repo must look like owner/name")
    prs: list[dict[str, Any]] = []
    page = 1
    while len(prs) < limit:
        batch = fetch(f"https://api.github.com/repos/{repo}/pulls?state=closed&sort=updated&direction=desc"
                      f"&per_page=100&page={page}", token)
        if not batch:
            break
        for pull in batch:
            if not pull.get("merged_at") or not pull.get("merge_commit_sha"):
                continue
            labels = [label["name"] for label in pull.get("labels", [])]
            prs.append({"pr": str(pull["number"]), "title": pull["title"], "body": pull.get("body") or "",
                        "merge_sha": pull["merge_commit_sha"], "type": guess_type(pull["title"], labels)})
            if len(prs) >= limit:
                break
        page += 1
    return {"schema_version": TASKS_SCHEMA, "defaults": {"repo": local_repo}, "prs": prs}
