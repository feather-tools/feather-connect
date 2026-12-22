"""The `fcon registry` commands: the package indexes libraries are fetched from, and the registry's limits.

An administrator runs them on the server's machine, like `fcon tokens` and `fcon users`: on the
database the settings name, as `system:fcon-registry` in the request's tenant, through
`fcon_server.registry.administration`, which audits every change (package-registry, design
decision 6). An index's password is asked twice on a terminal, else read as one line of stdin,
sealed under FCON_ENCRYPTION_KEY and never printed: the list says only whether one is set. Every
refusal is a problem through the error helper.
"""

import argparse
import os
from pathlib import Path
from typing import Any, TextIO

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.services import cli_caller, open_store
from fcon_cli.settings import DatabaseSettings, load_database_settings, load_encryption_key
from fcon_cli.table import print_table
from fcon_cli.users import read_password
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.registry.administration import (
    IndexAddressNotAllowedError,
    IndexListedAlreadyError,
    LimitsChange,
    NewIndex,
    NoKeyForPasswordError,
    NoSuchIndexError,
    add_index,
    list_indexes,
    remove_index,
    set_limits,
    show_limits,
)
from fcon_server.registry.indexes import PYPI
from fcon_server.registry.limits import Limits, shown_bytes
from fcon_server.users.rights import Caller

ACTOR = "system:fcon-registry"
MEGABYTE, GIGABYTE = 1_000_000, 1_000_000_000  # decimal units, as the limits are shown
MOST = 1_000_000  # the largest value of a limit's option: a million MB, GB or publishes, within the columns' types
INDEX_HEADINGS = ("ADDRESS", "USERNAME", "PASSWORD")
LIMIT_HEADINGS = ("LIMIT", "NOW", "CHANGE WITH")


def _limit(text: str) -> int:
    """A limit's option: a whole number from 1 to `MOST`; argparse refuses anything else."""
    if not text.isdigit() or not 1 <= int(text) <= MOST:
        raise argparse.ArgumentTypeError(f"not a whole number from 1 to {MOST}: {text}")
    return int(text)


def add_parsers(commands: Any) -> None:
    """Adds `fcon registry indexes add | remove | list` and `fcon registry limits` to the command line's subcommands."""
    registry = commands.add_parser(
        "registry", help="the package indexes libraries are fetched from, and the registry's limits (an administrator)"
    )
    registry_commands = registry.add_subparsers(dest="registry_command", required=True, metavar="command")
    indexes = registry_commands.add_parser("indexes", help="list, add and remove the package indexes asked, in order")
    index_commands = indexes.add_subparsers(dest="indexes_command", required=True, metavar="command")
    add = index_commands.add_parser("add", help="add a package index, asked after those listed before it")
    add.add_argument("url", help="the address of the index's simple API, over https, such as https://pypi.org/simple/")
    add.add_argument("--username", help="the username the index takes, if any")
    add.add_argument(
        "--password",
        action="store_true",
        help="the index takes a password: asked for, or read as one line of stdin when not a terminal; never shown",
    )
    remove = index_commands.add_parser("remove", help="take a package index off the list")
    remove.add_argument("url", help="the index's address, as fcon registry indexes list shows it")
    index_commands.add_parser("list", help="list the package indexes in the order they are asked; never a password")
    limits = registry_commands.add_parser("limits", help="show the registry's limits, or change those given")
    limits.add_argument("--file-mb", type=_limit, metavar="N", help="the most a package file may have, in MB (500)")
    limits.add_argument("--quota-gb", type=_limit, metavar="N", help="the most the registry may hold, in GB (10)")
    limits.add_argument(
        "--publishes-per-hour",
        type=_limit,
        metavar="N",
        help="the most versions a token or user publishes an hour (20)",
    )


def _caller() -> Caller:
    """The registry command as the caller: every right, as `system:fcon-registry`."""
    return cli_caller(actor=ACTOR)


def add(settings: DatabaseSettings, new: NewIndex, key: EncryptionKey | None, out: TextIO) -> None:
    """Adds the index `new`, its password sealed under `key`, and says on `out` what was added, never the password.

    Raises ProblemError for an address not allowed, an index listed already, or a password with no key.
    """
    store = open_store(settings)
    try:
        added = add_index(store, _caller(), new, key)
    except IndexAddressNotAllowedError as err:
        raise ProblemError(problems.index_address_not_allowed(str(err))) from None
    except IndexListedAlreadyError as err:
        raise ProblemError(problems.index_listed_already(err.url)) from None
    except NoKeyForPasswordError as err:
        raise ProblemError(problems.index_password_needs_key(str(err))) from None
    given = [f"the username {added.username}"] if added.username else []
    given += ["a password"] if added.has_password else []
    with_what = f", with {' and '.join(given)}" if given else ""
    print(f"added the package index {added.url}{with_what}.", file=out)
    print(f"Libraries are fetched from the listed indexes only, in order: list {PYPI.url} too to keep it.", file=out)


def remove(settings: DatabaseSettings, url: str, out: TextIO) -> None:
    """Takes the index `url` off the list and says so on `out`; raises ProblemError for an address not allowed or not listed."""
    store = open_store(settings)
    try:
        remove_index(store, _caller(), url)
    except IndexAddressNotAllowedError as err:
        raise ProblemError(problems.index_address_not_allowed(str(err))) from None
    except NoSuchIndexError as err:
        raise ProblemError(problems.no_such_index(err.url)) from None
    print(f"removed the package index {url}.", file=out)


def show_list(settings: DatabaseSettings, out: TextIO) -> None:
    """Prints on `out` the indexes as a table of address, username and whether a password is set; PyPI's when none."""
    listed = list_indexes(open_store(settings), _caller())
    if not listed:
        print(f"no package indexes are listed: libraries are fetched from PyPI's, {PYPI.url}.", file=out)
        return
    rows = [(each.url, each.username or "-", "set" if each.has_password else "not set") for each in listed]
    print_table([INDEX_HEADINGS, *rows], out)


def _print_limits(limits: Limits, out: TextIO) -> None:
    """Prints on `out` the limits as a table of each limit, its value now and the option that changes it."""
    rows = [
        ("a package file's size", shown_bytes(limits.file_bytes), "--file-mb"),
        ("the registry's quota", shown_bytes(limits.quota_bytes), "--quota-gb"),
        ("publishes an hour, per token or user", str(limits.publishes_per_hour), "--publishes-per-hour"),
    ]
    print_table([LIMIT_HEADINGS, *rows], out)


def change_limits(settings: DatabaseSettings, change: LimitsChange, out: TextIO) -> None:
    """Sets the limits `change` gives and prints them all on `out`; with none given, only prints them."""
    store = open_store(settings)
    if change == LimitsChange():
        _print_limits(show_limits(store, _caller()), out)
        return
    limits = set_limits(store, _caller(), change)
    print("set the registry's limits.", file=out)
    _print_limits(limits, out)


def _in_bytes(count: int | None, unit_bytes: int) -> int | None:
    """`count` units of `unit_bytes` bytes each, None when not given."""
    return None if count is None else count * unit_bytes


def run_command(args: argparse.Namespace, stdin: TextIO, out: TextIO) -> None:
    """Runs the `fcon registry` command in `args` against the database the settings name, reading a password from `stdin`."""
    settings = load_database_settings(os.environ, Path.cwd())
    if args.registry_command == "limits":
        change = LimitsChange(
            _in_bytes(args.file_mb, MEGABYTE), _in_bytes(args.quota_gb, GIGABYTE), args.publishes_per_hour
        )
        change_limits(settings, change, out)
        return
    match args.indexes_command:
        case "add":
            key = load_encryption_key(os.environ, Path.cwd())
            password = read_password(stdin) if args.password else None
            add(settings, NewIndex(args.url, args.username, password), key, out)
        case "remove":
            remove(settings, args.url, out)
        case _:
            show_list(settings, out)
