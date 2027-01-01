"""Tests of the project commands' findings and report: text through the error helper, JSON, exit codes (design decision 4)."""

import io
import json

from fcon_cli.problems import Level
from fcon_cli.project.findings import Finding, Report, UsedWronglyError, plural
from fcon_sdk import FlowCodeError

NO_KEY = FlowCodeError("dataset-without-key", "dataset orders", "the dataset orders has no key", "Name the key.")


def test_a_finding_prints_where_what_and_its_code_then_the_fix() -> None:
    assert Finding.of(NO_KEY).problem().text() == (
        "error: dataset orders: the dataset orders has no key [dataset-without-key].\n  Name the key."
    )


def test_a_finding_in_json_has_level_code_where_message_and_fix() -> None:
    assert Finding.of(NO_KEY, Level.WARNING).as_json() == {
        "level": "warning",
        "code": "dataset-without-key",
        "where": "dataset orders",
        "message": "the dataset orders has no key",
        "fix": "Name the key.",
    }


def test_the_exit_code_is_0_with_warnings_1_with_an_error_2_used_wrongly() -> None:
    report = Report("check")
    report.add(Finding.of(NO_KEY, Level.WARNING))
    assert (report.ok, report.exit_code) == (True, 0)
    report.add_error(NO_KEY)
    assert (report.ok, report.exit_code) == (False, 1)
    report.stop(UsedWronglyError("no-project", ".", "no project here", "Start one."))
    assert report.exit_code == 2


def test_the_json_answer_is_one_object_with_the_schema_and_the_commands_data() -> None:
    report = Report("check", data={"flows": ["orders-sync"]})
    out = io.StringIO()
    report.print(out, as_json=True)
    assert json.loads(out.getvalue()) == {
        "schema": 1,
        "command": "check",
        "ok": True,
        "exit_code": 0,
        "findings": [],
        "flows": ["orders-sync"],
    }


def test_a_command_used_wrongly_says_in_its_json_what_is_wrong_and_what_to_do() -> None:
    report = Report("check")
    report.stop(UsedWronglyError("no-project", ".", "no project here", "Start one."))
    out = io.StringIO()
    report.print(out, as_json=True)
    assert json.loads(out.getvalue())["error"] == {"what": "no project here", "do": "Start one."}


def test_the_text_answer_is_the_lines_the_findings_then_the_closing_line() -> None:
    report = Report("check", lines=["checked it."], closing="the check fails with 1 error.")
    report.add_error(NO_KEY)
    out = io.StringIO()
    report.print(out, as_json=False)
    assert out.getvalue().splitlines() == [
        "checked it.",
        "error: dataset orders: the dataset orders has no key [dataset-without-key].",
        "  Name the key.",
        "the check fails with 1 error.",
    ]


def test_plural_counts_in_words() -> None:
    assert (plural(1, "error"), plural(2, "error"), plural(0, "warning")) == ("1 error", "2 errors", "0 warnings")
