from types import SimpleNamespace

import pytest
from supervisor import suites


@pytest.mark.parametrize("cmd,kind", [
    ("uv run --frozen pytest -q", "pytest"), ("uv run python -m pytest", "pytest"),
    ("npm run test", "javascript"), ("pytest -q", "pytest"), ("npm test", "javascript"),
    ("pytest --collect-only", None), ("npm run test -- --help", None),
    ("uv run pytest --co", None), ("gofmt -l .", None), ("node --check a.js", None),
    ("cargo test --no-run", None), ("go test -list=.", None), ("npm run test-unit", None),
])
def test_runner_form_requires_its_own_authorization(cmd, kind):
    argv = cmd.split()
    assert suites.runner(argv) == kind
    test = dict(test_id="suite", command=argv, timeout_seconds=300, required=True)
    policy = SimpleNamespace(test_commands=(tuple(argv),), max_runtime_seconds=300)
    assert (suites.eligibility([test], policy) is None) == bool(kind)
    policy.test_commands = (("pytest",),)
    assert suites.eligibility([test], policy)


@pytest.mark.parametrize("kind,body,passed,skipped", [
    ("pytest", "3 passed, 2 skipped in 1s", 3, 2), ("pytest", "no tests ran in 0.2s", 0, 0),
    ("javascript", "Tests: 3 skipped, 2 passed, 5 total", 2, 3), ("javascript", "No tests found", 0, 0),
    ("unittest", "Ran 1 test in 0.01s\nOK (skipped=1)", 0, 1), ("node", "# tests 2\n# pass 1\n# skipped 1", 1, 1)
])
def test_positive_evidence_and_separate_exit(kind, body, passed, skipped):
    info = suites.summary(kind, body, 0)
    assert info["passed"] == passed and info["skipped"] == skipped and info["exercised"] == bool(passed)
    assert not suites.summary(kind, body, 1)["exercised"]


def test_missing_or_zero_verification_never_satisfies_a_successful_exit(tmp_path):
    tests = [dict(test_id="unit", command=["uv", "run", "pytest"], required=True)]
    log = tmp_path / "results"
    row = dict(test_id="unit", command=tests[0]["command"], exit_code=0, stdout_path=log)
    for body in ("", "no tests ran", "32 skipped in 0.1s"):
        log.write_text(body)
        assert not suites.gate(tests, [row])["passed"]
    log.write_text("2 passed in 0.1s")
    assert suites.gate(tests, [row])["passed"]
    assert not suites.gate(tests, [])["passed"]


@pytest.mark.parametrize("text,passed,skipped", [
    ("Ran 1 test in 0.01s\n\nOK (expected failures=1)", 0, 1),
    ("Ran 3 tests in 1s\n\nOK (skipped=1, expected failures=1)", 1, 2),
    ("Ran 3 tests in 1s\n\nFAILED (failures=1, skipped=1)", 0, 1),
])
def test_unittest_requires_a_passing_test(text, passed, skipped):
    row = suites.summary("unittest", text, 0)
    assert (row["passed"], row["skipped"], row["exercised"]) == (passed, skipped, bool(passed))


@pytest.mark.parametrize("text,passed,skipped", [
    ("ok  example.test/p  0.012s", 0, 0),
    ("PASS\nok  example.test/p  0.012s [no tests to run]", 0, 0),
    ("--- SKIP: TestDB (0.00s)\nPASS\nok  example.test/p  0.012s", 0, 1),
    ("--- PASS: TestDB (0.00s)\n    --- SKIP: TestDB/read (0.00s)\nPASS\nok  p  0.012s", 0, 1),
    ("--- PASS: TestDB (0.00s)\n    --- PASS: TestDB/read (0.00s)\n"
     "    --- SKIP: TestDB/write (0.00s)\nPASS\nok  p  0.012s", 1, 1),
    ("--- SKIP: TestDB (0.00s)\nPASS\nok  p  0.012s\n--- PASS: TestDB (0.01s)\nPASS\nok  q  0.01s", 1, 1),
    ('{"Action":"skip","Package":"p","Test":"TestDB"}\n{"Action":"pass","Package":"p"}', 0, 1),
    ('{"Action":"pass","Package":"p","Test":"TestDB"}\n{"Action":"pass","Package":"p"}', 1, 0),
])
def test_go_counts_executed_leaf_tests(text, passed, skipped):
    row = suites.summary("go", text, 0)
    assert (row["passed"], row["skipped"], row["exercised"]) == (passed, skipped, bool(passed))
    assert not suites.summary("go", text, 1)["exercised"]


def test_go_verbose_evidence_preserves_authorized_command_and_offline_environment(tmp_path):
    from supervisor.verification import GO_SUITE, DeterministicVerifier

    verifier = object.__new__(DeterministicVerifier)
    verifier.child_environment = {"UNRELATED": "ignored"}
    verifier.runner = SimpleNamespace(start=lambda args, **kw: (args, kw), poll=lambda result: result)
    args, options = verifier._run_test_once(list(GO_SUITE), {"timeout_seconds": 10}, tmp_path, None)
    assert args == GO_SUITE
    assert not options["inherit_ambient_environment"]
    env = options["environment"]
    assert "UNRELATED" not in env
    assert env["GOPROXY"] == env["GOENV"] == env["GOWORK"] == "off"
    assert env["GOFLAGS"] == "-v"


def test_go_explicit_suite_retains_project_settings_and_the_next_runner_is_unchanged(tmp_path):
    from supervisor.verification import DeterministicVerifier

    verifier = object.__new__(DeterministicVerifier)
    verifier.child_environment = {"GOFLAGS": "-mod=vendor"}
    verifier.runner = SimpleNamespace(start=lambda args, **kw: (args, kw), poll=lambda result: result)
    for command, flags in [(["go", "test", "./..."], "-mod=vendor -v"), (["pytest"], "-mod=vendor")]:
        args, options = verifier._run_test_once(command, {"timeout_seconds": 10}, tmp_path, None)
        assert args == tuple(command)
        assert not options["inherit_ambient_environment"]
        assert options["environment"] == {"GOFLAGS": flags}
