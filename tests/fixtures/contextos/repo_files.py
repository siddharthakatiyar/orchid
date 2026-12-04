"""The small git repository the recorded ContextOS packet was generated from (reproducible commit id)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REMOTE_URL = "https://example.com/orchid/fixture.git"
PROJECT_IDENTITY = "remote:v1:example.com/orchid/fixture"
REQUEST_QUERY = "how are refresh tokens rotated"

FILES = {
    "src/auth.py": '''"""Token rotation helpers."""


def rotate_refresh_token(store, user_id):
    """Rotate the refresh token for a user and revoke the old one."""
    old = store.get(user_id)
    new = store.issue(user_id)
    store.revoke(old)
    return new


def validate_token(store, token):
    return store.exists(token)
''',
    "src/billing.py": '''def compute_invoice_total(lines):
    return sum(line["qty"] * line["price"] for line in lines)
''',
    "docs/README.md": "# Demo\n\nRefresh tokens are rotated on every use.\n",
}

_ENV = {
    "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.com", "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.com", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
}


def make_fixture_repo(path: Path) -> str:
    """Create the repository and return its (reproducible) commit id."""

    path.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **_ENV}

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(path), *args], env=env, check=True, text=True, capture_output=True).stdout.strip()

    git("init", "-q", "-b", "main")
    for name, text in FILES.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
    git("add", "-A")
    git("commit", "-q", "-m", "fixture")
    git("remote", "add", "origin", REMOTE_URL)
    return git("rev-parse", "HEAD")
