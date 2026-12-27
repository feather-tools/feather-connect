"""The `fcon connections` commands: `list`, `show`, `set`, `clear`, `set-secret`, `clear-secret` and `test` (connection-secrets decision 9).

They act as `system:cli` in the request's tenant, through the connections service, with the key
for secrets FCON_ENCRYPTION_KEY when it is set. A change takes `--reason`, which every change
needs, and may take `--version`, the version `show` gave, so it applies only if nobody changed the
value since. `set-secret` reads the value without echo on a terminal, else as the first line of
standard input, never from an argument, and never prints it. `clear-secret` clears the write
side's own client secret where the package lets the write side take the read side's (issue 218),
and is refused for any other secret. `test` runs the connector's test of
a package folder's code (checked against the catalog, as a worker checks it), says ok or why it
failed, and exits with 1 when it failed; `fcon connectors check` runs the same. A connector
package's connection is tested by its self-check: `test` then prints its lines under the first
line, a side's, a stream's and an operation's indented ("  read side: ok, signed in"), a
warning not ("warning: ..."), and `show` prints the last test's lines under its own. A side's
setting or secret is named `<side>.<name>` (`read.api-key`). For a connection that signs in with
OAuth2, `show` prints one line per set side, "Sign-in (read side): signed in until <time>", in the
words of the connection's page (issue 88, UI checklist); where the write side takes the read
side's client, its client id's source reads "read side" and its client secret "Set (the read
side's)" (issue 218); for one whose operator chooses how each
side signs in, a line for each side: "ready", what isn't set, or "not chosen yet". Every refusal is a problem through the
error helper.
"""

import getpass
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.services import cli_caller, open_store
from fcon_cli.settings import DatabaseSettings
from fcon_cli.table import print_table
from fcon_cli.worker import checked_code
from fcon_sdk.boundary.self_check import CheckLine
from fcon_server.connections.changing import Target, clear_secret, clear_setting, set_secret, set_setting
from fcon_server.connections.refusals import ConnectionRefusedError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.self_check import line_text
from fcon_server.connections.shown_values import ShownSecret, ShownSetting, Source
from fcon_server.connections.sides_shown import side_words
from fcon_server.connections.sign_in_shown import sign_in_words
from fcon_server.connections.testing import run_connection_test
from fcon_server.connections.viewing import LastTest, ShownConnection, show_connection
from fcon_server.connections.viewing import list_connections as listed_connections

LIST_HEADINGS = ("CONNECTION", "USED BY", "SETTINGS", "SECRETS", "LAST TEST")
SHOW_HEADINGS = ("SETTING", "VALUE", "SOURCE", "VERSION")
NO_TEST_YET = "no test yet"
NO_SOURCE = "none"  # the source of a value neither the code nor an operator gives
TEST_FAILED_EXIT = 1

type Ask = Callable[[str], str]


@dataclass(frozen=True)
class Change:
    """A change asked for: the connection, the setting's or secret's name, the reason and the version read, if given."""

    connection: str
    name: str
    reason: str | None
    version: int | None = None

    def target(self) -> Target:
        """What the service changes."""
        return Target(self.connection, self.name, self.version)


@contextmanager
def _refusals() -> Generator[None]:
    """Turn the connections service's refusals into problems."""
    try:
        yield
    except ConnectionRefusedError as refused:
        raise ProblemError(problems.connection_refused(str(refused))) from None


def _at(moment: datetime) -> str:
    """A time as the commands print it: in UTC, to the minute."""
    return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def _last_test(test: LastTest | None) -> str:
    """A connection's last test: "no test yet", "ok <time>" or "failed <time>: <reason>"."""
    if test is None:
        return NO_TEST_YET
    if test.is_ok:
        return f"ok {_at(test.tested_at)}"
    return f"failed {_at(test.tested_at)}: {test.reason}"


def _print_lines(lines: Sequence[CheckLine], out: TextIO) -> None:
    """Prints a self-check's lines on `out`: each side's, stream's and operation's indented, then each warning."""
    for line in lines:
        print(line_text(line) if line.part == "warning" else f"  {line_text(line)}", file=out)


def _counted(done: int, total: int) -> str:
    """How many of a connection's values are set: "1 of 2 set"."""
    return f"{done} of {total} set"


def show_list(settings: DatabaseSettings, out: TextIO) -> None:
    """Print on `out` every connection: what uses it, how many settings and secrets are set, its last test."""
    rows = [
        (
            shown.name,
            shown.used_by,
            _counted(*shown.settings_count),
            _counted(*shown.secrets_count),
            _last_test(shown.last_test),
        )
        for shown in listed_connections(open_store(settings), cli_caller())
    ]
    print_table([LIST_HEADINGS, *rows], out)


def _title(shown: ShownConnection) -> str:
    """The connection and what uses it: "erp-prices, used by shop-flows.prices"."""
    if not shown.users:
        return f"{shown.name}, {shown.used_by}"
    return f"{shown.name}, used by {shown.used_by}"


def _changed(by: str | None, at: datetime | None) -> str:
    """An operator's change as a source: "operator: <who>, <time>"; "none" when there was none."""
    if by is None or at is None:
        return NO_SOURCE
    return f"operator: {by}, {_at(at)}"


def _setting_row(setting: ShownSetting) -> tuple[str, str, str, str]:
    """A setting's row: its name, its value in force or "not set", where it comes from, its version."""
    if setting.source is Source.OPERATOR:
        source = _changed(setting.changed_by, setting.changed_at)
    else:
        source = str(setting.source) if setting.source in (Source.CODE, Source.READ_SIDE) else NO_SOURCE
    return (setting.setting, setting.value or "not set", source, str(setting.version))


def _secret_row(secret: ShownSecret) -> tuple[str, str, str, str]:
    """A secret's row: its name, "Set" or "Not set" (never its value), who set it and when, its version.

    The write side's client secret taken from the read side's reads "Set (the read side's)", and
    one the read side's can't stand for "Not set (the read side's is for other addresses)" (issue 218).
    """
    if secret.from_read_side:
        value = "Set (the read side's)"
    elif secret.read_side_elsewhere:
        value = "Not set (the read side's is for other addresses)"
    else:
        value = "Set" if secret.is_set else "Not set"
    return (secret.secret, value, _changed(secret.changed_by, secret.changed_at), str(secret.version))


def show(settings: DatabaseSettings, name: str, out: TextIO) -> None:
    """Print on `out` the connection `name`, its last test, each side's sign-in, and each value with its source and version."""
    with _refusals():
        shown = show_connection(open_store(settings), cli_caller(), name)
    print(_title(shown), file=out)
    print(f"last test: {_last_test(shown.last_test)}", file=out)
    _print_lines(() if shown.last_test is None else shown.last_test.lines, out)
    for sign_in in shown.sign_ins:
        print(f"Sign-in ({sign_in.side} side): {sign_in_words(sign_in, _at)}", file=out)
    for side in shown.sides:
        print(f"Sign-in ({side.side} side): {side_words(side, _at)}", file=out)
    rows = [*map(_setting_row, shown.settings), *map(_secret_row, shown.secrets)]
    print_table([SHOW_HEADINGS, *rows], out)


def set_value(settings: DatabaseSettings, change: Change, value: str, allow_http: bool, out: TextIO) -> None:
    """Set the operator's value of a connection's setting, and say on `out` what it set and its version now.

    `allow_http` (FCON_SIGN_IN_ALLOW_HTTP) lets a side whose operator chooses its sign-in take a plain http address.
    """
    store = open_store(settings)
    with _refusals():
        changed = set_setting(store, cli_caller(change.reason), change.target(), value, allow_http=allow_http)
    print(f"set the {change.name} of {change.connection} to {value}, now at version {changed.version}.", file=out)


def clear(settings: DatabaseSettings, change: Change, allow_http: bool, out: TextIO) -> None:
    """Clear the operator's value of a connection's setting, so the code's is in force; say so on `out`."""
    store = open_store(settings)
    with _refusals():
        changed = clear_setting(store, cli_caller(change.reason), change.target(), allow_http=allow_http)
    print(f"cleared the {change.name} of {change.connection}, now at version {changed.version}.", file=out)


def read_secret(stdin: TextIO, secret: str, ask: Ask = getpass.getpass) -> str:
    """The secret's value: asked for through `ask`, without echo, on a terminal; else the first line of `stdin`.

    Raises ProblemError when no value is given.
    """
    value = ask(f"Value of {secret}: ") if stdin.isatty() else stdin.readline().rstrip("\r\n")
    if not value:
        raise ProblemError(problems.no_secret_value())
    return value


def set_secret_value(
    settings: DatabaseSettings, change: Change, key: EncryptionKey | None, stdin: TextIO, out: TextIO
) -> None:
    """Set or replace a connection's secret, read from `stdin` (`read_secret`), sealed under `key`; never print it."""
    store = open_store(settings)
    value = read_secret(stdin, change.name)
    with _refusals():
        set_secret(store, cli_caller(change.reason), change.target(), value, key=key)
    print(f"set the secret {change.name} of {change.connection}.", file=out)


def clear_secret_value(settings: DatabaseSettings, change: Change, out: TextIO) -> None:
    """Clear the write side's own client secret, so it takes the read side's again; say so on `out`."""
    store = open_store(settings)
    with _refusals():
        clear_secret(store, cli_caller(change.reason), change.target())
    print(f"cleared the secret {change.name} of {change.connection}.", file=out)


def test(  # noqa: PLR0913  # the database's settings, the connection, the folder, the key, the development setting, out
    settings: DatabaseSettings, name: str, folder: Path, key: EncryptionKey | None, allow_http: bool, out: TextIO
) -> int:
    """Test the connection `name` with the package's code in `folder`, say on `out` how it went; give the exit code.

    `allow_http` (FCON_SIGN_IN_ALLOW_HTTP) lets a side that signs in with OAuth2 sign in at a plain
    http token address. 0 when it worked, `TEST_FAILED_EXIT` when it failed. Raises ProblemError
    when the code is not the recorded version, or no connector of the package that uses the
    connection has a test.
    """
    store = open_store(settings)
    caller = cli_caller()
    code = checked_code(store, caller.context, folder)
    with _refusals():
        ending = run_connection_test(store, caller, name, code, key, allow_http=allow_http)
    print(f"ok: {name}" if ending.outcome == "ok" else f"failed: {name}: {ending.reason}", file=out)
    _print_lines(ending.lines, out)
    return 0 if ending.outcome == "ok" else TEST_FAILED_EXIT
