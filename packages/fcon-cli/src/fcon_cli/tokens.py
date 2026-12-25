"""The `fcon tokens` commands: `add`, `list` and `revoke` (server-commands, design decision 1; ADR 0032).

An administrator runs them on the server's machine, like `fcon users`: on the database the
settings name, as `system:fcon-tokens` in the request's tenant. `add` makes a token for one active
user and prints it once; with `--publish`, a token that may only publish package versions
(package-registry, design decision 7). `list` shows each token's user and scope, never a token.
Every refusal is a problem through the error helper.
"""

from datetime import UTC, datetime
from typing import TextIO

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.services import cli_caller, open_store
from fcon_cli.settings import DatabaseSettings
from fcon_cli.table import print_table
from fcon_server.users.managing import NoSuchUserError
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tokens import (
    ExpiryOutOfRangeError,
    NewToken,
    NoSuchTokenError,
    PublishingNeedsAnOperatorError,
    TokenNameNotAllowedError,
    TokenNameTakenError,
    UserDisabledError,
    list_tokens,
    make_token,
    revoke_token,
)

ACTOR = "system:fcon-tokens"
HEADINGS = ("NAME", "USER", "ROLE", "PERSONAL DATA", "HOLDS", "SCOPE", "STATE", "LAST USED", "EXPIRES")
TOKEN_ROLES = (Role.VIEWER, Role.OPERATOR, Role.DEVELOPER)  # never the administrator's (design decision 1)


def _caller() -> Caller:
    """The tokens command as the caller: every right, as `system:fcon-tokens`."""
    return cli_caller(actor=ACTOR)


def _when(moment: datetime) -> str:
    """A time in UTC to the minute: "2027-03-05 10:00 UTC"."""
    return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def add(settings: DatabaseSettings, new: NewToken, out: TextIO) -> None:
    """Make the token `new` and print, on `out`, what was made and the token itself, this once.

    Raises ProblemError for a name not allowed or taken, an expiry out of range, a user no one
    has or disabled, or a publishing token below an operator.
    """
    store = open_store(settings)
    try:
        made = make_token(store, _caller(), new)
    except (TokenNameNotAllowedError, ExpiryOutOfRangeError) as err:
        raise ProblemError(problems.token_refused(str(err))) from None
    except TokenNameTakenError as err:
        raise ProblemError(problems.token_name_taken(err.name)) from None
    except NoSuchUserError as err:
        raise ProblemError(problems.no_such_user(err.name)) from None
    except UserDisabledError as err:
        raise ProblemError(problems.token_user_disabled(err.name)) from None
    except PublishingNeedsAnOperatorError as err:
        raise ProblemError(problems.publishing_needs_an_operator(str(err))) from None
    article = "an" if made.role.value[0] in "aeiou" else "a"
    scope = " that may only publish" if new.may_only_publish else ""
    print(f"made the token {made.name}, {article} {made.role}'s{scope}, until {_when(made.expires_at)}.", file=out)
    print(made.token, file=out)
    print("It is shown only this once: keep it in a secret store, or as FCON_ENV_<NAME>_TOKEN.", file=out)


def show_list(settings: DatabaseSettings, out: TextIO) -> None:
    """Print on `out` the tokens as a table of name, user, role, personal data, holds, scope, state, last use and expiry.

    The last use is to the hour. Never a token.
    """
    listed = list_tokens(open_store(settings), _caller())
    if not listed:
        print("no tokens yet.", file=out)
        return
    rows = [
        (
            each.name,
            each.user or "-",
            each.role.value,
            "yes" if each.may_see_personal_data else "no",
            "yes" if each.may_decide_holds else "no",
            "publish only" if each.may_only_publish else "all",
            each.state,
            "never" if each.last_used_at is None else _when(each.last_used_at),
            _when(each.expires_at),
        )
        for each in listed
    ]
    print_table([HEADINGS, *rows], out)


def revoke(settings: DatabaseSettings, name: str, out: TextIO) -> None:
    """Revoke the token `name`, and say on `out` whether that changed anything.

    Raises ProblemError when no token has the name.
    """
    store = open_store(settings)
    try:
        changed = revoke_token(store, _caller(), name)
    except NoSuchTokenError:
        raise ProblemError(problems.no_such_token(name)) from None
    print(
        f"revoked the token {name}: it no longer works." if changed else f"the token {name} is revoked already.",
        file=out,
    )
