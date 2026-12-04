"""Local bare repositories used as remotes: tests never touch the network."""

from __future__ import annotations

import subprocess
from pathlib import Path

_IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *_IDENTITY, "-C", str(cwd), *args], check=True, capture_output=True, text=True)
    return result.stdout.strip()


class Remote:
    """A bare 'remote' plus a work clone for pushing new commits to it."""

    def __init__(self, base: Path) -> None:
        self.bare = base / "remote.git"
        self.work = base / "work"
        subprocess.run(["git", "init", "--bare", "--quiet", "--initial-branch=main", str(self.bare)], check=True)
        subprocess.run(["git", "clone", "--quiet", str(self.bare), str(self.work)], check=True, capture_output=True)
        git(self.work, "checkout", "-q", "-b", "main")
        self.first = self.commit("a.txt", "one")

    def commit(self, name: str, content: str, branch: str = "main") -> str:
        if git(self.work, "branch", "--show-current") != branch:
            git(self.work, "checkout", "-q", branch)
        (self.work / name).write_text(content, encoding="utf-8")
        git(self.work, "add", name)
        git(self.work, "commit", "-q", "-m", f"add {name}")
        git(self.work, "push", "-q", "--force", "origin", branch)
        return git(self.work, "rev-parse", "HEAD")

    def branch_off(self, branch: str, name: str) -> str:
        """Commit on a side branch that main does not contain."""

        git(self.work, "checkout", "-q", "-B", branch, "main")
        return self.commit(name, "side", branch=branch)

    def delete_branch(self, branch: str) -> None:
        git(self.work, "push", "-q", "origin", "--delete", branch)

    @property
    def url(self) -> str:
        return self.bare.as_uri()
