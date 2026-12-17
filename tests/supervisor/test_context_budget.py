"""Repository contents must leave room for the final manifest, including later omissions."""
import hashlib
import json

import pytest

from supervisor.context import ContextBuildError, ContextBuilder


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def build(monkeypatch, files, limit, *, objective="", **extra):
    def git(repo, command, *args):
        if command == "ls-tree":
            return "\n".join(files)
        return files[args[-1].split(":", 1)[1]]

    builder = ContextBuilder(max_bytes=limit)
    monkeypatch.setattr(builder, "_git", git)
    task = {"objective": objective, "repo_path": ".", "base_sha": "abc", "owned_files": ["**"],
            "frozen_interfaces": [], "required_tests": []}
    return builder.build(task, manifest_id="ctx-exec-T-28-r1-1", extra=extra)


def test_broad_scope_reserves_manifest_and_omissions(monkeypatch):
    files = {f"src/{i:02}.py": "a" * 4000 for i in range(46)}
    files["z/AGENTS.md"] = "instructions"
    packet = build(monkeypatch, files, 65536, mock_plan={})
    assert packet == build(monkeypatch, dict(reversed(list(files.items()))), 65536, mock_plan={})
    assert len(encoded(packet)) == packet["context_bytes"] <= 65536
    manifest = packet["context_manifest"].copy()
    digest = manifest.pop("sha256")
    assert digest == hashlib.sha256(encoded(manifest)).hexdigest()
    assert manifest["omissions"]
    assert packet["contents"][0]["source"] == "repo:z/AGENTS.md"
    assert [item["source"] for item in manifest["items"]] == [c["source"] for c in packet["contents"]]
    assert sorted(i["source"] for i in manifest["items"] + manifest["omissions"]) == sorted("repo:" + n for n in files)


def test_exact_fit_overflow_and_mandatory_failure(monkeypatch):
    files = {"source": 'λ"\\' * 300}
    size = build(monkeypatch, files, 65536)["context_bytes"]
    assert build(monkeypatch, files, size)["contents"]
    assert not build(monkeypatch, files, size - 1)["contents"]
    with pytest.raises(ContextBuildError, match="mandatory task context"):
        build(monkeypatch, files, 1024, operator_feedback="x" * 1500)


def test_many_oversized_files_do_not_exhaust_budget_with_paths(monkeypatch):
    files = {f"{i}.txt": "x" * 5000 for i in range(100)}
    files["z.py"] = "ok"
    packet = build(monkeypatch, files, 1400)
    assert len(encoded(packet)) <= 1400
    assert [c["source"] for c in packet["contents"]] == ["repo:z.py"]
    assert packet["context_manifest"]["omissions"] == [{"source": "repo", "reason": "omitted_100_files"}]


def test_explicit_objective_path_precedes_unrelated_files(monkeypatch):
    files = {"a.txt": "a" * 850, "z.py": "z" * 850}
    packet = build(monkeypatch, files, 1700, objective="Fix z.py")
    assert [c["source"] for c in packet["contents"]] == ["repo:z.py"]
