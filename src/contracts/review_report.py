"""Where a review worker's report goes: a supervisor-owned directory outside every worktree.

A review checkout holds the candidate's tree, so no path in it is a safe report destination: the repository can track a
file, a directory or a symlink at any name (``.orchid`` included, possibly pointing outside the checkout), and a reviewer
that can run commands could swap a directory on the path while the report is being written. A review report therefore
never goes into the checkout. Each review dispatch gets a fresh directory the supervisor creates under its own artifact
root (``<artifact_root>/review-reports/orchid-review-<random>/worker-output.json``, every directory ``0700`` and owned by
the supervisor's user). That location is not named in any worker prompt; the adapter writes the validated report there
on the worker's behalf.

``ProviderRequest`` accepts an output path outside the worktree only in this shape (``validate_review_report_path``), and
``write_review_report`` writes it without following a symlink anywhere on the path, so a directory replaced after the
request was built cannot redirect the write.
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

REVIEW_REPORT_ROOT_NAME = "review-reports"
REVIEW_REPORT_DIR_PREFIX = "orchid-review-"
REVIEW_REPORT_NAME = "worker-output.json"


class ReviewReportPathError(ValueError):
    """A review report path is not a supervisor-owned destination."""


class ReviewReportDestinationError(RuntimeError):
    """The supervisor could not create a private review report directory."""

    code = "review_report_destination_unavailable"


def review_report_root(artifact_root: Path) -> Path:
    return Path(artifact_root) / REVIEW_REPORT_ROOT_NAME


def _private_directory(status: os.stat_result) -> bool:
    return stat.S_ISDIR(status.st_mode) and status.st_uid == os.getuid() and not status.st_mode & 0o077


def validate_review_report_path(path: Path) -> Path:
    """Check the shape of a supervisor-owned review report path, returning it normalized.

    The path is absolute and symlink-free (it equals its own resolution), names ``worker-output.json`` in a directory
    called ``orchid-review-<random>`` inside a ``review-reports`` directory, and each of those two directories, once it
    exists, is a real directory owned by this user with no group or other access. A path whose directories do not exist yet
    (a recovery placeholder, never written) passes on its shape alone."""

    raw = Path(path)
    if not raw.is_absolute() or ".." in raw.parts:
        raise ReviewReportPathError("a review report path must be absolute")
    normalized = Path(os.path.normpath(raw))
    if (
        normalized.name != REVIEW_REPORT_NAME
        or not normalized.parent.name.startswith(REVIEW_REPORT_DIR_PREFIX)
        or len(normalized.parent.name) <= len(REVIEW_REPORT_DIR_PREFIX)
        or normalized.parent.parent.name != REVIEW_REPORT_ROOT_NAME
    ):
        raise ReviewReportPathError("a review report path must name a supervisor review report directory")
    if normalized.resolve() != normalized:
        raise ReviewReportPathError("a review report path must not pass through a symlink")
    for directory in (normalized.parent.parent, normalized.parent):
        try:
            status = os.lstat(directory)
        except FileNotFoundError:
            break
        if not _private_directory(status):
            raise ReviewReportPathError("a review report directory must be private to the supervisor")
    return normalized


def is_review_report_path(path: Path | str | None) -> bool:
    if path is None:
        return False
    try:
        validate_review_report_path(Path(path))
    except (ReviewReportPathError, OSError):
        return False
    return True


def _open_directory_no_follow(path: Path) -> int:
    """A descriptor for directory ``path`` opened one component at a time from ``/``, never following a symlink."""

    if not path.is_absolute():
        raise ReviewReportPathError("a review report path must be absolute")
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def unreserved_review_report_path(root: Path) -> Path:
    """A review report path that is never dispatched (a request placeholder). Nothing is created."""

    return Path(root) / f"{REVIEW_REPORT_DIR_PREFIX}{secrets.token_hex(16)}" / REVIEW_REPORT_NAME


def reserve_review_report(root: Path) -> Path:
    """Create a fresh private directory under ``root`` (created ``0700`` when missing) and return the report path in it.

    Every component is opened without following a symlink; ``root`` must be a real directory owned by this user with no
    group or other access, and the new directory is created exclusively with a random name."""

    root = Path(root)
    try:
        parent = _open_directory_no_follow(root.parent)
    except OSError:
        raise ReviewReportDestinationError("the review report root's parent is not a real directory") from None
    try:
        try:
            os.mkdir(root.name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        handle = os.open(root.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError:
        raise ReviewReportDestinationError("the review report root is not a real directory") from None
    finally:
        os.close(parent)
    try:
        if not _private_directory(os.fstat(handle)):
            raise ReviewReportDestinationError("the review report root is not private to the supervisor")
        name = f"{REVIEW_REPORT_DIR_PREFIX}{secrets.token_hex(16)}"
        try:
            os.mkdir(name, 0o700, dir_fd=handle)
            created = os.stat(name, dir_fd=handle, follow_symlinks=False)
        except OSError:
            raise ReviewReportDestinationError("the review report directory could not be created") from None
        if not _private_directory(created):
            raise ReviewReportDestinationError("the review report directory is not private to the supervisor")
    finally:
        os.close(handle)
    return validate_review_report_path(root / name / REVIEW_REPORT_NAME)


def write_review_report(path: Path, data: bytes) -> None:
    """Write ``data`` as a new file at review report ``path``.

    The directory is reached one component at a time without following a symlink and must be private to this user; the
    file is created exclusively (``O_EXCL|O_NOFOLLOW``). A directory replaced by a symlink after the request was built makes
    this fail instead of writing elsewhere."""

    normalized = validate_review_report_path(path)
    directory = _open_directory_no_follow(normalized.parent)
    try:
        if not _private_directory(os.fstat(directory)):
            raise ReviewReportPathError("the review report directory is not private to the supervisor")
        descriptor = os.open(
            normalized.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
    finally:
        os.close(directory)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
