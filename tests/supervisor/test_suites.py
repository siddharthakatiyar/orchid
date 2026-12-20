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
