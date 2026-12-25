"""The `fcon secrets reseal` command: every stored secret sealed again under the current key (reseal-secrets, R10.14).

An administrator runs it on the server's machine after changing FCON_ENCRYPTION_KEY, with the old
key as FCON_ENCRYPTION_KEY_PREVIOUS and the server's own settings, as `system:fcon-secrets` through
`fcon_server.resealing`, which audits the run. It prints how many secrets it sealed again, each one
no key opens with what to do, and whether the previous key can be removed; never a secret or a key.
It ends with 0 when nothing is left to do, else 1. Stopped half way, it is run again.
"""

import argparse
import os
from pathlib import Path
from typing import Any, TextIO

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.services import cli_caller, open_store
from fcon_cli.settings import DatabaseSettings, load_database_settings, load_encryption_key
from fcon_server.connections.refusals import NoEncryptionKeyError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.resealing import NotOpened, Resealed, reseal
from fcon_server.store.errors import StoreError
from fcon_server.users.tenant import request_tenant

ACTOR = "system:fcon-secrets"
NOT_FINISHED_EXIT = 1  # the previous key is still needed, or a secret needs a person


def add_parsers(commands: Any) -> None:
    """Adds `fcon secrets reseal` to the command line's subcommands."""
    secrets = commands.add_parser("secrets", help="change the key stored secrets are encrypted with (an administrator)")
    secrets_commands = secrets.add_subparsers(dest="secrets_command", required=True, metavar="command")
    again = secrets_commands.add_parser(
        "reseal",
        help="encrypt every stored secret again under FCON_ENCRYPTION_KEY, "
        "so FCON_ENCRYPTION_KEY_PREVIOUS can be removed",
    )
    again.add_argument("--reason", help="why, and who asked, for the audit log")


def _secrets(count: int) -> str:
    """A number of secrets: "1 secret", "2 secrets"."""
    return "1 secret" if count == 1 else f"{count} secrets"


def _not_opened(value: NotOpened) -> str:
    """One line for a value neither key opens: what it is, its tenant when not this one, why, and what to do."""
    tenant = "" if value.tenant_id == request_tenant() else f" (tenant {value.tenant_id})"
    return f"not sealed again: {value.what}{tenant} {value.why}; {value.fix}."


def _verdict(left: int) -> str:
    """Whether the previous key can be removed: not while a process still seals under another key."""
    if left == 0:
        return "Nothing needs the previous key any more: FCON_ENCRYPTION_KEY_PREVIOUS can be removed."
    return (
        f"Keep FCON_ENCRYPTION_KEY_PREVIOUS: {_secrets(left)} came under another key meanwhile, so a server or worker "
        "still runs with it. Restart each with the new FCON_ENCRYPTION_KEY, then run fcon secrets reseal again."
    )


def _print(done: Resealed, out: TextIO) -> None:
    """Prints on `out` how the run ended."""
    if done.count == 0:
        print("no secret was left to seal again.", file=out)
    else:
        print(f"sealed {_secrets(done.count)} again under FCON_ENCRYPTION_KEY.", file=out)
    for value in done.not_opened:
        print(_not_opened(value), file=out)
    print(_verdict(done.left), file=out)


def reseal_all(settings: DatabaseSettings, key: EncryptionKey | None, reason: str | None, out: TextIO) -> int:
    """Seals every secret again under `key` and says on `out` how it ended; gives the exit code.

    Raises ProblemError without a key, and when Ctrl+C or the database stops the run part of the way.
    """
    store = open_store(settings)
    try:
        done = reseal(store, cli_caller(reason, ACTOR), key)
    except NoEncryptionKeyError as err:
        raise ProblemError(problems.connection_refused(str(err))) from None
    except KeyboardInterrupt, StoreError:  # Ctrl+C, or the database away or a row locked too long
        raise ProblemError(problems.resealing_stopped()) from None
    _print(done, out)
    needs_a_person = any(value.needs_a_person for value in done.not_opened)
    return NOT_FINISHED_EXIT if done.left or needs_a_person else 0


def run_command(args: argparse.Namespace, out: TextIO) -> int:
    """Runs the `fcon secrets` command in `args` with the database and the keys the settings give; gives the exit code."""
    settings = load_database_settings(os.environ, Path.cwd())
    return reseal_all(settings, load_encryption_key(os.environ, Path.cwd()), args.reason, out)
