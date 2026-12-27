"""Where each side's sign-in stands, for a connection that signs in with OAuth2: its Sign-in line (issue 88, point 5; the UI checklist).

A side's token row (`fcon.connection_token`, the token service's) says it, read on the
database's clock: paused until a time after a second turned-down token, and why; its last
sign-in failed at a time, and why, in the hub's own words (`oauth2.failure_words`, never the
system's text); signed in until its token expires; or not signed in yet (no row, no token, a
token run out or turned down). `sign_in_words` says it as the connection's page and `fcon
connections show` both do, each with its own time format, the write side's followed by "same
client as the read side" when both sides' client ids in force are one (issue 218). Reads only;
never a token or a secret.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast
from uuid import UUID

from fcon_server.connections import oauth2
from fcon_server.connections.oauth2 import Failure
from fcon_server.store.transaction import Transaction

type SignInState = Literal["signed_in", "failed", "paused", "not_yet"]


@dataclass(frozen=True)
class ShownSignIn:
    """A side's sign-in as shown: its state, the time it names (until, failed at), and why, in the hub's words.

    `same_client` says the write side signs in with the read side's client id (issue 218).
    """

    side: str
    state: SignInState
    at: datetime | None = None
    reason: str | None = None
    same_client: bool = False


@dataclass(frozen=True)
class TokenState:
    """A side's token row as its Sign-in line reads it, with the database's time it was read at."""

    side: str
    token_id: UUID | None
    stale_token_id: UUID | None
    expires_at: datetime | None
    failed_at: datetime | None
    failure: str | None
    paused_until: datetime | None
    now: datetime


_ROWS = """
    SELECT side, token_id, stale_token_id, expires_at, failed_at, failure, paused_until, statement_timestamp() AS now
    FROM fcon.connection_token
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s
"""


def shown_sign_in(side: str, row: TokenState | None) -> ShownSignIn:
    """Where the side's sign-in stands by its token row (None when it has none): paused, failed, signed in, or not yet."""
    if row is None:
        return ShownSignIn(side, "not_yet")
    if row.paused_until is not None and row.paused_until > row.now:
        return ShownSignIn(side, "paused", row.paused_until, oauth2.failure_words("rejected"))
    if row.failure is not None and row.failed_at is not None:
        return ShownSignIn(side, "failed", row.failed_at, oauth2.failure_words(cast(Failure, row.failure)))
    good = row.token_id is not None and row.token_id != row.stale_token_id
    if good and row.expires_at is not None and row.expires_at > row.now:
        return ShownSignIn(side, "signed_in", row.expires_at)
    return ShownSignIn(side, "not_yet")


def side_sign_ins(tx: Transaction, connection: str, sides: Iterable[str]) -> tuple[ShownSignIn, ...]:
    """Each of `sides` of the connection, in the transaction's tenant, with where its sign-in stands."""
    rows = {row.side: row for row in tx.fetch_all(TokenState, _ROWS, {"connection": connection})}
    return tuple(shown_sign_in(side, rows.get(side)) for side in sides)


def sign_in_words(shown: ShownSignIn, at: Callable[[datetime], str]) -> str:
    """The side's sign-in in words, its time spelled by `at`: "signed in until <time>", "not signed in yet", ...

    Followed by ", same client as the read side" when the write side signs in with it.
    """
    same = ", same client as the read side" if shown.same_client else ""
    return _state_words(shown, at) + same


def _state_words(shown: ShownSignIn, at: Callable[[datetime], str]) -> str:
    """Where the side's sign-in stands in words, its time spelled by `at`."""
    if shown.at is None:  # not signed in yet: the one state that names no time
        return "not signed in yet"
    when = at(shown.at)
    if shown.state == "signed_in":
        return f"signed in until {when}"
    if shown.state == "failed":
        return f"sign-in failed at {when}: {shown.reason}"
    return f"paused until {when}: {shown.reason}"
