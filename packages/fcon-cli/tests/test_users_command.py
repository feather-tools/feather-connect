"""Tests of `fcon users` (design point 1, § How it is built).

The password is asked on a terminal, else read as one line of stdin; every refusal goes through the error helper,
exit code 2. It acts as `system:cli` in the tenant `default`.
"""

import io
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from fcon_cli.main import main
from fcon_cli.problems import ProblemError
from fcon_cli.users import read_password
from fcon_server.store.clock import SystemClock
from fcon_server.store.migrate import upgrade

PASSWORD = "blue-harbour-lamp"


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def database(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """An upgraded database of the test's own, named by FCON_DATABASE_URL; no .env."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    yield empty_database_url


def users_add(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *argv: str, typed: str = PASSWORD + "\n"
) -> tuple[int, str, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(typed))
    code = main(["users", "add", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def users(database_url: str) -> list[dict[str, Any]]:
    with psycopg.connect(database_url) as connection:
        return (
            connection.cursor(row_factory=dict_row)
            .execute("SELECT * FROM fcon.user ORDER BY created_at, name")
            .fetchall()
        )


@pytest.mark.database
def test_the_first_user_added_is_an_administrator(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    users_add(monkeypatch, capsys, "ann")

    assert [(row["name"], row["role"]) for row in users(database)] == [("ann", "administrator")]


@pytest.mark.database
def test_the_user_is_added_to_the_default_tenant(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    users_add(monkeypatch, capsys, "ann")

    assert users(database)[0]["tenant_id"] == "default"


@pytest.mark.database
def test_the_command_acts_as_the_command_line(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    users_add(monkeypatch, capsys, "ann")

    assert users(database)[0]["created_by"] == "system:cli"


@pytest.mark.database
def test_adding_the_first_user_says_who_was_added(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    assert users_add(monkeypatch, capsys, "ann", "--admin") == (0, "added the user ann, an administrator.\n", "")


@pytest.mark.database
def test_a_later_user_gets_the_role_given(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    users_add(monkeypatch, capsys, "ann")

    users_add(monkeypatch, capsys, "ben@example.com", "--role", "operator", typed="given-once-0001\n")

    assert users(database)[1]["role"] == "operator"


@pytest.mark.database
def test_a_later_user_is_told_to_choose_a_password_at_sign_in(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    users_add(monkeypatch, capsys, "ann")

    _, out, _ = users_add(monkeypatch, capsys, "ben@example.com", "--role", "operator", typed="given-once-0001\n")

    assert out == (
        "added the user ben@example.com, an operator.\n"
        "Their password works for one sign-in; then they choose their own.\n"
    )


@pytest.mark.database
def test_admin_makes_a_later_user_an_administrator(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    users_add(monkeypatch, capsys, "ann")

    users_add(monkeypatch, capsys, "cat", "--admin", typed="cat-password-01\n")

    assert users(database)[1]["role"] == "administrator"


@pytest.mark.database
def test_a_later_user_without_a_role_is_a_viewer(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    users_add(monkeypatch, capsys, "ann")

    users_add(monkeypatch, capsys, "cat", typed="cat-password-01\n")

    assert users(database)[1]["role"] == "viewer"


@pytest.mark.database
def test_a_display_name_is_kept(database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    users_add(monkeypatch, capsys, "ann", "--display-name", "Ann Lee")

    assert users(database)[0]["display_name"] == "Ann Lee"


@pytest.mark.database
def test_a_name_taken_is_a_problem(database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    users_add(monkeypatch, capsys, "ann")

    assert users_add(monkeypatch, capsys, "ann", typed="another-password\n") == (
        2,
        "",
        "error: the user name ann is taken.\n  Pick another name.\n",
    )


@pytest.mark.database
def test_a_name_outside_the_rules_is_a_problem(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    assert users_add(monkeypatch, capsys, "ann smith") == (
        2,
        "",
        (
            "error: the user name 'ann smith' is not allowed.\n"
            "  Use 1 to 64 lowercase letters, digits and . _ - @ +; an email address works.\n"
        ),
    )


@pytest.mark.database
@pytest.mark.parametrize(
    ("password", "what", "todo"),
    [
        ("short-one", "too short", "Use at least 12 characters."),
        ("x" * 129, "too long", "Use at most 128 characters."),
        ("password123456", "too common", "Choose one that is not among the most common passwords."),
        ("ann-the-admin", None, None),
    ],
    ids=["too-short", "too-long", "too-common", "fine"],
)
def test_a_weak_password_is_a_problem_saying_which_rule_failed(
    database: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    password: str,
    what: str | None,
    todo: str | None,
):
    expected = (0, "") if what is None else (2, f"error: the password is {what}.\n  {todo}\n")

    code, _, err = users_add(monkeypatch, capsys, "ann", typed=password + "\n")

    assert (code, err) == expected


@pytest.mark.database
def test_a_password_that_is_the_users_name_is_a_problem(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    assert users_add(monkeypatch, capsys, "ann@example.com", typed="ann@example.com\n") == (
        2,
        "",
        "error: the password is the user's own name.\n  Choose one that is not the user name.\n",
    )


@pytest.mark.database
def test_no_password_on_stdin_is_a_problem(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    assert users_add(monkeypatch, capsys, "ann", typed="") == (
        2,
        "",
        "error: no password was given.\n  Type it when asked, or give it as one line on stdin.\n",
    )


@pytest.mark.database
def test_the_password_is_never_printed(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _, out, err = users_add(monkeypatch, capsys, "ann")

    assert PASSWORD not in out + err


def test_admin_and_a_role_together_are_a_usage_problem(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    code, _, err = users_add(monkeypatch, capsys, "ann", "--admin", "--role", "viewer")

    assert (code, err.splitlines()[0]) == (2, "error: argument --role: not allowed with argument --admin.")


@pytest.mark.database
def test_a_database_not_upgraded_is_a_problem(
    empty_database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)

    code, _, err = users_add(monkeypatch, capsys, "ann")

    assert (code, err.splitlines()[1]) == (2, "  Run: fcon db upgrade")


def test_a_database_out_of_reach_is_a_problem(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, free_port: int
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", f"postgresql://feather:feather@127.0.0.1:{free_port}/feather")

    code, _, err = users_add(monkeypatch, capsys, "ann")

    assert (code, err.splitlines()[0]) == (
        2,
        f"error: cannot reach the database at 127.0.0.1:{free_port} (connection refused).",
    )


# -- the password, on a terminal or not ------------------------------------


def asking(*answers: str) -> tuple[Callable[[str], str], list[str]]:
    prompts: list[str] = []
    replies = iter(answers)

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return next(replies)

    return ask, prompts


def test_off_a_terminal_the_password_is_one_line_of_stdin():
    ask, _ = asking()

    assert read_password(io.StringIO("blue-harbour-lamp\r\nmore\n"), ask) == PASSWORD


def test_on_a_terminal_the_password_is_asked_twice():
    ask, prompts = asking(PASSWORD, PASSWORD)

    read_password(Terminal(), ask)

    assert prompts == ["Password: ", "The same again: "]


def test_on_a_terminal_the_password_typed_is_given():
    ask, _ = asking(PASSWORD, PASSWORD)

    assert read_password(Terminal(), ask) == PASSWORD


def test_two_passwords_that_differ_are_a_problem():
    ask, _ = asking(PASSWORD, "blue-harbour-lam")

    with pytest.raises(ProblemError, match="the two passwords typed differ"):
        read_password(Terminal(), ask)


# -- list, disable, enable, set-role ---------------------------------------


def users_run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(["users", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def ann_and_ben(database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> str:
    users_add(monkeypatch, capsys, "ann")
    users_add(
        monkeypatch, capsys, "ben@example.com", "--role", "operator", "--display-name", "Ben", typed="given-once-0001\n"
    )
    return database


@pytest.mark.database
@pytest.mark.usefixtures("ann_and_ben")
def test_the_list_shows_each_user_with_role_and_state(capsys: pytest.CaptureFixture[str]):
    assert users_run(capsys, "list") == (
        0,
        (
            "NAME             ROLE           STATE   HOLDS  PERSONAL DATA  DISPLAY NAME\n"
            "ann              administrator  active  no     no\n"
            "ben@example.com  operator       active  no     no             Ben\n"
        ),
        "",
    )


@pytest.mark.database
@pytest.mark.usefixtures("database")
def test_the_list_of_no_users_says_so(capsys: pytest.CaptureFixture[str]):
    assert users_run(capsys, "list") == (0, "no users yet.\n", "")


@pytest.mark.database
def test_disabling_a_user_says_so(ann_and_ben: str, capsys: pytest.CaptureFixture[str]):
    assert users_run(capsys, "disable", "ben@example.com") == (
        0,
        "disabled the user ben@example.com; every session of theirs has ended.\n",
        "",
    )
    assert users(ann_and_ben)[1]["state"] == "disabled"


@pytest.mark.database
@pytest.mark.usefixtures("ann_and_ben")
def test_disabling_a_disabled_user_says_so(capsys: pytest.CaptureFixture[str]):
    users_run(capsys, "disable", "ben@example.com")

    assert users_run(capsys, "disable", "ben@example.com") == (0, "ben@example.com is disabled already.\n", "")


@pytest.mark.database
def test_enabling_a_user_says_so(ann_and_ben: str, capsys: pytest.CaptureFixture[str]):
    users_run(capsys, "disable", "ben@example.com")

    assert users_run(capsys, "enable", "ben@example.com") == (0, "enabled the user ben@example.com.\n", "")
    assert users(ann_and_ben)[1]["state"] == "active"


@pytest.mark.database
@pytest.mark.usefixtures("ann_and_ben")
def test_enabling_an_active_user_says_so(capsys: pytest.CaptureFixture[str]):
    assert users_run(capsys, "enable", "ben@example.com") == (0, "ben@example.com is active already.\n", "")


@pytest.mark.database
def test_a_new_role_says_so(ann_and_ben: str, capsys: pytest.CaptureFixture[str]):
    assert users_run(capsys, "set-role", "ben@example.com", "viewer") == (
        0,
        "ben@example.com is now a viewer.\n",
        "",
    )
    assert users(ann_and_ben)[1]["role"] == "viewer"


@pytest.mark.database
@pytest.mark.usefixtures("ann_and_ben")
def test_the_same_role_says_so(capsys: pytest.CaptureFixture[str]):
    assert users_run(capsys, "set-role", "ben@example.com", "operator") == (
        0,
        "ben@example.com is an operator already.\n",
        "",
    )


@pytest.mark.database
def test_a_user_is_added_with_the_grants_given(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    users_add(monkeypatch, capsys, "ann", "--approver", "--personal-data")

    [row] = users(database)
    assert (row["is_hold_approver"], row["is_personal_data_reader"]) == (True, True)


@pytest.mark.database
def test_the_grants_of_a_user_are_given_and_taken_back(ann_and_ben: str, capsys: pytest.CaptureFixture[str]):
    given = users_run(capsys, "set-grants", "ben@example.com", "--approver", "yes", "--personal-data", "yes")
    taken = users_run(capsys, "set-grants", "Ben@example.com", "--personal-data", "no")

    assert given == (0, "ben@example.com, from their next page: decides holds yes, sees personal data yes.\n", "")
    assert taken == (0, "ben@example.com, from their next page: decides holds yes, sees personal data no.\n", "")
    ben = users(ann_and_ben)[1]
    assert (ben["is_hold_approver"], ben["is_personal_data_reader"]) == (True, False)


@pytest.mark.database
@pytest.mark.usefixtures("ann_and_ben")
def test_grants_a_user_has_already_say_so(capsys: pytest.CaptureFixture[str]):
    code, out, _ = users_run(capsys, "set-grants", "ben@example.com", "--approver", "no")

    assert (code, out) == (0, "ben@example.com, as before: decides holds no, sees personal data no.\n")


@pytest.mark.database
@pytest.mark.usefixtures("ann_and_ben")
def test_the_grants_of_no_one_are_a_problem(capsys: pytest.CaptureFixture[str]):
    code, _, err = users_run(capsys, "set-grants", "nobody", "--approver", "yes")

    assert (code, err.splitlines()[0]) == (2, "error: no user is named nobody.")


def test_a_role_that_does_not_exist_is_a_usage_problem(capsys: pytest.CaptureFixture[str]):
    code, _, err = users_run(capsys, "set-role", "ben@example.com", "boss")
    first = err.splitlines()[0]
    choices = first.partition("(choose from ")[2]

    # argparse quotes the choices in Python 3.14.10, not in 3.14.4: only the names and their order are pinned.
    assert (code, first.startswith("error: argument role: invalid choice: 'boss' "), choices.replace("'", "")) == (
        2,
        True,
        "viewer, operator, administrator).",
    )


@pytest.mark.database
@pytest.mark.parametrize(
    "argv",
    [("add", "dee", "--role", "developer"), ("set-role", "ben@example.com", "developer")],
    ids=["add", "set-role"],
)
def test_making_a_developer_is_a_problem_saying_to_give_the_operator_role(
    ann_and_ben: str, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...]
):
    before = users(ann_and_ben)

    said = users_run(capsys, *argv)

    assert said == (2, "", "error: the developer role is retired: give the operator role instead.\n")
    assert users(ann_and_ben) == before


@pytest.mark.parametrize("command", ["add", "set-role"])
def test_the_help_offers_the_three_roles(capsys: pytest.CaptureFixture[str], command: str):
    with pytest.raises(SystemExit):
        main(["users", command, "--help"])

    assert "{viewer,operator,administrator}" in capsys.readouterr().out


@pytest.mark.database
@pytest.mark.usefixtures("ann_and_ben")
@pytest.mark.parametrize("argv", [("disable", "ann"), ("set-role", "ann", "operator")], ids=["disable", "demote"])
def test_the_only_administrator_is_a_problem(capsys: pytest.CaptureFixture[str], argv: tuple[str, ...]):
    assert users_run(capsys, *argv) == (
        2,
        "",
        (
            "error: ann is the only administrator; make another one first.\n"
            "  Make another user an administrator: fcon users set-role <name> administrator\n"
        ),
    )


@pytest.mark.database
@pytest.mark.usefixtures("ann_and_ben")
@pytest.mark.parametrize(
    "argv",
    [("disable", "nobody"), ("enable", "nobody"), ("set-role", "nobody", "viewer"), ("reset-password", "nobody")],
    ids=["disable", "enable", "set-role", "reset-password"],
)
def test_a_name_nobody_has_is_a_problem(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...]
):
    monkeypatch.setattr("sys.stdin", io.StringIO("a-reset-password-1\n"))

    assert users_run(capsys, *argv) == (
        2,
        "",
        "error: no user is named nobody.\n  See who there is: fcon users list\n",
    )


@pytest.mark.database
def test_a_user_added_as_an_approver_may_decide_holds(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    users_add(monkeypatch, capsys, "first")

    users_add(monkeypatch, capsys, "olga", "--role", "operator", "--approver")

    assert [user["is_hold_approver"] for user in users(database)] == [False, True]


# -- a lost password -------------------------------------------------------


@pytest.mark.database
def test_a_reset_password_works_for_one_sign_in_and_says_so(
    ann_and_ben: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr("sys.stdin", io.StringIO("ben-reset-password-1\n"))

    assert users_run(capsys, "reset-password", "Ben@example.com") == (
        0,
        (
            "reset the password of ben@example.com; every session of theirs has ended, and their API tokens still"
            " work.\nThe new password works for one sign-in; then they choose their own.\n"
        ),
        "",
    )
    assert users(ann_and_ben)[1]["must_choose_password"] is True


@pytest.mark.database
def test_the_only_administrator_resets_their_own_password_on_the_server(
    ann_and_ben: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    before = users(ann_and_ben)[0]["password_hash"]
    monkeypatch.setattr("sys.stdin", io.StringIO("ann-reset-password-1\n"))

    code, _, _ = users_run(capsys, "reset-password", "ann")

    assert (code, users(ann_and_ben)[0]["password_hash"] != before) == (0, True)


@pytest.mark.database
@pytest.mark.usefixtures("ann_and_ben")
def test_a_weak_reset_password_is_a_problem_and_never_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr("sys.stdin", io.StringIO("q7zx\n"))

    code, out, err = users_run(capsys, "reset-password", "ben@example.com")

    assert (code, out, err.splitlines()[0].startswith("error: the password is too short")) == (2, "", True)
    assert "q7zx" not in out + err
