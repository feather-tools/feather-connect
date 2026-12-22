"""Tests of `fcon test` (pytest in a child process) and `fcon build` (the check, the wheel and the catalog file); design decisions 7 and 8.

One test of `fcon test` runs pytest itself; the others give the command a runner that answers as
pytest or uv would, so each exit code is seen. The build's package file, and the test that runs
the real `uv build`, are in test_project_package_file.py.
"""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fcon_cli.project.build import build
from fcon_cli.project.findings import UsedWronglyError
from fcon_cli.project.tests_command import run_tests

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

_FAILING = '''"""A test that fails."""


def test_orders_have_a_total():
    assert False, "no total"


def test_it_is_skipped():
    import pytest

    pytest.skip("later")
'''

_JUNIT = """<testsuites><testsuite>
<testcase classname="tests.test_a" name="test_ok"/>
<testcase classname="tests.test_a" name="test_broken"><error message="fixture missing"/></testcase>
</testsuite></testsuites>"""


def _nothing(name: str) -> None:
    """Finds nothing: neither pytest nor uv is installed."""


def _pytest_answering(code: int, junit: str | None = None) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """A runner that answers as pytest would: `code`, and the JUnit XML `junit` when given."""

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        if junit is not None:
            path = next(each for each in command if each.startswith("--junitxml="))
            Path(path.removeprefix("--junitxml=")).write_text(junit, encoding="utf-8")
        return subprocess.CompletedProcess(command, code)

    return run


def test_the_projects_tests_pass_and_pytest_takes_the_other_arguments(project: Path, fcon: Fcon) -> None:
    code, output = fcon("test", "-q", "tests/test_orders_sync.py")
    assert code == 0 and "the tests pass: 2 tests." in output


def test_a_failing_test_is_named_in_the_json_answer(project: Path, fcon: Fcon) -> None:
    (project / "tests/test_totals.py").write_text(_FAILING, encoding="utf-8")
    code, output = fcon("test", "--json")
    answer = json.loads(output)
    assert (code, answer["tests"]) == (1, {"passed": 2, "failed": 1, "errors": 0, "skipped": 1})
    [failed] = answer["findings"]
    assert failed["where"] == "tests.test_totals::test_orders_have_a_total"
    assert "no total" in failed["message"]


def test_a_test_that_could_not_run_is_an_error(project: Path) -> None:
    report = run_tests(project, [], as_json=True, runner=_pytest_answering(1, _JUNIT))
    assert report.data["tests"] == {"passed": 1, "failed": 0, "errors": 1, "skipped": 0}
    assert [each.message for each in report.findings] == ["the test could not run: fixture missing"]
    assert report.closing == "the tests fail: 0 failed, 1 could not run."


@pytest.mark.parametrize(("code", "finding"), [(5, "no-tests"), (2, "tests-did-not-run"), (3, "tests-did-not-run"),
                                               (1, "test-failed"), (-9, "tests-did-not-run")])  # fmt: skip
def test_pytest_ending_without_results_is_an_error(project: Path, code: int, finding: str) -> None:
    report = run_tests(project, [], as_json=False, runner=_pytest_answering(code))
    assert [each.code for each in report.findings] == [finding]


def test_arguments_pytest_refuses_are_a_command_used_wrongly(project: Path) -> None:
    with pytest.raises(UsedWronglyError):
        run_tests(project, ["--no-such-option"], as_json=False, runner=_pytest_answering(4))


def test_without_pytest_the_tests_cannot_run(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("fcon_cli.project.tests_command.importlib.util.find_spec", _nothing)
    report = run_tests(project, [], as_json=False)
    assert [each.code for each in report.findings] == ["pytest-missing"]


def test_a_failing_check_builds_nothing(project: Path, fcon: Fcon) -> None:
    (project / "fcon.toml").write_text("", encoding="utf-8")
    code, output = fcon("build")
    assert code == 1 and "contract-missing" in output and "nothing was built: the check fails." in output
    assert not (project / "dist").exists()


def test_without_uv_nothing_is_built(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("fcon_cli.project.build.shutil.which", _nothing)
    report = build(project)
    assert [each.code for each in report.findings] == ["uv-missing"]
    assert not (project / "dist").exists()


def test_a_build_uv_refuses_names_uvs_last_lines(project: Path) -> None:
    def failing(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 2, "Building wheel...\n", "error: no module src/shop_flows\n")

    report = build(project, runner=failing)
    [finding] = report.findings
    assert finding.code == "build-failed"
    assert finding.message == "uv could not build the package: Building wheel... / error: no module src/shop_flows"
    assert not (project / "dist").exists()


def test_a_junit_file_pytest_left_half_written_counts_nothing(project: Path) -> None:
    report = run_tests(project, [], as_json=True, runner=_pytest_answering(-9, "<testsuites><testsuite>"))
    assert report.data["tests"] == {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    assert [each.code for each in report.findings] == ["tests-did-not-run"]


def test_a_build_that_leaves_no_wheel_of_the_version_has_failed(project: Path) -> None:
    def no_wheel(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "", "")

    report = build(project, runner=no_wheel)
    assert [each.code for each in report.findings] == ["build-failed"]
    assert report.data == {"files": []}
