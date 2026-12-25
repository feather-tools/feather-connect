"""The `fcon users` commands: `add`, `list`, `disable`, `enable`, `set-role`, `set-grants` and `reset-password`.

`reset-password` is how an administrator who has no other administrator gets back in, on the server's machine
(the owner, 25-Dec-2026); any other reset is done on the Users page too.

They call the users service as `system:cli` in the request's tenant (`default` until M2). The password is asked twice
on a terminal, else read as one line of stdin; it is never printed. Every refusal is a problem through the error
helper.
"""

import getpass
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from typing import TextIO

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.services import cli_caller, open_store
from fcon_cli.settings import DatabaseSettings
from fcon_cli.table import print_table
from fcon_server.store.clock import SystemClock
from fcon_server.users.accounts import NameNotAllowedError, NameTakenError, NewUser, WeakPasswordError, add_user
from fcon_server.users.managing import (
    Grants,
    LastAdministratorError,
    NoSuchUserError,
    disable_user,
    enable_user,
    list_users,
    reset_password,
    set_grants,
    set_role,
    show_user,
)
from fcon_server.users.rights import Role
from fcon_server.users.rules import normal_name

type Ask = Callable[[str], str]


def read_password(stdin: TextIO, ask: Ask = getpass.getpass) -> str:
    """The new user's password: asked twice through `ask` on a terminal, else one line of `stdin`.

    Raises ProblemError when the two typed differ or no password is given.
    """
    if stdin.isatty():
        password = ask("Password: ")
        if ask("The same again: ") != password:
            raise ProblemError(problems.passwords_differ())
    else:
        password = stdin.readline().rstrip("\r\n")
    if not password:
        raise ProblemError(problems.no_password())
    return password


def _with_article(role: Role) -> str:
    """The role with its article: "an administrator", "a viewer"."""
    return f"{'an' if role.value[0] in 'aeiou' else 'a'} {role}"


def add(settings: DatabaseSettings, new: NewUser, stdin: TextIO, out: TextIO) -> None:
    """Add the user `new` with the password read from `stdin`, and say on `out` who was added.

    Raises ProblemError when the database is not ready, no password is given, or the name or password is refused.
    """
    store = open_store(settings)
    password = read_password(stdin)
    try:
        added = add_user(store, cli_caller(), replace(new, password=password))
    except NameNotAllowedError as err:
        raise ProblemError(problems.user_name_not_allowed(err.name)) from None
    except NameTakenError as err:
        raise ProblemError(problems.user_name_taken(err.name)) from None
    except WeakPasswordError as err:
        raise ProblemError(problems.weak_password(err.problem)) from None
    print(f"added the user {added.name}, {_with_article(added.role)}.", file=out)
    if added.must_choose_password:
        print("Their password works for one sign-in; then they choose their own.", file=out)


HEADINGS = ("NAME", "ROLE", "STATE", "HOLDS", "PERSONAL DATA", "DISPLAY NAME")


def _yes_no(given: bool) -> str:
    """A grant as it is written: "yes" or "no"."""
    return "yes" if given else "no"


def show_list(settings: DatabaseSettings, out: TextIO) -> None:
    """Print the users on `out` as a table of name, role, state, the two grants and display name."""
    listed = list_users(open_store(settings), cli_caller())
    if not listed:
        print("no users yet.", file=out)
        return
    rows = [
        (
            user.name,
            user.role.value,
            user.state,
            _yes_no(user.may_decide_holds),
            _yes_no(user.may_see_personal_data),
            user.display_name or "",
        )
        for user in listed
    ]
    print_table([HEADINGS, *rows], out)


@contextmanager
def _refusals() -> Generator[None]:
    """Turn the users service's refusals, no such user or the last administrator, into problems."""
    try:
        yield
    except NoSuchUserError as err:
        raise ProblemError(problems.no_such_user(err.name)) from None
    except LastAdministratorError as err:
        raise ProblemError(problems.only_administrator(str(err))) from None


def disable(settings: DatabaseSettings, name: str, out: TextIO) -> None:
    """Disable the user `name`, ending every session of theirs, and say on `out` whether that changed anything."""
    store = open_store(settings)
    with _refusals():
        changed = disable_user(store, SystemClock(), cli_caller(), name)
    name = normal_name(name)
    print(
        f"disabled the user {name}; every session of theirs has ended." if changed else f"{name} is disabled already.",
        file=out,
    )


def enable(settings: DatabaseSettings, name: str, out: TextIO) -> None:
    """Let the disabled user `name` sign in again, and say on `out` whether that changed anything."""
    store = open_store(settings)
    with _refusals():
        changed = enable_user(store, cli_caller(), name)
    name = normal_name(name)
    print(f"enabled the user {name}." if changed else f"{name} is active already.", file=out)


def change_role(settings: DatabaseSettings, name: str, role: Role, out: TextIO) -> None:
    """Give the user `name` the role `role`, and say on `out` whether that changed anything."""
    store = open_store(settings)
    with _refusals():
        changed = set_role(store, cli_caller(), name, role)
    name = normal_name(name)
    print(f"{name} is now {_with_article(role)}." if changed else f"{name} is {_with_article(role)} already.", file=out)


def change_grants(settings: DatabaseSettings, name: str, grants: Grants, out: TextIO) -> None:
    """Give the user `name` the rights `grants` says, or take them back, and say on `out` which they now have."""
    store = open_store(settings)
    with _refusals():
        changed = set_grants(store, cli_caller(), name, grants)
        user = show_user(store, cli_caller(), name)
    print(
        f"{user.name}, {'from their next page' if changed else 'as before'}: decides holds"
        f" {_yes_no(user.may_decide_holds)}, sees personal data {_yes_no(user.may_see_personal_data)}.",
        file=out,
    )


def reset(settings: DatabaseSettings, name: str, stdin: TextIO, out: TextIO) -> None:
    """Give the user `name` the password read from `stdin` for one sign-in, ending every session of theirs.

    Raises ProblemError when no password is given, the password is refused, or no user has the name.
    """
    store = open_store(settings)
    password = read_password(stdin)
    with _refusals():
        try:
            reset_password(store, SystemClock(), cli_caller(), name, password)
        except WeakPasswordError as err:
            raise ProblemError(problems.weak_password(err.problem)) from None
    print(
        f"reset the password of {normal_name(name)}; every session of theirs has ended, and their API tokens still work.",
        file=out,
    )
    print("The new password works for one sign-in; then they choose their own.", file=out)
