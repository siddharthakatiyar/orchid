from pathlib import Path

import pytest

from tools.check_junit import check


def test_install_or_pytest_failure_cannot_be_ignored() -> None:
    from ruamel.yaml import YAML

    ci = Path(__file__).parents[1] / ".github/workflows/ci.yml"
    jobs = YAML(typ="safe").load(ci.read_text())["jobs"]
    for name in ("check", "qualified"):
        steps = jobs[name]["steps"]
        assert not any(step.get("continue-on-error") for step in steps)
        assert any("uv sync" in step.get("run", "") for step in steps)
        assert any("python -m pytest" in step.get("run", "") for step in steps)
        assert any("check_junit.py" in step.get("run", "") for step in steps)
        assert any(step.get("with", {}).get("if-no-files-found") == "error" for step in steps)


def test_empty_missing_failed_or_unexecuted_reports_cannot_pass(tmp_path: Path) -> None:
    report = tmp_path / "report.xml"
    with pytest.raises(FileNotFoundError):
        check(report)
    for case in ("", "<testcase><failure/></testcase>", "<testcase><error/></testcase>", "<testcase><skipped/></testcase>"):
        report.write_text(f"<testsuite>{case}</testsuite>")
        with pytest.raises(ValueError):
            check(report)
    report.write_text('<testsuite><testcase/><testcase><skipped message="needs fixture"/></testcase></testsuite>')
    assert "needs fixture" in check(report)
    with pytest.raises(ValueError):
        check(report, qualification=True)
