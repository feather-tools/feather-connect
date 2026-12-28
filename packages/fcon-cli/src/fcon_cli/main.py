"""The `fcon` command.

The operator commands (`server`, `db`, `users`, `tokens`, `registry`, `catalog`, `settings`, `connections`,
`connectors`, `secrets`, `data`, `worker`, `workers`) say every problem they stop for through the error helper (fcon_cli.problems)
on stderr, with exit code 2; a connection's test that failed ends with 1. The project commands (`new`, `check`, `run`,
`test`, `build`, fcon_cli.project) and the server commands (`status`, `runs`, `retry`, `holds`, `budgets`, `datasets`, `publish`,
`install`, `withdraw`, `uninstall`, `switch`, `packages`, fcon_cli.server_commands) print a report, as text or
`--json`, and end with 0, 1 or 2.
"""

import argparse
import os
import sys
import threading
import traceback
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NoReturn

from fcon_cli import catalog as catalog_commands
from fcon_cli import connections as connection_commands
from fcon_cli import connectors as connector_commands
from fcon_cli import data as data_commands
from fcon_cli import deliveries as ledger_commands
from fcon_cli import delivering, problems, pushing, server_commands, stored_secrets
from fcon_cli import operator_settings as settings_commands
from fcon_cli import readiness as readiness_commands
from fcon_cli import registry as registry_commands
from fcon_cli import tokens as token_commands
from fcon_cli import users as user_commands
from fcon_cli import worker as worker_command
from fcon_cli import workers as worker_commands
from fcon_cli.db import show_status, upgrade_database
from fcon_cli.logs import configure_logging
from fcon_cli.problems import ProblemError
from fcon_cli.project import commands as project_commands
from fcon_cli.server import run_server
from fcon_cli.settings import (
    DatabaseSettings,
    Settings,
    load_database_settings,
    load_encryption_key,
    load_settings,
    load_sign_in_allow_http,
    load_worker_settings,
)
from fcon_server.store.clock import Clock, SystemClock
from fcon_server.users.accounts import NewUser
from fcon_server.users.managing import Grants
from fcon_server.users.rights import RetiredRoleError, Role, role_given
from fcon_server.users.tokens import NewToken

PROBLEM_EXIT = 2  # a mistake only a person can fix
BUG_EXIT = 1


TEXT_WIDTH = 100  # usage and help wrap here, whatever the terminal's width


class Formatter(argparse.HelpFormatter):
    """argparse's help layout, wrapped at TEXT_WIDTH whatever the terminal's width."""

    def __init__(self, prog: str) -> None:
        super().__init__(prog, width=TEXT_WIDTH)


YES_NO = {"yes": True, "no": False}  # whether a user has a grant, as the command line writes it


class Parser(argparse.ArgumentParser):
    """argparse, with its usage errors said through the error helper.

    Its text is the same on a terminal, in CI and in a log: no colour (Python 3.14 colours it when FORCE_COLOR is set)
    and a fixed width.
    """

    def __init__(self, **kwargs: Any) -> None:
        kwargs["color"] = False
        kwargs.setdefault("formatter_class", Formatter)
        super().__init__(**kwargs)

    def error(self, message: str) -> NoReturn:
        """Stop with a usage problem: argparse's message and the command's usage."""
        raise ProblemError(problems.usage(message, self.format_usage()))


def _role_text(text: str) -> str:
    """The role typed, as it was: one that is none is left to argparse, which lists the choices.

    Raises ProblemError for a retired role, which argparse would only call an invalid choice.
    """
    try:
        role_given(text)
    except RetiredRoleError as err:
        raise ProblemError(problems.role_retired(str(err))) from None
    except ValueError:
        pass  # argparse says so, with the choices
    return text


def _add_user_parsers(commands: Any) -> None:
    """Adds `fcon users` and its commands to the command line's subcommands."""
    users = commands.add_parser("users", help="add the people who sign in to the dashboard")
    users_commands = users.add_subparsers(dest="users_command", required=True, metavar="command")
    add = users_commands.add_parser(
        "add", help="add a user; the password is asked for, or read as one line of stdin when not a terminal"
    )
    add.add_argument("name", help="1 to 64 lowercase letters, digits and . _ - @ +; an email address works")
    role = add.add_mutually_exclusive_group()
    role.add_argument("--admin", action="store_true", help="an administrator (the first user always is)")
    role.add_argument(
        "--role", type=_role_text, choices=[r.value for r in Role], help="the user's role (default viewer)"
    )
    add.add_argument("--display-name", help="the name shown beside the user name")
    add.add_argument("--approver", action="store_true", help="they may decide holds, from an operator up")
    add.add_argument(
        "--personal-data", action="store_true", help="they may see personal data unmasked on the dashboard"
    )
    users_commands.add_parser("list", help="list the users, with their role, state and grants")
    disable = users_commands.add_parser("disable", help="disable a user: every session of theirs ends at once")
    disable.add_argument("name", help="the user's name")
    enable = users_commands.add_parser("enable", help="let a disabled user sign in again")
    enable.add_argument("name", help="the user's name")
    set_role = users_commands.add_parser("set-role", help="give a user another role, from their next page")
    set_role.add_argument("name", help="the user's name")
    set_role.add_argument("role", type=_role_text, choices=[r.value for r in Role], help="the new role")
    set_grants = users_commands.add_parser(
        "set-grants", help="give a user a right besides their role, or take it back; with none given, show them"
    )
    set_grants.add_argument("name", help="the user's name")
    set_grants.add_argument("--approver", choices=YES_NO, help="whether they may decide holds, from an operator up")
    set_grants.add_argument("--personal-data", choices=YES_NO, help="whether they may see personal data unmasked")
    reset = users_commands.add_parser(
        "reset-password",
        help="give a user who lost their password one that works for one sign-in; every session of theirs ends",
    )
    reset.add_argument("name", help="the user's name")


def _parser() -> argparse.ArgumentParser:
    """The command line's parser: the operator commands, each with its own commands, and the project commands."""
    parser = Parser(prog="fcon", description="Feather Connect's command line.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    server = commands.add_parser("server", help="start the server")
    server.add_argument("--host", help="the address to listen on (FCON_HOST, default 127.0.0.1)")
    server.add_argument("--port", type=int, help="the port to listen on (FCON_PORT, else PORT, default 8080)")
    db = commands.add_parser("db", help="upgrade the database, or see what has been applied")
    db_commands = db.add_subparsers(dest="db_command", required=True, metavar="command")
    db_commands.add_parser(
        "upgrade", help="apply every waiting upgrade (FCON_MIGRATION_DATABASE_URL, else FCON_DATABASE_URL)"
    )
    db_commands.add_parser("status", help="list the upgrades applied, with when they ran, and those waiting")
    _add_user_parsers(commands)
    catalog = commands.add_parser("catalog", help="record what a package version declares, or list the catalog")
    catalog_commands_parser = catalog.add_subparsers(dest="catalog_command", required=True, metavar="command")
    record = catalog_commands_parser.add_parser(
        "record", help="record the flows, datasets and routes a package version's definitions file declares"
    )
    record.add_argument("file", help="the definitions file: JSON in UTF-8, at most 1 MB")
    catalog_commands_parser.add_parser("list", help="list every flow, dataset and route the code declares now")
    _add_settings_parser(commands)
    _add_readiness_parser(commands)
    _add_connections_parser(commands)
    _add_connectors_parser(commands)
    _add_data_commands(commands)
    _add_tokens_parser(commands)
    registry_commands.add_parsers(commands)
    stored_secrets.add_parsers(commands)
    worker = commands.add_parser("worker", help="run a worker: it runs the work of the package versions it hosts")
    worker.add_argument(
        "--package",
        action="append",
        type=Path,
        default=[],
        help="a package's folder to host (repeatable); with none, the worker plans and seals but reads nothing",
    )
    worker.add_argument(
        "--check-isolation",
        action="store_true",
        help="check whether this machine lets a worker keep its package hosts apart, then stop",
    )
    workers = commands.add_parser("workers", help="list the workers, and the package versions no worker hosts")
    workers.add_argument("--json", action="store_true", help="answer in JSON")
    project_commands.add_parsers(commands)
    server_commands.add_parsers(commands)
    return parser


def _add_readiness_parser(commands: Any) -> None:
    """`fcon readiness <flow>` and `fcon readiness close <flow> <period start>` (events-and-readiness, decision 8)."""
    readiness = commands.add_parser(
        "readiness", help="list the periods of a flow that waits for its data, or close one: close <flow> <start>"
    )
    readiness.add_argument("words", nargs="+", metavar="flow", help="the flow's full name, or close <flow> <start>")
    readiness.add_argument("--json", action="store_true", help="print JSON")
    readiness.add_argument("--split", help="the split value of the period closed, when the flow is split")
    readiness.add_argument("--reason", help="why the period is closed (needed to close)")


def _readiness_command(args: argparse.Namespace) -> None:
    """Run `fcon readiness <flow>`, or `fcon readiness close <flow> <period start>`, against the settings' database.

    A flow's full name has a dot, so it is never the word `close`.
    """
    settings = load_database_settings(os.environ, Path.cwd())
    words: list[str] = args.words
    match words:
        case [name]:
            readiness_commands.show(settings, name, sys.stdout, as_json=args.json)
        case ["close", name, starts]:
            readiness_commands.close(settings, (name, starts, args.split), args.reason, sys.stdout)
        case _:
            raise ProblemError(problems.readiness_usage())


def _add_settings_parser(commands: Any) -> None:
    """`fcon settings`: show, set, clear and list the operator's settings of flows, datasets and routes."""
    settings = commands.add_parser("settings", help="see and change the operator's settings of the catalog")
    settings_parser = settings.add_subparsers(dest="settings_command", required=True, metavar="command")
    show = settings_parser.add_parser("show", help="show every setting of a flow, dataset or route, and who set it")
    show.add_argument("name", help="the flow's, dataset's or route's full name")
    change = settings_parser.add_parser("set", help="set the operator's value of a setting")
    change.add_argument("name", help="the flow's, dataset's or route's full name")
    change.add_argument("setting", help="the setting's name, such as look-back")
    change.add_argument("value", help="the value, such as 3d")
    clear = settings_parser.add_parser(
        "clear", help="clear the operator's value: the code's or the default is in force"
    )
    clear.add_argument("name", help="the flow's, dataset's or route's full name")
    clear.add_argument("setting", help="the setting's name, such as look-back")
    for each in (change, clear):
        each.add_argument("--reason", help="why, for the audit log (needed when FCON_PROTECTED is on)")
    settings_parser.add_parser("list", help="list every value operators have set, flagged when no longer in the code")


def _add_connections_parser(commands: Any) -> None:
    """`fcon connections`: list, show, set, clear, set-secret, clear-secret and test the connections the code names."""
    connections = commands.add_parser("connections", help="see, change and test the connections' settings and secrets")
    parser = connections.add_subparsers(dest="connections_command", required=True, metavar="command")
    parser.add_parser("list", help="list the connections: what uses each, what is set, the last test")
    show = parser.add_parser("show", help="show a connection's settings and secrets, their sources and versions")
    show.add_argument("name", help="the connection's name, such as erp-prices")
    change = parser.add_parser("set", help="set the operator's value of a connection's setting")
    change.add_argument("name", help="the connection's name")
    change.add_argument("setting", help="the setting's name, such as base_address")
    change.add_argument("value", help="the value")
    clear = parser.add_parser("clear", help="clear the operator's value: the code's is in force")
    clear.add_argument("name", help="the connection's name")
    clear.add_argument("setting", help="the setting's name")
    secret = parser.add_parser(
        "set-secret", help="set or replace a secret: asked for on a terminal, else one line of stdin; never shown"
    )
    secret.add_argument("name", help="the connection's name")
    secret.add_argument("secret", help="the secret's name, such as erp-api-key")
    clear_secret = parser.add_parser(
        "clear-secret", help="clear the write side's own client secret: it then uses the read side's"
    )
    clear_secret.add_argument("name", help="the connection's name")
    clear_secret.add_argument("secret", help="the secret's name, such as write.client-secret")
    for each in (change, clear, secret, clear_secret):
        each.add_argument("--reason", help="why, for the audit log (every change needs one)")
        each.add_argument("--version", type=int, help="the version show gave: refused if changed since")
    test = parser.add_parser("test", help="test a connection with a package's code; exit 1 when it fails")
    test.add_argument("name", help="the connection's name")
    test.add_argument("--package", type=Path, required=True, help="the folder of a package that uses it")


def _add_connectors_parser(commands: Any) -> None:
    """`fcon connectors`: list the connector packages in use; check one's connection, as `fcon connections test` does."""
    connectors = commands.add_parser(
        "connectors", help="list the connector packages the code uses, and check their connections"
    )
    parser = connectors.add_subparsers(dest="connectors_command", required=True, metavar="command")
    parser.add_parser("list", help="list the connector packages the recorded code uses, with what each can do")
    check = parser.add_parser("check", help="run a connection's self-check with a package's code; exit 1 when it fails")
    check.add_argument("name", help="the connection's name, such as shop-till")
    check.add_argument("--package", type=Path, required=True, help="the folder of a package that uses it")


def _connections_command(args: argparse.Namespace) -> int:
    """Run the `fcon connections` command in `args` against the database the settings name; gives its exit code.

    `fcon connectors check` is `fcon connections test`: one code path (connector-packages, design
    decision 5). Each change, refusal and test logs one line on stderr, never a secret's value.
    """
    settings = load_database_settings(os.environ, Path.cwd())
    configure_logging("", sys.stderr)
    command = args.connections_command if args.command == "connections" else "test"
    if command == "list":
        connection_commands.show_list(settings, sys.stdout)
    elif command == "show":
        connection_commands.show(settings, args.name, sys.stdout)
    elif command == "test":
        key = load_encryption_key(os.environ, Path.cwd())
        allow_http = load_sign_in_allow_http(os.environ, Path.cwd())
        return connection_commands.test(settings, args.name, args.package, key, allow_http, sys.stdout)
    else:
        name = args.secret if command in ("set-secret", "clear-secret") else args.setting
        change = connection_commands.Change(args.name, name, args.reason, args.version)
        if command == "set":
            allow_http = load_sign_in_allow_http(os.environ, Path.cwd())
            connection_commands.set_value(settings, change, args.value, allow_http, sys.stdout)
        elif command == "clear":
            allow_http = load_sign_in_allow_http(os.environ, Path.cwd())
            connection_commands.clear(settings, change, allow_http, sys.stdout)
        elif command == "clear-secret":
            connection_commands.clear_secret_value(settings, change, sys.stdout)
        else:
            key = load_encryption_key(os.environ, Path.cwd())
            connection_commands.set_secret_value(settings, change, key, sys.stdin, sys.stdout)
    return 0


def _add_tokens_parser(commands: Any) -> None:
    """`fcon tokens`: add, list and revoke the API tokens the server commands send (server-commands decision 1)."""
    tokens = commands.add_parser("tokens", help="make the API tokens the server commands send, list and revoke them")
    tokens_parser = tokens.add_subparsers(dest="tokens_command", required=True, metavar="command")
    add = tokens_parser.add_parser("add", help="make a token; it is printed once")
    add.add_argument("name", help="1 to 64 of a-z, 0-9, . _ and -, such as ci")
    add.add_argument("--user", required=True, help="the user it belongs to: it never acts above them")
    add.add_argument(
        "--role",
        required=True,
        type=_role_text,
        choices=[role.value for role in token_commands.TOKEN_ROLES],
        help="the token's role",
    )
    add.add_argument("--personal-data", action="store_true", help="it may see personal data unmasked")
    add.add_argument("--approver", action="store_true", help="it may decide holds, when its user may too")
    add.add_argument(
        "--publish",
        action="store_true",
        help="it may only publish package versions (a CI's token): an operator or above",
    )
    add.add_argument("--expires-in-days", type=int, default=90, metavar="N", help="1 to 365 (default 90)")
    tokens_parser.add_parser("list", help="list the tokens, with their user, role, state and expiry; never a token")
    revoke = tokens_parser.add_parser("revoke", help="revoke a token: it stops working at once")
    revoke.add_argument("name", help="the token's name")


def _tokens_command(args: argparse.Namespace) -> None:
    """Run the `fcon tokens` command in `args` against the database the settings name."""
    settings = load_database_settings(os.environ, Path.cwd())
    match args.tokens_command:
        case "add":
            new = NewToken(
                args.name,
                args.user,
                Role(args.role),
                args.personal_data,
                args.expires_in_days,
                args.approver,
                may_only_publish=args.publish,
            )
            token_commands.add(settings, new, sys.stdout)
        case "list":
            token_commands.show_list(settings, sys.stdout)
        case _:
            token_commands.revoke(settings, args.name, sys.stdout)


def _add_data_commands(commands: Any) -> None:
    """The `fcon data read|versions|record|push` commands (stored-versions, design decision 12; events-and-readiness, 10)."""
    data = commands.add_parser(
        "data", help="read records into a dataset, list its versions, follow a record, push events"
    )
    data_commands = data.add_subparsers(dest="data_command", required=True, metavar="command")
    read = data_commands.add_parser("read", help="read a JSON-lines file into the dataset as one read")
    read.add_argument("dataset", help="the dataset's full name in the catalog")
    read.add_argument("file", type=Path, help="the records: one JSON object a line")
    read.add_argument("--key", required=True, help="the field that identifies a record")
    read.add_argument(
        "--by", default="", help="the slices, in order: shop, day:ordered_at, month:ordered_at, bucket:32"
    )
    read.add_argument("--time-zone", default="UTC", help="the zone days and months are in (default UTC)")
    read.add_argument("--fields", help="the fields a record's fingerprint covers, comma-separated (default all)")
    read.add_argument("--complete", action="store_true", help="a complete read of the slices named by --slice")
    read.add_argument(
        "--slice", action="append", default=[], help="a slice read in full, such as shop=12,day=2026-10-18"
    )
    read.add_argument("--allow-empty", action="store_true", help="a complete read may empty a slice")
    versions = data_commands.add_parser("versions", help="list the dataset's slices and their versions")
    versions.add_argument("dataset", help="the dataset's full name in the catalog")
    versions.add_argument("--records", action="store_true", help="each version's records, under it")
    record = data_commands.add_parser("record", help="follow one record by its key")
    record.add_argument("dataset", help="the dataset's full name in the catalog")
    record.add_argument("key", help="the record's key")
    record.add_argument("--as-of", type=int, metavar="N", help="the record as it was at commit N")
    push = data_commands.add_parser("push", help="push a JSON-lines file of events to a dataset fed by events")
    push.add_argument("dataset", help="the dataset's full name in the catalog")
    push.add_argument(
        "file", type=Path, help='the events, one a line: {"id": ..., "record": {...}} or {"id": ..., "key": ...}'
    )
    _add_ledger_commands(data_commands)


def _add_ledger_commands(data_commands: Any) -> None:
    """The delivery ledger's `fcon data` commands (delivery-ledger, #36)."""
    deliver = data_commands.add_parser(
        "deliver",
        help="work a route's deliveries with the project's destination",
        description=(
            "Sends a route's deliveries in this process, with the project's destination, without a worker: "
            "a developer's tool. On workers, the deliver task does this."
        ),
    )
    deliver.add_argument("route", help="the route's full name in the catalog")
    deliver.add_argument("--project", type=Path, default=None, help="the project's folder (default: here)")
    for command, text in (
        ("deliveries", "list a route's starts and deliveries"),
        ("set-aside", "list the records set aside on a route"),
        ("waiting", "list the records waiting for approval or a parent"),
    ):
        listing = data_commands.add_parser(command, help=text)
        listing.add_argument("route", help="the route's full name in the catalog")
        listing.add_argument("--json", action="store_true", help="print JSON")
    follow = data_commands.add_parser("follow", help="follow a record to the destination")
    follow.add_argument("key", help="the record's key")
    follow.add_argument("--route", required=True, help="the route's full name in the catalog")
    follow.add_argument("--json", action="store_true", help="print JSON")
    xref = data_commands.add_parser("xref", help="show, or correct, the destination's id of a record")
    xref.add_argument("route", help="the route's full name in the catalog")
    xref.add_argument("key", help="the record's key")
    xref.add_argument("--set", dest="dest_id", help="the destination's id to keep instead")
    xref.add_argument("--reason", help="why the id is corrected (needed with --set)")
    xref.add_argument("--json", action="store_true", help="print JSON")
    retry = data_commands.add_parser("retry", help="send a failed delivery again")
    retry.add_argument("delivery", help="the delivery's id")
    resend = data_commands.add_parser("resend", help="send a set-aside record again")
    resend.add_argument("record", help="the set-aside record's id")
    supersede = data_commands.add_parser("supersede", help="supersede a failed delivery by a later one")
    supersede.add_argument("delivery", help="the failed delivery's id")
    supersede.add_argument("--by", required=True, help="the later delivery's id")
    for command, text in (
        ("skip", "skip a delivery"),
        ("replay", "send a delivery's version again"),
        ("reverse", "undo an applied delivery at the destination"),
        ("dismiss", "close a set-aside record"),
    ):
        moved = data_commands.add_parser(command, help=text)
        moved.add_argument("id", help="the delivery's id (the set-aside record's, for dismiss)")
        moved.add_argument("--reason", required=True, help="why")


def _ledger_command(args: argparse.Namespace, settings: DatabaseSettings) -> bool:
    """Runs a delivery ledger's `fcon data` command other than `deliver`; False for another command."""
    out, as_json = sys.stdout, getattr(args, "json", False)
    commands: dict[str, Callable[[], None]] = {
        "deliveries": lambda: ledger_commands.show_deliveries(settings, args.route, out, as_json=as_json),
        "set-aside": lambda: ledger_commands.show_set_aside(settings, args.route, out, as_json=as_json),
        "waiting": lambda: ledger_commands.show_waiting(settings, args.route, out, as_json=as_json),
        "follow": lambda: ledger_commands.follow(settings, args.route, args.key, out, as_json=as_json),
        "xref": lambda: _xref(args, settings),
        "retry": lambda: ledger_commands.retry(settings, args.delivery, out),
        "resend": lambda: ledger_commands.resend(settings, args.record, out),
        "supersede": lambda: ledger_commands.supersede(settings, args.delivery, args.by, out),
        "skip": lambda: ledger_commands.skip(settings, args.id, args.reason, out),
        "replay": lambda: ledger_commands.replay(settings, args.id, args.reason, out),
        "reverse": lambda: ledger_commands.reverse(settings, args.id, args.reason, out),
        "dismiss": lambda: ledger_commands.dismiss(settings, args.id, args.reason, out),
    }
    command = commands.get(args.data_command)
    if command is None:
        return False
    command()
    return True


def _xref(args: argparse.Namespace, settings: DatabaseSettings) -> None:
    """`fcon data xref`: shows the key's id at the destination, or corrects it with --set, saying why."""
    if args.dest_id is None:
        ledger_commands.show_xref(settings, args.route, args.key, sys.stdout, as_json=args.json)
        return
    if not args.reason:
        raise ProblemError(problems.needs_a_reason("correcting an id needs a reason"))
    ledger_commands.set_xref(settings, (args.route, args.key), args.dest_id, args.reason, sys.stdout)


def _data_command(args: argparse.Namespace) -> int:
    """Run the `fcon data` command in `args` against the database the settings name; gives its exit code."""
    settings = load_database_settings(os.environ, Path.cwd())
    data_commands.printable(sys.stdout)
    if args.data_command == "deliver":
        return delivering.deliver(settings, args.route, args.project or Path.cwd(), sys.stdout)
    if _ledger_command(args, settings):
        return 0
    if args.data_command == "versions":
        data_commands.versions(settings, args.dataset, sys.stdout, with_records=args.records)
        return 0
    if args.data_command == "record":
        data_commands.record(settings, args.dataset, args.key, sys.stdout, args.as_of)
        return 0
    if args.data_command == "push":
        pushing.push(settings, args.dataset, args.file, sys.stdout)
        return 0
    fields = tuple(name.strip() for name in args.fields.split(",")) if args.fields else None
    options = data_commands.ReadOptions(
        args.dataset, args.file, args.key, args.by, args.time_zone, fields, tuple(args.slice), args.complete,
        args.allow_empty,
    )  # fmt: skip
    data_commands.read(settings, options, sys.stdout)
    return 0


def _users_command(args: argparse.Namespace) -> None:
    """Run the `fcon users` command in `args` against the database the settings name."""
    settings = load_database_settings(os.environ, Path.cwd())
    match args.users_command:
        case "add":
            role = Role.ADMINISTRATOR if args.admin else Role(args.role or Role.VIEWER)
            new = NewUser(args.name, "", role, args.display_name, args.approver, args.personal_data)
            user_commands.add(settings, new, sys.stdin, sys.stdout)
        case "list":
            user_commands.show_list(settings, sys.stdout)
        case "disable":
            user_commands.disable(settings, args.name, sys.stdout)
        case "enable":
            user_commands.enable(settings, args.name, sys.stdout)
        case "set-role":
            user_commands.change_role(settings, args.name, Role(args.role), sys.stdout)
        case "reset-password":
            user_commands.reset(settings, args.name, sys.stdin, sys.stdout)
        case _:
            grants = Grants(YES_NO.get(args.approver), YES_NO.get(args.personal_data))
            user_commands.change_grants(settings, args.name, grants, sys.stdout)


def _catalog_command(args: argparse.Namespace) -> None:
    """Run the `fcon catalog` command in `args` against the database the settings name.

    The catalog's log lines (one per recording, a warning per flagged value) go to stderr.
    """
    settings = load_database_settings(os.environ, Path.cwd())
    configure_logging("", sys.stderr)
    if args.catalog_command == "record":
        catalog_commands.record_file(settings, args.file, sys.stdout)
    else:
        catalog_commands.show_list(settings, sys.stdout)


def _settings_command(args: argparse.Namespace) -> None:
    """Run the `fcon settings` command in `args` against the database the settings name."""
    settings = load_database_settings(os.environ, Path.cwd())
    match args.settings_command:
        case "show":
            settings_commands.show(settings, args.name, sys.stdout)
        case "set":
            settings_commands.set_value(settings, (args.name, args.setting, args.value), args.reason, sys.stdout)
        case "clear":
            settings_commands.clear(settings, args.name, args.setting, args.reason, sys.stdout)
        case _:
            settings_commands.show_list(settings, sys.stdout)


def _database_command(command: str, clock: Clock) -> None:
    """Run `fcon db upgrade`, or `fcon db status` for any other command, against the database the settings name."""
    settings = load_database_settings(os.environ, Path.cwd())
    if command == "upgrade":
        upgrade_database(settings, clock, sys.stdout, sys.stderr)
    else:
        show_status(settings, sys.stdout)


def _registry_command(args: argparse.Namespace) -> None:
    """Run the `fcon registry` command in `args` against the database the settings name (package-registry, decision 6)."""
    registry_commands.run_command(args, sys.stdin, sys.stdout)


def _secrets_command(args: argparse.Namespace) -> int:
    """Run the `fcon secrets` command in `args` with the database and the keys the settings give; gives its exit code."""
    return stored_secrets.run_command(args, sys.stdout)


# The commands an administrator runs on the server's machine: the people, their API tokens, the registry's indexes and
# limits, the key of the stored secrets. One that gives no exit code ends with 0.
_ADMINISTRATION_COMMANDS: dict[str, Callable[[argparse.Namespace], int | None]] = {
    "users": _users_command,
    "tokens": _tokens_command,
    "registry": _registry_command,
    "secrets": _secrets_command,
}

# The commands on the catalog's entries: what the code declares, their settings, a waiting flow's periods.
_CATALOG_COMMANDS: dict[str, Callable[[argparse.Namespace], None]] = {
    "catalog": _catalog_command,
    "settings": _settings_command,
    "readiness": _readiness_command,
}


def _operator_command(args: argparse.Namespace, clock: Clock | None) -> int | None:
    """Runs an operator command: `fcon db`, `users`, `tokens`, `registry`, `data`, `catalog`, `settings` or `readiness`.

    Or `connections`, `connectors`, `secrets`, `worker` or `workers`. Gives its exit code; None for
    `fcon server`, which `main` starts.
    """
    match args.command:
        case "db":
            _database_command(args.db_command, clock or SystemClock())
        case "users" | "tokens" | "registry" | "secrets":
            return _ADMINISTRATION_COMMANDS[args.command](args) or 0
        case "data":
            return _data_command(args)
        case "catalog" | "settings" | "readiness":
            _CATALOG_COMMANDS[args.command](args)
        case "connectors" if args.connectors_command == "list":
            connector_commands.show_list(load_database_settings(os.environ, Path.cwd()), sys.stdout)
        case "connections" | "connectors":
            return _connections_command(args)
        case "worker" if args.check_isolation:
            worker_command.show_isolation(load_worker_settings(os.environ, Path.cwd()), sys.stdout)
        case "worker":
            configure_logging("", sys.stderr)  # without it, only warnings come out
            stop = threading.Event()
            worker_command.stop_on_signals(stop)
            worker_settings = load_worker_settings(os.environ, Path.cwd())
            worker_command.run(load_database_settings(os.environ, Path.cwd()), args.package, stop, worker_settings)
        case "workers":
            settings = load_database_settings(os.environ, Path.cwd())
            worker_commands.show_list(settings, sys.stdout, as_json=args.json)
        case _:
            return None
    return 0


def main(
    argv: Sequence[str] | None = None, serve: Callable[[Settings], None] = run_server, clock: Clock | None = None
) -> int:
    """Run the command in `argv` (else the process's arguments) and give its exit code.

    0 when it succeeds, 2 for a problem a person can fix, 1 for a bug, said on stderr with its traceback. `serve`
    starts the server once the settings are read, and `clock` says when upgrades ran (a test gives its own of each).
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        parser = _parser()
        args, rest = parser.parse_known_args(arguments)
        if rest and args.command != "test":  # only `fcon test` passes what it does not know on, to pytest
            parser.error(f"unrecognized arguments: {' '.join(rest)}")
        if args.command in project_commands.COMMANDS:
            return project_commands.run_command(args, rest, cwd=Path.cwd(), environ=os.environ, out=sys.stdout)
        if args.command in server_commands.COMMANDS:
            return server_commands.run_command(args, cwd=Path.cwd(), environ=os.environ, out=sys.stdout)
        if (code := _operator_command(args, clock)) is not None:
            return code
        settings = load_settings(os.environ, Path.cwd(), host=args.host, port=args.port)
        configure_logging(settings.log_format, sys.stderr)
        serve(settings)
    except ProblemError as err:
        if "--json" in arguments:  # a project command used wrongly still answers in JSON
            command = next((each for each in arguments if not each.startswith("-")), "")
            return project_commands.usage_report(command, err.problem.what.rstrip("."), sys.stdout)
        print(err.problem.text(), file=sys.stderr)
        return PROBLEM_EXIT
    except Exception:  # noqa: BLE001 - any other failure is a bug, said as one
        print(problems.bug().text(), file=sys.stderr)
        print(traceback.format_exc().rstrip(), file=sys.stderr)
        return BUG_EXIT
    # A stop signal ends the server with SystemExit(0) (fcon_cli.server), so
    # Uvicorn returns here only if it could not start the app.
    return BUG_EXIT  # pragma: no cover - no test makes Uvicorn fail to start on a bound socket


def entry() -> NoReturn:
    """Run the command and end the process with its exit code."""
    sys.exit(main())
