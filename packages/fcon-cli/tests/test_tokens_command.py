"""Tests of `fcon tokens add|list|revoke` (server-commands, design decision 1).

Run like `fcon users`, on the database the settings name, as `system:fcon-tokens` in the tenant
`default`; the token is printed once, by `add`, and never by `list`. Every refusal goes through
the error helper, exit code 2. A token belongs to a user (design decision 1): each test's database
has the user "build-bot". `--publish` makes a token that may only publish (package-registry,
design decision 7), for an operator or above.
"""

import re
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from fcon_cli.main import main
from fcon_server.store.clock import SystemClock
from fcon_server.store.migrate import upgrade

pytestmark = pytest.mark.database

TOKEN = re.compile(r"fcon_[A-Za-z0-9_-]{43}")


@pytest.fixture
def database(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """An upgraded database of the test's own, named by FCON_DATABASE_URL; no .env."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    add_a_user(empty_database_url, "build-bot")
    yield empty_database_url


def add_a_user(database: str, name: str, state: str = "active") -> None:
    """Adds an operator named `name` to the tenant `default`, straight into the table: no password is typed."""
    with psycopg.connect(database) as connection:
        connection.execute(
            """
            INSERT INTO fcon.user (tenant_id, id, name, role, state, password_hash, must_choose_password,
                created_at, created_by, updated_at, updated_by, row_version)
            VALUES ('default', gen_random_uuid(), %s, 'operator', %s, 'never used', true,
                now(), 'system:test', now(), 'system:test', 1)
            """,
            [name, state],
        )


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(["tokens", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_add_prints_the_token_once(database: str, capsys: pytest.CaptureFixture[str]):
    code, out, _ = run(capsys, "add", "ci", "--user", "build-bot", "--role", "operator")

    assert (code, len(TOKEN.findall(out))) == (0, 1)


def test_add_says_what_was_made(database: str, capsys: pytest.CaptureFixture[str]):
    _, out, _ = run(capsys, "add", "ci", "--user", "build-bot", "--role", "operator", "--expires-in-days", "7")

    assert out.splitlines()[0].startswith("made the token ci, an operator's, until ")


def test_the_token_is_made_by_the_tokens_command(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "add", "ci", "--user", "build-bot", "--role", "operator", "--personal-data")

    with psycopg.connect(database) as connection:
        made = connection.execute(
            "SELECT tenant_id, created_by, is_personal_data_allowed FROM fcon.api_token"
        ).fetchall()
    assert made == [("default", "system:fcon-tokens", True)]


def test_add_needs_a_role(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "add", "ci", "--user", "build-bot")

    assert (code, "--role" in err) == (2, True)


def test_add_needs_a_user(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "add", "ci", "--role", "viewer")

    assert (code, "--user" in err) == (2, True)


def test_a_user_no_one_has_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "add", "ci", "--user", "nobody", "--role", "viewer")

    assert (code, err.splitlines()) == (2, ["error: no user is named nobody.", "  See who there is: fcon users list"])


def test_a_disabled_user_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    add_a_user(database, "old-bot", state="disabled")

    code, _, err = run(capsys, "add", "ci", "--user", "old-bot", "--role", "viewer")

    assert (code, err.splitlines()) == (
        2,
        [
            "error: the user old-bot is disabled.",
            "  Enable them first, fcon users enable old-bot, or name another user.",
        ],
    )


def test_an_administrators_token_is_not_offered(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "add", "ci", "--user", "build-bot", "--role", "administrator")

    assert (code, "invalid choice" in err) == (2, True)


def test_a_developers_token_is_refused_saying_to_give_the_operator_role(
    database: str, capsys: pytest.CaptureFixture[str]
):
    said = run(capsys, "add", "ci", "--user", "build-bot", "--role", "developer")

    assert said == (2, "", "error: the developer role is retired: give the operator role instead.\n")
    assert run(capsys, "list")[1] == "no tokens yet.\n"


def test_the_help_offers_a_token_the_two_roles(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        main(["tokens", "add", "--help"])

    assert "--role {viewer,operator} " in capsys.readouterr().out


def test_a_name_taken_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "add", "ci", "--user", "build-bot", "--role", "viewer")

    code, _, err = run(capsys, "add", "ci", "--user", "build-bot", "--role", "viewer")

    assert (code, err.splitlines()) == (
        2,
        ["error: a token is named ci already.", "  Choose another name, or revoke it: fcon tokens revoke ci"],
    )


def test_a_name_not_allowed_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "add", "CI", "--user", "build-bot", "--role", "viewer")

    assert (code, err.splitlines()[0]) == (2, "error: 'CI' cannot name a token.")


def test_an_expiry_beyond_a_year_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "add", "ci", "--user", "build-bot", "--role", "viewer", "--expires-in-days", "400")

    assert (code, err.splitlines()[0]) == (2, "error: a token lasts from 1 to 365 days, not 400.")


def test_the_list_never_shows_a_token(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "add", "ci", "--user", "build-bot", "--role", "operator", "--personal-data")
    run(capsys, "add", "dash", "--user", "build-bot", "--role", "viewer")
    run(capsys, "revoke", "dash")
    run(capsys, "add", "publish", "--user", "build-bot", "--role", "operator", "--publish")

    code, out, _ = run(capsys, "list")

    lines = [re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d UTC", "<time>", line) for line in out.splitlines()]
    assert (code, lines) == (
        0,
        [
            "NAME     USER       ROLE      PERSONAL DATA  HOLDS  SCOPE         STATE    LAST USED  EXPIRES",
            "ci       build-bot  operator  yes            no     all           active   never      <time>",
            "dash     build-bot  viewer    no             no     all           revoked  never      <time>",
            "publish  build-bot  operator  no             no     publish only  active   never      <time>",
        ],
    )


def test_an_empty_list_says_so(database: str, capsys: pytest.CaptureFixture[str]):
    _, out, _ = run(capsys, "list")

    assert out == "no tokens yet.\n"


def test_revoke_says_so(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "add", "ci", "--user", "build-bot", "--role", "viewer")

    code, out, _ = run(capsys, "revoke", "ci")

    assert (code, out) == (0, "revoked the token ci: it no longer works.\n")


def test_revoking_twice_says_it_was_already(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "add", "ci", "--user", "build-bot", "--role", "viewer")
    run(capsys, "revoke", "ci")

    _, out, _ = run(capsys, "revoke", "ci")

    assert out == "the token ci is revoked already.\n"


def test_revoking_an_unknown_token_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "revoke", "ci")

    assert (code, err.splitlines()) == (2, ["error: no token is named ci.", "  See the tokens: fcon tokens list"])


def test_a_token_made_as_an_approver_may_decide_holds(database: str, capsys: pytest.CaptureFixture[str]):
    run(capsys, "add", "ci", "--user", "build-bot", "--role", "operator", "--approver")

    with psycopg.connect(database) as connection:
        made = connection.execute("SELECT is_hold_approver FROM fcon.api_token").fetchall()
    assert made == [(True,)]


def test_a_token_made_with_publish_may_only_publish(database: str, capsys: pytest.CaptureFixture[str]):
    code, out, _ = run(capsys, "add", "ci-publish", "--user", "build-bot", "--role", "operator", "--publish")

    with psycopg.connect(database) as connection:
        made = connection.execute("SELECT scope FROM fcon.api_token").fetchall()
    said = out.splitlines()[0]
    assert (code, made, said.startswith("made the token ci-publish, an operator's that may only publish, until ")) == (
        0,
        [("publish",)],
        True,
    )


def test_a_publishing_token_below_an_operator_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = run(capsys, "add", "ci-publish", "--user", "build-bot", "--role", "viewer", "--publish")

    assert (code, err.splitlines()) == (
        2,
        [
            (
                "error: the token ci-publish would be a viewer's: a token that may only publish needs an operator or above, "
                "as publishing does."
            ),
            (
                "  Give the token --role operator, for a user who is an operator or above "
                "(fcon users set-role <name> operator)."
            ),
        ],
    )
