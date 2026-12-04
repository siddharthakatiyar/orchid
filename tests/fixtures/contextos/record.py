"""Re-record ``packet.json`` with the real ContextOS CLI (a developer tool, never run by the test suite).

    python tests/fixtures/contextos/record.py /path/to/ContextOS-checkout   # built: npm ci && npm run build

It builds the fixture repository from ``repo_files.py`` with fixed identities and dates (so the commit id is
reproducible), registers it in a *temporary* HOME (never the real ~/.contextos), runs ``contextos pack`` and
writes the packet next to this file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from repo_files import REQUEST_QUERY, REMOTE_URL, PROJECT_IDENTITY, make_fixture_repo  # noqa: E402


def main() -> None:
    contextos = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        repo = Path(tmp) / "repo"
        sha = make_fixture_repo(repo)
        env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "CONTEXTOS_SKIP_SETUP": "1", "CONTEXTOS_EMBEDDINGS": "0"}
        register = (
            "const m = await import(process.argv[1] + '/dist/src/core/workspace/registry.js');"
            "const r = new m.WorkspaceRegistry(process.env.HOME + '/.contextos'); r.register(process.argv[2]); r.close();"
        )
        subprocess.run(["node", "--input-type=module", "-e", register, str(contextos), str(repo)], env=env, check=True)
        request = {
            "schema": "contextos.pack.request/v1", "project": PROJECT_IDENTITY, "commit": sha, "query": REQUEST_QUERY,
            "role": "implement", "budget": {"tokens": 2000}, "include": {"facts": False, "links": False, "content": True},
        }
        done = subprocess.run(
            ["node", str(contextos / "dist/bin/contextos.js"), "pack", "-"], input=json.dumps(request), env=env,
            cwd=repo, text=True, capture_output=True, check=True,
        )
        (HERE / "packet.json").write_text(done.stdout, encoding="utf-8")
        (HERE / "request.json").write_text(json.dumps(request, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"recorded commit {sha}")


if __name__ == "__main__":
    main()
