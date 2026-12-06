"""Where a review worker's report goes.

A review checkout is read-only except ``.orchid/`` (``WorktreeManager.make_execution_read_only`` skips it). The checkout's
own contents are the candidate's tree, so no fixed path in it is safe as a report destination: a repository can track a
file, a directory or a symlink at any name, ``.orchid/worker-output.json`` included. Each review dispatch therefore reserves
a fresh directory the supervisor itself creates (``.orchid/report-<random>/``, exclusive ``mkdir`` through a no-follow
handle on a real ``.orchid`` directory) and the report is written inside it. The reserved path is persisted with the
invocation (``provider_invocation.output_path``), and recovery reads it from there instead of recomputing it.

Implementation and revision reports stay at the ticket's ``required_report.relative_path``.
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

REVIEW_WRITABLE_DIR = ".orchid"
REVIEW_REPORT_NAME = "worker-output.json"
_PREFIX = "report-"


class ReviewReportDestinationError(RuntimeError):
    """The review checkout offers no supervisor-controlled place for the report (``.orchid`` is not a real directory)."""

    code = "review_report_destination_unavailable"


def unreserved_review_report_path(worktree: Path) -> Path:
    """A report path for a review request that is never dispatched (a recovery placeholder). Nothing is created; the
    name is random, so it names no repository entry."""

    return Path(worktree) / REVIEW_WRITABLE_DIR / f"{_PREFIX}{secrets.token_hex(16)}" / REVIEW_REPORT_NAME


def reserve_review_report(worktree: Path) -> Path:
    """Create a fresh, empty, supervisor-owned directory under the checkout's ``.orchid/`` and return the report path in it.

    ``.orchid`` must be a real directory (never a symlink or a file the repository tracks there); the new directory is
    created exclusively with a random name, so it cannot be an existing repository entry or an alias of one."""

    orchid = Path(worktree) / REVIEW_WRITABLE_DIR
    try:
        handle = os.open(orchid, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise ReviewReportDestinationError(f"{REVIEW_WRITABLE_DIR} is not a real directory in the review checkout") from None
    try:
        name = f"{_PREFIX}{secrets.token_hex(16)}"
        try:
            os.mkdir(name, 0o700, dir_fd=handle)
            status = os.stat(name, dir_fd=handle, follow_symlinks=False)
        except OSError:
            raise ReviewReportDestinationError("the review report directory could not be created") from None
        if not stat.S_ISDIR(status.st_mode) or status.st_uid != os.getuid():
            raise ReviewReportDestinationError("the review report directory is not supervisor-owned")
    finally:
        os.close(handle)
    # ``.orchid`` is a real directory, so this resolves only the checkout's own location (as ``ProviderRequest`` does).
    return orchid.resolve() / name / REVIEW_REPORT_NAME
