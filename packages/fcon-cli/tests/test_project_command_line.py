"""Tests of the project commands on the command line: `--json` for a command used wrongly, and arguments passed on to pytest only."""

import json
from collections.abc import Callable
from pathlib import Path

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)


def test_a_bad_argument_with_json_is_a_json_answer_with_exit_code_2(project: Path, fcon: Fcon) -> None:
    code, output = fcon("dev", "--json")
    answer = json.loads(output)
    assert (code, answer["command"], answer["exit_code"]) == (2, "dev", 2)
    assert [each["code"] for each in answer["findings"]] == ["usage"]
    assert answer["error"]["do"] == "For every option: fcon --help"


def test_any_other_command_used_wrongly_with_json_answers_its_error_on_stdout(fcon: Fcon) -> None:
    code, output = fcon("workers", "--json", "--nonsense")

    assert code == 2
    assert set(json.loads(output)) == {"error"}
    assert "unrecognized arguments: --nonsense" in json.loads(output)["error"]["what"]


def test_an_unknown_argument_is_refused_by_every_command_but_test(project: Path, fcon: Fcon) -> None:
    code, output = fcon("check", "-k", "orders")
    assert code == 2 and "unrecognized arguments: -k orders" in output
