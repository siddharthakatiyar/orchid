"""ContextOS provider: a recorded real packet verified in Python, every tamper rejected, fail closed, opt-in.

``tests/fixtures/contextos/packet.json`` was produced by the real ContextOS CLI (``contextos pack``, v1.3.1,
commit c6d6c87) on the repository built by ``repo_files.make_fixture_repo``; see ``record.py``. The tests use a
tiny fake ``contextos`` executable that prints that packet (or a tampered copy), so no node install is needed.
"""

from __future__ import annotations

import copy
import hashlib
import json
import stat
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from policy import PolicyError, normalize_policy, parse_policy, policy_sha256
from policy.context_provider import ContextProviderSettings
from supervisor.context import ContextBuilder
from supervisor.contextos_provider import (
    ContextOSProvider,
    ContextProviderFailure,
    canonical_json,
    check_packet_text,
    project_identity,
    provider_from_policy,
)
from supervisor.demo import create_demo_fixture

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "contextos"
sys.path.insert(0, str(FIXTURES))
from repo_files import PROJECT_IDENTITY, make_fixture_repo  # noqa: E402

RECORDED: dict[str, Any] = json.loads((FIXTURES / "packet.json").read_text(encoding="utf-8"))
REQUEST: dict[str, Any] = json.loads((FIXTURES / "request.json").read_text(encoding="utf-8"))
COMMIT = REQUEST["commit"]


def reseal(packet: dict[str, Any]) -> str:
    """Re-serialise a (tampered) packet canonically with a fresh, matching digest, so only the semantic check can object."""

    body = {key: value for key, value in packet.items() if key != "digest"}
    packet["digest"] = "sha256:" + hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()
    return canonical_json(packet) + "\n"


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "checkout"
    assert make_fixture_repo(path) == COMMIT  # the recorded packet's commit is reproducible
    return path


def task_for(repo: Path, **overrides: Any) -> dict[str, Any]:
    task = {
        "task_id": "T-1", "repo_path": str(repo), "base_sha": COMMIT,
        "objective": REQUEST["query"], "requirements": [],
        "owned_files": ["src/billing.py"], "frozen_interfaces": [], "required_tests": ["pytest -q"],
    }
    task.update(overrides)
    return task


def settings(binary: str | Path, **overrides: Any) -> ContextProviderSettings:
    values: dict[str, Any] = {"enabled": True, "binary": str(binary), "project": PROJECT_IDENTITY, "token_budget": 2000, "timeout_seconds": 20.0}
    values.update(overrides)
    return ContextProviderSettings(**values)


def fake_cli(tmp_path: Path, packet_text: str | None = None, *, body: str | None = None, name: str = "contextos") -> Path:
    """A stand-in for the contextos binary. Default behaviour: print ``packet_text`` for ``pack -``, exit 0 for ``pack verify``."""

    packet_file = tmp_path / f"{name}.packet"
    packet_file.write_text(packet_text if packet_text is not None else "", encoding="utf-8")
    script = tmp_path / name
    log = tmp_path / f"{name}.log"
    program = body or textwrap.dedent(
        """
        if sys.argv[1:3] == ["pack", "verify"]:
            sys.exit(0)
        sys.stdout.write(open(PACKET, encoding="utf-8").read())
        """
    )
    script.write_text(
        f"#!{sys.executable}\nimport sys\nPACKET = {str(packet_file)!r}\nopen({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        + textwrap.dedent(program),
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def recorded_text() -> str:
    return (FIXTURES / "packet.json").read_text(encoding="utf-8")


def fetch(repo: Path, binary: Path | str, **overrides: Any):
    return ContextOSProvider(settings(binary, **overrides)).fetch(task_for(repo))


# --- happy path -------------------------------------------------------------------------------------------


def test_recorded_packet_is_canonical_in_python_and_verifies(repo: Path) -> None:
    text = recorded_text()
    assert canonical_json(json.loads(text)) + "\n" == text  # Orchid's canonical form matches ContextOS's bytes
    packet, items = check_packet_text(text, REQUEST, repo)
    assert packet["digest"] == RECORDED["digest"]
    assert [(item.path, item.rank, item.tier) for item in items] == [("src/auth.py", 1, "full"), ("src/auth.py", 2, "full")]
    blob = (repo / "src/auth.py").read_bytes()
    assert all(blob[item.start_byte : item.end_byte].decode() == item.content for item in items)


def test_provider_fetches_through_the_cli_and_returns_verified_items(tmp_path: Path, repo: Path) -> None:
    cli = fake_cli(tmp_path, recorded_text())
    result = fetch(repo, cli)
    assert result.ok and len(result.items) == 2
    assert result.diagnostic["pack_digest"] == RECORDED["digest"]
    assert result.diagnostic["verified_items"] == 2
    # The request Orchid sends is exactly the recorded one (read from stdin by ``pack -``).
    assert (tmp_path / "contextos.log").read_text().split() == ["pack", "-"]


def test_cli_verify_can_be_added_and_its_rejection_fails_closed(tmp_path: Path, repo: Path) -> None:
    assert fetch(repo, fake_cli(tmp_path, recorded_text()), cli_verify=True).ok
    rejecting = fake_cli(
        tmp_path, recorded_text(), name="rejecting",
        body='if sys.argv[1:3] == ["pack", "verify"]:\n    print(\'{"ok": false}\')\n    sys.exit(1)\nsys.stdout.write(open(PACKET).read())\n',
    )
    result = fetch(repo, rejecting, cli_verify=True)
    assert not result.ok and result.items == () and result.diagnostic["code"] == "cli_verify_failed"


def test_project_identity_from_configured_value_or_remote_url() -> None:
    task: dict[str, Any] = {}
    assert project_identity(task, ContextProviderSettings(project="my-selector")) == "my-selector"
    for url in (
        "git@github.com:Acme/Api.git",
        "https://user:tok@github.com/Acme/Api/?token=x",
        "ssh://git@github.com:22/Acme/Api.git/",
    ):
        assert project_identity(task, ContextProviderSettings(remote_url=url)) == "remote:v1:github.com/Acme/Api"
    assert project_identity({"repo_url": "https://Example.com:8443/a/b.git"}, ContextProviderSettings()) == "remote:v1:example.com:8443/a/b"
    for bad in ("file:///tmp/x", "not a url", ""):
        with pytest.raises(ContextProviderFailure) as raised:
            project_identity({"repo_url": bad}, ContextProviderSettings())
        assert raised.value.code == "config_invalid"


# --- tamper cases: each is re-sealed with a valid digest, so only Orchid's own checks can reject them --------------


def tampered(mutate) -> str:
    packet = copy.deepcopy(RECORDED)
    mutate(packet)
    return reseal(packet)


TAMPERS = {
    "content": (lambda p: p["items"][0].__setitem__("content", p["items"][0]["content"].replace("revoke", "REVOKE")), "content"),
    "range_out_of_blob": (lambda p: p["items"][0]["range"].__setitem__("endByte", 100000), "range"),
    "range_off_line": (lambda p: p["items"][0]["range"].__setitem__("startByte", 33), "range"),
    "range_lines": (lambda p: p["items"][0]["range"].__setitem__("endLine", 7), "range"),
    "blob_other_file": (lambda p: p["items"][0].__setitem__("blob", "0" * 40), "blob"),
    "file_sha256": (lambda p: p["items"][0].__setitem__("fileSha256", "0" * 64), "file_sha256"),
    "chunk_hash": (lambda p: p["items"][0].__setitem__("chunkHash", "0" * 64), "chunk_hash"),
    "path_missing": (lambda p: p["items"][0].__setitem__("path", "src/nope.py"), "path"),
    "path_traversal": (lambda p: p["items"][0].__setitem__("path", "../etc/passwd"), "schema"),
    "duplicate_chunk": (lambda p: (p["items"].append(copy.deepcopy(p["items"][0])), p["omitted"].__setitem__("candidates", 3)), "duplicate"),
    "duplicate_range": (lambda p: p["items"][1].__setitem__("range", copy.deepcopy(p["items"][0]["range"])), "duplicate"),
    "rank": (lambda p: p["items"][1]["reason"].__setitem__("rank", 5), "rank"),
    "unknown_field": (lambda p: p["items"][0].__setitem__("extra", 1), "schema"),
    "index_view_mode": (lambda p: p.__setitem__("index", {"mode": "view", "viewId": "v", "generation": 1}), "schema"),
    "wrong_commit": (lambda p: p["project"].__setitem__("commit", "1" * 40), "request_mismatch"),
    "request_changed": (lambda p: p["request"].__setitem__("role", "debug"), "request_mismatch"),
    "budget_over": (lambda p: p["budget"].__setitem__("used", 99999), "budget"),
    "omitted_total": (lambda p: p["omitted"].__setitem__("candidates", 9), "budget"),
    "facts_present": (
        lambda p: p["knowledge"]["facts"].append(
            {"id": "f", "content": "x", "scope": "project", "evidence": [{"path": "src/auth.py", "blob": p["items"][0]["blob"], "fileSha256": p["items"][0]["fileSha256"], "chunkHash": "0" * 64}]}
        ),
        "knowledge_unverifiable",
    ),
}


@pytest.mark.parametrize("name", sorted(TAMPERS))
def test_every_tamper_is_rejected_and_yields_no_context(tmp_path: Path, repo: Path, name: str) -> None:
    mutate, code = TAMPERS[name]
    text = tampered(mutate)
    with pytest.raises(ContextProviderFailure) as raised:
        check_packet_text(text, REQUEST, repo)
    assert raised.value.code == code
    result = fetch(repo, fake_cli(tmp_path, text))
    assert not result.ok and result.items == ()
    assert result.diagnostic["status"] == "unavailable" and result.diagnostic["code"] == code


def test_unsealed_edit_and_non_canonical_bytes_are_rejected(repo: Path) -> None:
    edited = recorded_text().replace("rotate_refresh_token", "rotate_refresh_tokeN", 1)
    with pytest.raises(ContextProviderFailure) as raised:
        check_packet_text(edited, REQUEST, repo)
    assert raised.value.code == "digest"
    with pytest.raises(ContextProviderFailure) as raised:
        check_packet_text(json.dumps(RECORDED, indent=2), REQUEST, repo)
    assert raised.value.code == "not_canonical"
    with pytest.raises(ContextProviderFailure) as raised:
        check_packet_text(recorded_text().replace('"ranker":1', '"ranker":1,"ranker":2', 1), REQUEST, repo)
    assert raised.value.code == "output_not_json"  # duplicate keys
    with pytest.raises(ContextProviderFailure) as raised:
        check_packet_text("not json", REQUEST, repo)
    assert raised.value.code == "output_not_json"


def test_packet_for_a_different_commit_than_the_pinned_checkout_is_rejected(repo: Path) -> None:
    other = copy.deepcopy(REQUEST)
    other["commit"] = "2" * 40
    packet = copy.deepcopy(RECORDED)
    packet["request"], packet["project"]["commit"], packet["index"]["commit"] = other, "2" * 40, "2" * 40
    with pytest.raises(ContextProviderFailure) as raised:
        check_packet_text(reseal(packet), other, repo)
    assert raised.value.code == "commit_unavailable"


def test_blob_bytes_are_hashed_against_the_object_id_not_trusted(repo: Path) -> None:
    # A mirror whose object database lies about content cannot be simulated with Git, so check the hashing directly.
    from supervisor import contextos_provider as module

    real = module._git

    def lying_git(repo_path, *args, **kwargs):
        data = real(repo_path, *args, **kwargs)
        return data.replace(b"revoke", b"REVOKE") if args[:2] == ("cat-file", "blob") else data

    original = module._git
    module._git = lying_git
    try:
        with pytest.raises(ContextProviderFailure) as raised:
            check_packet_text(recorded_text(), REQUEST, repo)
    finally:
        module._git = original
    assert raised.value.code == "blob"


# --- failure modes ---------------------------------------------------------------------------------------


def test_missing_binary_fails_closed(tmp_path: Path, repo: Path) -> None:
    result = fetch(repo, tmp_path / "does-not-exist")
    assert result.items == () and result.diagnostic["code"] == "binary_missing"
    assert "no ContextOS context" in result.diagnostic["context"] or "without ContextOS context" in result.diagnostic["context"]


def test_non_executable_binary_fails_closed(tmp_path: Path, repo: Path) -> None:
    plain = tmp_path / "plain"
    plain.write_text("x")
    assert fetch(repo, plain).diagnostic["code"] == "binary_missing"


def test_timeout_fails_closed_and_kills_the_process(tmp_path: Path, repo: Path) -> None:
    marker = tmp_path / "survived"
    slow = fake_cli(tmp_path, body=f"import time\ntime.sleep(2)\nopen({str(marker)!r}, 'w').write('x')\n")
    result = fetch(repo, slow, timeout_seconds=0.5)
    assert result.items == () and result.diagnostic["code"] == "timeout"
    import time

    time.sleep(2.5)
    assert not marker.exists()  # the child was killed, it did not run to completion


def test_nonzero_exit_reports_only_a_sanitised_contextos_error_code(tmp_path: Path, repo: Path) -> None:
    failing = fake_cli(tmp_path, body='print(\'{"error":{"code":"project_not_found","message":"secret /home/x"}}\')\nsys.exit(1)\n')
    result = fetch(repo, failing)
    assert result.diagnostic["code"] == "nonzero_exit" and result.diagnostic["detail"] == "project_not_found"
    assert "secret" not in json.dumps(result.diagnostic)


def test_garbage_output_and_bad_config_fail_closed(tmp_path: Path, repo: Path) -> None:
    assert fetch(repo, fake_cli(tmp_path, "garbage")).diagnostic["code"] == "output_not_json"
    no_project = ContextOSProvider(ContextProviderSettings(enabled=True, binary=str(fake_cli(tmp_path, recorded_text()))))
    assert no_project.fetch(task_for(repo)).diagnostic["code"] == "config_invalid"
    assert ContextOSProvider(settings(fake_cli(tmp_path, recorded_text()))).fetch(task_for(repo, base_sha="main")).diagnostic["code"] == "config_invalid"


# --- opt-in and ContextBuilder wiring --------------------------------------------------------------------


def test_disabled_means_no_provider_and_no_subprocess_at_all(tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "allowed_commands": ["git status"],
        "test_commands": ["pytest -q"], "max_runtime_seconds": 1800,
    }
    assert provider_from_policy(parse_policy(base)) is None
    off = parse_policy({**base, "context_provider": {"enabled": False, "binary": str(tmp_path / "never")}})
    assert provider_from_policy(off) is None

    import supervisor.contextos_provider as module

    def forbidden(*args: Any, **kwargs: Any):
        raise AssertionError("a subprocess was started")

    baseline = ContextBuilder().build(task_for(repo), manifest_id="m")  # git reads happen first, as always
    monkeypatch.setattr(module.subprocess, "Popen", forbidden)
    monkeypatch.setattr(module.subprocess, "run", forbidden)
    disabled = ContextOSProvider(ContextProviderSettings(enabled=False, binary=str(tmp_path / "never")))
    assert disabled.fetch(task_for(repo)).diagnostic == {"provider": "contextos", "status": "disabled"}
    # The builder with no provider never touches the module's subprocess machinery and adds nothing to the packet.
    assert "contextos" not in baseline
    assert [item["source"] for item in baseline["context_manifest"]["items"]] == ["repo:src/billing.py"]


def test_enabled_adds_verified_ranges_after_mandatory_content_byte_stably(tmp_path: Path, repo: Path) -> None:
    cli = fake_cli(tmp_path, recorded_text())
    plain = ContextBuilder().build(task_for(repo), manifest_id="m")
    builder = ContextBuilder(provider=ContextOSProvider(settings(cli)))
    first = builder.build(task_for(repo), manifest_id="m")
    second = ContextBuilder(provider=ContextOSProvider(settings(cli))).build(task_for(repo), manifest_id="m")
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)  # byte-stable
    assert first["contents"][: len(plain["contents"])] == plain["contents"]  # mandatory content first, unchanged
    extra = first["contents"][len(plain["contents"]):]
    assert [item["source"] for item in extra] == ["contextos:src/auth.py:4-9", "contextos:src/auth.py:12-13"]
    assert all(item["sha256"] == hashlib.sha256(item["content"].encode()).hexdigest() for item in extra)
    # The hash manifest lists them, hashes included, and its own sha256 covers them.
    manifest = first["context_manifest"]
    assert [item["source"] for item in manifest["items"]][-2:] == [item["source"] for item in extra]
    core = {key: manifest[key] for key in ("manifest_id", "items", "omissions")}
    assert manifest["sha256"] == hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert first["contextos"]["status"] == "ok" and first["contextos"]["pack_digest"] == RECORDED["digest"]
    assert first["context_bytes"] == len(json.dumps(first, sort_keys=True, separators=(",", ":")).encode())


def test_failure_leaves_the_packet_as_without_a_provider_plus_a_diagnostic(tmp_path: Path, repo: Path) -> None:
    plain = ContextBuilder().build(task_for(repo), manifest_id="m")
    tamper = tampered(TAMPERS["content"][0])
    packet = ContextBuilder(provider=ContextOSProvider(settings(fake_cli(tmp_path, tamper)))).build(task_for(repo), manifest_id="m")
    assert packet["contents"] == plain["contents"]
    assert packet["context_manifest"]["items"] == plain["context_manifest"]["items"]
    assert packet["contextos"]["status"] == "unavailable" and packet["contextos"]["code"] == "content"
    missing = ContextBuilder(provider=ContextOSProvider(settings(tmp_path / "absent"))).build(task_for(repo), manifest_id="m")
    assert missing["contents"] == plain["contents"] and missing["contextos"]["code"] == "binary_missing"


def test_byte_budget_and_content_cap_are_recorded_as_omissions(tmp_path: Path, repo: Path) -> None:
    cli = fake_cli(tmp_path, recorded_text())
    capped = ContextBuilder(provider=ContextOSProvider(settings(cli, max_content_bytes=1024)))
    # Both ranges fit the cap here, so shrink the packet budget instead: mandatory content must still fit.
    plain = ContextBuilder().build(task_for(repo), manifest_id="m")
    tight = ContextBuilder(max_bytes=max(1024, plain["context_bytes"] + 400), provider=ContextOSProvider(settings(cli)))
    packet = tight.build(task_for(repo), manifest_id="m")
    assert packet["context_bytes"] <= tight.max_bytes
    assert packet["contents"][: len(plain["contents"])] == plain["contents"]
    reasons = {entry["reason"] for entry in packet["context_manifest"]["omissions"]}
    assert all(r == "byte_budget" or r.startswith("omitted_") for r in reasons)
    assert capped.build(task_for(repo), manifest_id="m")["contextos"]["status"] == "ok"


# --- policy ------------------------------------------------------------------------------------------------


def test_policy_section_is_validated_and_absent_policies_keep_their_hash() -> None:
    base = {
        "allowed_engines": ["codex_cli"], "allowed_providers": ["openai_primary"], "allowed_commands": ["git status"],
        "test_commands": ["pytest -q"], "max_runtime_seconds": 1800,
    }
    plain = normalize_policy(base)
    assert "context_provider" not in plain  # existing stored policies and their hashes are unchanged
    with_section = normalize_policy({**base, "context_provider": {"enabled": True, "binary": "/opt/contextos", "project": "p"}})
    assert with_section["context_provider"]["enabled"] is True and policy_sha256(with_section) != policy_sha256(plain)
    assert normalize_policy(with_section) == with_section
    for bad in ({"enabled": "yes"}, {"token_budget": 10}, {"timeout_seconds": 0}, {"bogus": 1}, {"binary": ""}, "x"):
        with pytest.raises(PolicyError):
            parse_policy({**base, "context_provider": bad})


# --- end to end through the supervisor ----------------------------------------------------------------------


def test_supervisor_reaches_done_when_the_provider_is_unavailable_and_records_why(tmp_path: Path) -> None:
    fixture = create_demo_fixture(tmp_path)
    supervisor = fixture.supervisor()
    supervisor.context_builder.provider = ContextOSProvider(
        ContextProviderSettings(enabled=True, binary=str(tmp_path / "absent"), project="p")
    )
    assert supervisor.run(fixture.ticket).state == "DONE"
    artifacts = supervisor.store.list_artifacts(fixture.ticket["task_id"])
    diagnostics = [a for a in artifacts if a["kind"] == "context_provider"]
    assert len(diagnostics) == 1 and diagnostics[0]["payload"]["code"] == "binary_missing"


def test_supervisor_without_a_provider_records_nothing_extra(tmp_path: Path) -> None:
    fixture = create_demo_fixture(tmp_path)
    supervisor = fixture.supervisor()
    assert supervisor.context_builder.provider is None
    assert supervisor.run(fixture.ticket).state == "DONE"
    assert not [a for a in supervisor.store.list_artifacts(fixture.ticket["task_id"]) if a["kind"] == "context_provider"]
    contexts = [a for a in supervisor.store.list_artifacts(fixture.ticket["task_id"]) if a["kind"] == "context_manifest"]
    assert contexts and "contextos" not in json.loads(Path(contexts[0]["path"]).read_text())


# --- review fixes (PR #15) --------------------------------------------------------------------------------------


def test_lone_surrogate_fails_closed_not_crashes(tmp_path: Path, repo: Path) -> None:
    text = reseal(copy.deepcopy(RECORDED))
    spliced = text.replace("refresh tokens rotated", "\\ud800refresh tokens rotated", 1)
    assert spliced != text
    with pytest.raises(ContextProviderFailure):
        check_packet_text(spliced, REQUEST, repo)
    result = fetch(repo, fake_cli(tmp_path, spliced))
    assert result.items == () and result.diagnostic["status"] == "unavailable"
    assert result.diagnostic["code"] == "output_not_json"


def test_unexpected_errors_in_verification_fail_closed(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import supervisor.contextos_provider as module

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(module, "verify_items", boom)
    with pytest.raises(ContextProviderFailure) as raised:
        check_packet_text(recorded_text(), REQUEST, repo)
    assert raised.value.code == "schema"


def test_output_is_capped_while_streaming_and_the_process_is_killed(tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import supervisor.contextos_provider as module

    monkeypatch.setattr(module, "MAX_OUTPUT_BYTES", 256 * 1024)
    marker = tmp_path / "finished"
    flood = fake_cli(
        tmp_path,
        body=f"import sys\nchunk = 'x' * 65536\nfor _ in range(100000):\n    sys.stdout.write(chunk); sys.stdout.flush()\nopen({str(marker)!r}, 'w').write('x')\n",
    )
    result = fetch(repo, flood, timeout_seconds=20.0)
    assert result.items == () and result.diagnostic["code"] == "output_too_large"
    assert not marker.exists()  # killed long before it wrote gigabytes


def test_subprocess_gets_a_minimal_environment_without_tokens(tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "ghp_secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("UNRELATED_AMBIENT", "1")
    dump = tmp_path / "env.json"
    cli = fake_cli(tmp_path, body=f"import os, json\nopen({str(dump)!r}, 'w').write(json.dumps(dict(os.environ)))\nsys.exit(1)\n")
    ContextOSProvider(settings(cli), env={"CONTEXTOS_HOME": "/x", "MY_API_TOKEN": "nope"}).fetch(task_for(repo))
    seen = json.loads(dump.read_text())
    assert "GH_TOKEN" not in seen and "OPENAI_API_KEY" not in seen and "UNRELATED_AMBIENT" not in seen
    assert "MY_API_TOKEN" not in seen
    assert seen["CONTEXTOS_HOME"] == "/x" and "PATH" in seen


def test_dot_path_is_rejected_at_the_schema_level(repo: Path) -> None:
    text = tampered(lambda p: p["items"][0].__setitem__("path", "."))
    with pytest.raises(ContextProviderFailure) as raised:
        check_packet_text(text, REQUEST, repo)
    assert raised.value.code == "schema"


def test_contextos_omissions_can_never_break_mandatory_context(tmp_path: Path, repo: Path) -> None:
    cli = fake_cli(tmp_path, recorded_text())
    plain = ContextBuilder().build(task_for(repo), manifest_id="m")
    base = max(1024, plain["context_bytes"])
    for extra in range(0, 700, 7):
        builder = ContextBuilder(
            max_bytes=base + extra, provider=ContextOSProvider(settings(cli, max_content_bytes=1024))
        )
        packet = builder.build(task_for(repo), manifest_id="m")  # must never raise ContextBuildError
        assert packet["context_bytes"] <= base + extra
        assert packet["contents"][: len(plain["contents"])] == plain["contents"]
    # many skipped ranges on a budget that holds the mandatory context only
    tiny = ContextBuilder(max_bytes=base, provider=ContextOSProvider(settings(cli)))
    assert tiny.build(task_for(repo), manifest_id="m")["context_bytes"] <= base


def _supervisor_with_provider(tmp_path: Path, cli: Path):
    fixture = create_demo_fixture(tmp_path)
    supervisor = fixture.supervisor()
    supervisor.context_builder.provider = ContextOSProvider(
        ContextProviderSettings(enabled=True, binary=str(cli), project="p")
    )
    return fixture, supervisor


def test_recovery_rejects_unrecorded_and_swapped_context_files(tmp_path: Path) -> None:
    from supervisor.context import ContextBuildError

    fixture, supervisor = _supervisor_with_provider(tmp_path, tmp_path / "absent")
    assert supervisor.run(fixture.ticket).state == "DONE"
    task_id = fixture.ticket["task_id"]
    recorded = [a for a in supervisor.store.list_artifacts(task_id) if a["kind"] == "context_manifest"][0]
    path = Path(recorded["path"])
    execution_id = recorded["id"].removeprefix("context-")
    good = path.read_bytes()
    attempt = supervisor.store.get_task(task_id)["attempts"][-1]
    task = dict(fixture.ticket)

    # swapped bytes under a recorded artifact: fail closed, never adopted
    forged = json.loads(good)
    forged["contents"].append({"source": "contextos:evil.py:1-1", "sha256": "0" * 64, "purpose": "x", "content": "evil"})
    path.write_bytes(json.dumps(forged, indent=2, sort_keys=True).encode() + b"\n")
    with pytest.raises(ContextBuildError):
        supervisor._ensure_implementation_dispatch(task, attempt)
    assert supervisor.store.get_artifact(recorded["id"])["sha256"] == recorded["sha256"]

    # untouched bytes are reused
    path.write_bytes(good)
    assert supervisor._ensure_implementation_dispatch(task, attempt)[0] == execution_id


def test_unrecorded_context_file_is_rebuilt_not_adopted(tmp_path: Path) -> None:
    fixture, supervisor = _supervisor_with_provider(tmp_path, tmp_path / "absent")
    assert supervisor.run(fixture.ticket).state == "DONE"
    task_id = fixture.ticket["task_id"]
    recorded = [a for a in supervisor.store.list_artifacts(task_id) if a["kind"] == "context_manifest"][0]
    path = Path(recorded["path"])
    execution_id = recorded["id"].removeprefix("context-")
    good = path.read_bytes()
    # simulate a crash between writing context.json and recording it, with a forged file on disk
    with supervisor.store._connect() as conn:
        conn.execute("DELETE FROM supervisor_artifacts WHERE id = ?", (recorded["id"],))
    forged = json.loads(good)
    forged["contents"].append({"source": "contextos:evil.py:1-1", "sha256": "0" * 64, "purpose": "x", "content": "evil"})
    path.write_bytes(json.dumps(forged, indent=2, sort_keys=True).encode() + b"\n")
    attempt = supervisor.store.get_task(task_id)["attempts"][-1]
    _, _, packet = supervisor._ensure_implementation_dispatch(dict(fixture.ticket), attempt)
    assert all("evil" not in str(c.get("content", "")) for c in packet["contents"])
    assert b"evil.py" not in path.read_bytes()
    assert supervisor.store.get_artifact(recorded["id"])["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
