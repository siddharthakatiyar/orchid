"""Managed bare mirrors for remote repositories (``repo_url`` tasks).

Orchid keeps one bare mirror per remote under its durable root::

    <root>/mirrors/<host>/<path>.git

A mirror is fetched immediately before a task is accepted and again before dispatch, and
task worktrees are cut from it at an exact ``base_sha``. Remote branches live under
``refs/remotes/origin/*`` so the ``agent/*`` branches Orchid creates inside the same
repository are never touched by a fetch or prune.

Credentials never reach disk or logs: userinfo is stripped from ``https://`` URLs (use a git
credential helper or ssh keys) and every message that may carry git's stderr is redacted.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .worktree import WorktreeManager, WorktreeRecord

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SCP_LIKE = re.compile(r"^(?:(?P<user>[A-Za-z0-9._-]+)@)?(?P<host>[A-Za-z0-9.-]+):(?P<path>[^/].*)$")
_GIT_OID = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_USERINFO = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]+@")
_FETCH_TIMEOUT_SECONDS = 900
REMOTE_REF_PREFIX = "refs/remotes/origin/"


class MirrorError(RuntimeError):
    """Base error for mirror creation, fetching and verification."""


class InvalidRepoUrlError(MirrorError, ValueError):
    """The repository URL cannot be normalised into a safe mirror location."""


class MirrorFetchError(MirrorError):
    """``git fetch`` against the remote failed."""


class BaseRefMissingError(MirrorError):
    """``base_ref`` does not exist on the remote after the fetch."""


class BaseShaMissingError(MirrorError):
    """``base_sha`` is not in the mirror after the fetch."""


class BaseShaNotReachableError(MirrorError):
    """``base_sha`` exists but is not reachable from ``base_ref``."""


def redact(text: str) -> str:
    """Replace any ``scheme://user:secret@`` userinfo in ``text`` with ``scheme://***@``."""

    return _USERINFO.sub(lambda match: f"{match.group('scheme')}***@", text)


@dataclass(frozen=True)
class NormalizedRepoUrl:
    """A repository URL reduced to the parts Orchid is willing to store and log."""

    canonical: str  # credential-free URL used for fetching, storing and logging
    host: str
    path: str  # no leading slash, no trailing ``.git``

    @property
    def slug(self) -> str:
        """Filesystem- and project-id-safe identifier derived from host and path."""

        return f"{self.host}/{self.path}".replace("/", "-")

    @property
    def mirror_relative(self) -> Path:
        return Path(self.host) / f"{self.path}.git"


def select_github_identity(remote: NormalizedRepoUrl, env: dict[str, str]) -> bool:
    """Select an optional systemd credential for one exact HTTPS repository."""
    repo = os.environ.get("ORCHID_GITHUB_CREDENTIAL_REPO", "")
    if not repo or remote.canonical.casefold() != f"https://github.com/{repo}".casefold():
        return False
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    try:
        token = (Path(directory) / "github-repo").read_text().strip() if directory else ""
    except (OSError, UnicodeError):
        token = ""
    if not token:
        raise MirrorError("configured repository GitHub credential unavailable")
    env.pop("GITHUB_TOKEN", None)
    env["GH_TOKEN"] = token
    return True


def normalize_repo_url(url: str) -> NormalizedRepoUrl:
    """Normalise an https, ssh, scp-like, ``file://`` or absolute-path remote.

    Equivalent spellings (case of the host, a trailing ``.git`` or ``/``, an https userinfo)
    map to one canonical form, hence one mirror.
    """

    raw = url.strip()
    if not raw or any(character.isspace() for character in raw):
        raise InvalidRepoUrlError("repository URL must be a non-empty string without whitespace")
    if raw.startswith("/"):
        return _normalize_local(Path(raw))
    parts = urlsplit(raw)
    if parts.scheme == "file":
        return _normalize_local(Path(unquote(parts.path)))
    if parts.scheme in {"https", "ssh"}:
        host = (parts.hostname or "").lower()
        user = parts.username if parts.scheme == "ssh" else None
        port = parts.port
        path = parts.path
    elif parts.scheme == "" and (match := _SCP_LIKE.match(raw)):
        host, user, port, path = match["host"].lower(), match["user"], None, match["path"]
    else:
        raise InvalidRepoUrlError("repository URL must be https, ssh, git@host:path, file:// or an absolute path")
    path = _clean_path(path)
    _check_segments(host, path)
    authority = host if port is None else f"{host}:{port}"
    host_key = host if port is None else f"{host}-{port}"
    if parts.scheme == "https":
        canonical = f"https://{authority}/{path}"
    else:
        canonical = f"ssh://{user + '@' if user else ''}{authority}/{path}"
    return NormalizedRepoUrl(canonical=canonical, host=host_key, path=path)


def _clean_path(path: str) -> str:
    cleaned = unquote(path).strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[: -len(".git")]
    return cleaned.rstrip("/")


def _check_segments(host: str, path: str) -> None:
    if not host or not _SAFE_SEGMENT.match(host):
        raise InvalidRepoUrlError("repository URL has no usable host")
    segments = path.split("/") if path else []
    if not segments or any(segment in {"", ".", ".."} or not _SAFE_SEGMENT.match(segment) for segment in segments):
        raise InvalidRepoUrlError("repository URL path contains unsupported characters or traversal")


def _normalize_local(path: Path) -> NormalizedRepoUrl:
    resolved = path.resolve(strict=False)
    relative = _clean_path(resolved.as_posix())
    digest = hashlib.sha256(resolved.as_posix().encode()).hexdigest()[:12]
    # Local remotes (tests, air-gapped sources) get a stable, collision-free location.
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", relative).strip("-.") or "repo"
    return NormalizedRepoUrl(canonical=resolved.as_uri(), host="local", path=f"{safe[-60:].lstrip('-.') or 'repo'}-{digest}")


@dataclass(frozen=True)
class MirrorBase:
    """Result of a fetch plus base verification."""

    mirror_path: Path
    repo_url: str  # credential-free canonical URL
    base_ref: str
    base_sha: str


class MirrorStore:
    """Creates, fetches and verifies bare mirrors under ``<root>/mirrors``."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.mirror_root = self.root / "mirrors"
        self.worktree_root = self.root / "worktrees"

    def mirror_path(self, url: str) -> Path:
        return self.mirror_root / normalize_repo_url(url).mirror_relative

    def ensure(self, url: str) -> Path:
        """Create the bare mirror if absent (no network) and return its path."""

        normalized = normalize_repo_url(url)
        path = self.mirror_root / normalized.mirror_relative
        with self._lock(path):
            if not (path / "HEAD").is_file():
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._git(None, "init", "--bare", "--quiet", str(path))
                self._git(path, "remote", "add", "origin", normalized.canonical)
            else:
                self._git(path, "remote", "set-url", "origin", normalized.canonical)
        return path

    def fetch(self, url: str) -> Path:
        """Ensure the mirror exists and bring it up to date with the remote."""

        normalized = normalize_repo_url(url)
        path = self.ensure(url)
        with self._lock(path):
            try:
                env = _git_env()
                scoped = select_github_identity(normalized, env)
                options = ("-c", "credential.helper=", "-c", "credential.https://github.com.helper=!gh auth git-credential",
                           "-c", "http.followRedirects=false") if scoped else ()
                self._git(
                    path,
                    *options,
                    "fetch",
                    "--prune",
                    "--force",
                    "--no-tags",
                    normalized.canonical if scoped else "origin",
                    f"+refs/heads/*:{REMOTE_REF_PREFIX}*",
                    "+refs/tags/*:refs/tags/*",
                    timeout=_FETCH_TIMEOUT_SECONDS, env=env,
                )
            except MirrorError as error:
                raise MirrorFetchError(f"fetch of {normalized.canonical} failed: {error}") from None
        return path

    def prepare_base(self, url: str, base_ref: str, base_sha: str | None = None) -> MirrorBase:
        """Fetch, then resolve ``base_ref`` or verify an explicit ``base_sha``.

        With ``base_sha`` the commit must exist in the mirror after the fetch and be reachable
        from ``base_ref``; otherwise ``base_ref`` is resolved to its current tip.
        """

        normalized = normalize_repo_url(url)
        path = self.fetch(url)
        tip = self._rev_parse(path, f"{REMOTE_REF_PREFIX}{base_ref}")
        if tip is None:
            raise BaseRefMissingError(f"base_ref {base_ref!r} does not exist on {normalized.canonical}")
        if base_sha is None:
            return MirrorBase(path, normalized.canonical, base_ref, tip)
        if not _GIT_OID.fullmatch(base_sha):
            raise BaseShaMissingError("base_sha must be a full git object id")
        if self._rev_parse(path, f"{base_sha}^{{commit}}") is None:
            raise BaseShaMissingError(
                f"base_sha {base_sha} is not present in the mirror of {normalized.canonical} after fetch"
            )
        ancestor = subprocess.run(
            ["git", "-C", str(path), "merge-base", "--is-ancestor", base_sha, tip],
            check=False, capture_output=True, text=True, env=_git_env(),
        )
        if ancestor.returncode != 0:
            raise BaseShaNotReachableError(f"base_sha {base_sha} is not reachable from {base_ref!r}")
        return MirrorBase(path, normalized.canonical, base_ref, base_sha)

    def worktrees(self, url: str) -> WorktreeManager:
        """A ``WorktreeManager`` over the bare mirror, with worktrees kept outside it."""

        normalized = normalize_repo_url(url)
        return WorktreeManager(
            self.mirror_path(url),
            worktree_root=self.worktree_root / normalized.mirror_relative.with_suffix(""),
        )

    def create_task_worktree(
        self, url: str, base_ref: str, base_sha: str | None, *, task_id: str, owner_id: str, domain: str = "implement"
    ) -> tuple[WorktreeRecord, MirrorBase]:
        """Fetch, verify the base, and create the task worktree from the mirror at that sha."""

        base = self.prepare_base(url, base_ref, base_sha)
        record = self.worktrees(url).create_worktree(
            task_id=task_id, owner_id=owner_id, domain=domain, base_sha=base.base_sha
        )
        return record, base

    # -- internals ---------------------------------------------------------------------

    @staticmethod
    def _lock(path: Path):
        return _FileLock(path.parent / f".{path.name}.lock")

    @staticmethod
    def _rev_parse(path: Path, revision: str) -> str | None:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--verify", "--quiet", revision],
            check=False, capture_output=True, text=True, env=_git_env(),
        )
        return result.stdout.strip() or None if result.returncode == 0 else None

    @staticmethod
    def _git(path: Path | None, *args: str, timeout: int = 60, env: dict[str, str] | None = None) -> str:
        command = ["git", *(() if path is None else ("-C", str(path))), *args]
        try:
            result = subprocess.run(
                command, check=False, capture_output=True, text=True, env=env or _git_env(), timeout=timeout
            )
        except subprocess.TimeoutExpired:
            raise MirrorError(f"git {args[0]} timed out after {timeout}s") from None
        if result.returncode != 0:
            raise MirrorError(redact(f"git {args[0]} failed ({result.returncode}): {result.stderr.strip()}"))
        return result.stdout


# Orchid API credentials must never reach git, its credential helpers or its ssh wrappers.
_SECRET_ENV = re.compile(r"^ORCHID_API_TOKEN|^ORCHID_.*(TOKEN|SECRET|PASSWORD)", re.IGNORECASE)


def _git_env() -> dict[str, str]:
    env = {name: value for name, value in os.environ.items() if not _SECRET_ENV.match(name)}
    env["GIT_TERMINAL_PROMPT"] = "0"  # fail instead of prompting for credentials
    env.setdefault("GIT_ASKPASS", "true")
    return env


class _FileLock:
    """Advisory inter-process lock so concurrent fetches of one mirror serialise."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle = None

    def __enter__(self) -> "_FileLock":
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._handle = open(self.path, "a+")
        fcntl.flock(self._handle, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: object) -> None:
        assert self._handle is not None
        fcntl.flock(self._handle, fcntl.LOCK_UN)
        self._handle.close()
