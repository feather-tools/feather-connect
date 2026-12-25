"""The shared token service: one access token per side of a connection, for every worker (oauth2-tokens design decisions 4 and 5).

Before a task of a side that signs in with OAuth2 starts its host, the worker asks
`get_side_token` for the side's token. It reads the side's sign-in settings and secrets in one
statement, with the pinned definition's defaults (C1; `sign_in_values`), and fails, recorded on
the side's row before any call, a side whose secrets are not all set, whose token address isn't
https (unless the development setting) or one of whose secrets was not saved under its addresses
(`sign_in_edits` keeps them with each). It makes the side's row once (`ON CONFLICT DO NOTHING`),
uses a token with more than 5 minutes left, and fails at once while a refusal or a pause is in
force. Otherwise one worker claims the right to call, in one `UPDATE` on the database's clock
(a free or expired lease, the next call's time passed, fewer than 5 calls in 10 minutes, each
call reserved before it is made, still no good token), signs in with the refresh token the row
holds then, calls the token address outside any transaction
(`oauth2.get_token`) and writes what came back fenced by its lease and the side's generation
(A3, B5, C2). The others use a token still good, or look again for up to 3 seconds, then put the
task off (`WaitForSignIn`), spending no try (C6). A token the system turned down in a task is
marked stale, or the side paused after a second rejection (`turned_down`, decision 8).

Tokens are sealed at the places `<side>.#access` and `<side>.#refresh` (A10); a new refresh token
is kept with its keyed hash (C3) and the grant it was given under, and dropped once the side's
package version signs in by the refresh-token grant and it was given under another, the hash then
the operator's refresh token's again (A4). A new token, a failure and a pause are audited with every secret
masked; a claim, a busy answer, a token marked stale and the calls' times are the service's own
moves, unaudited (ADR 0030). One line per token call on `fcon.connections`, never a token, a
secret or the system's words.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal, cast
from uuid import UUID

from fcon_sdk.boundary.web import origin_of
from fcon_server.connections import oauth2
from fcon_server.connections.oauth2 import Failure, Issued, Passing, Refused, SignInValues
from fcon_server.connections.sealing import CannotOpenError, EncryptionKey, Place
from fcon_server.connections.sign_in_values import (
    NotReady,
    SideSignIn,
    SideValues,
    failed_message,
    read_side_values,
    ready,
)
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CONNECTION_TOKEN
from fcon_server.store.transaction import Store, Transaction

log = logging.getLogger("fcon.connections")

GOOD_FOR = timedelta(minutes=5)  # a token is used while it has more than this left (point 3)
LEASE = timedelta(seconds=30)  # the right to call, longer than the body's deadline (A3; `oauth2.DEADLINE_S`)
REFUSED_FOR = timedelta(minutes=5)  # the token address is called again no sooner after a refusal (point 5)
CALLS_KEPT = 5  # calls a side may make in `CALLS_WINDOW` (B7), the times of the last kept on its row
CALLS_WINDOW = timedelta(minutes=10)
LONGEST_BACKOFF_S = 300  # a busy answer's wait doubles from 1 s up to this (B7)
POLL_FOR_S = 3.0  # how long a worker that did not claim looks again for a token (point 3)
POLL_EVERY_S = 0.25
SHORTEST_WAIT = timedelta(seconds=5)  # a task put off for a sign-in waits at least this (decision 5, step 7)
REFRESH_HASH = b"fcon refresh token hash"  # the purpose the refresh token's hash key is derived for (C3)
PAUSED = "the system refused the sign-in: check the connection's client details"  # point 4's words

# A new refresh token the system gave, its hash and the grant it was given under, dropped; the hash
# is of the refresh token in force, so an edit that drops the operator's uses it too.
NO_NEW_REFRESH: dict[str, object] = {
    "refresh_sealed": None,
    "refresh_key_id": None,
    "refresh_hash": None,
    "refresh_hash_key_id": None,
    "refresh_grant": None,
}


def access_place(tenant_id: str, connection: str, side: str) -> Place:
    """Where a side's access token is sealed (A10)."""
    return Place(tenant_id, connection, f"{side}.#access")


def refresh_place(tenant_id: str, connection: str, side: str) -> Place:
    """Where the refresh token the system gave a side is sealed (A10)."""
    return Place(tenant_id, connection, f"{side}.#refresh")


@dataclass(frozen=True)
class SignInKit:
    """What the service signs in with: the worker's key, the development setting, and how long a worker looks again.

    `allow_http` is FCON_SIGN_IN_ALLOW_HTTP; `sleep` waits between looks (a test's own, to act meanwhile).
    """

    key: EncryptionKey | None = field(repr=False)
    allow_http: bool = False
    poll_for_s: float = POLL_FOR_S
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class Token:
    """The side's access token, to hand its task's host: its id, its value, the scheme it is sent after, the base origin."""

    token_id: UUID
    access_token: str = field(repr=False)
    scheme: str
    origin: str


@dataclass(frozen=True)
class SignInFailed:
    """The side's sign-in failed: its task fails at once, lasting, saying `message`."""

    message: str


@dataclass(frozen=True)
class WaitForSignIn:
    """No token can be had now: the task is put off by `wait`, spending no try (C6)."""

    wait: timedelta


type Outcome = Token | SignInFailed | WaitForSignIn


@dataclass(frozen=True)
class HandedToken:
    """The token a task's host was handed: the side's connection and side, and the token's id, to mark it stale by."""

    connection: str
    side: str
    token_id: UUID


type Rejection = Literal["rerun", "paused"]


# -- the side's row ------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Row:
    """The side's token row as the service reads it, and the database's time it was read at."""

    id: UUID
    generation: int
    fingerprint: str | None
    token_id: UUID | None
    access_sealed: bytes | None
    access_key_id: str | None
    expires_at: datetime | None
    stale_token_id: UUID | None
    refresh_hash: str | None
    refresh_grant: str | None
    lease_id: UUID | None
    next_attempt_at: datetime | None
    backoff_s: int | None
    recent_calls: list[datetime]
    failed_at: datetime | None
    failure: str | None
    paused_until: datetime | None
    row_version: int
    now: datetime


_ROW = """
    SELECT id, generation, fingerprint, token_id, access_sealed, access_key_id, expires_at, stale_token_id,
        refresh_hash, refresh_grant, lease_id, next_attempt_at, backoff_s, recent_calls, failed_at, failure,
        paused_until, row_version, statement_timestamp() AS now
    FROM fcon.connection_token
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND side = %(side)s
"""
_ROW_HELD = _ROW + " FOR UPDATE"

# The claim (decision 5, step 5): one statement on the database's clock, which reserves the call's
# place among the side's last calls before it is made (C6), and claims only a side holding no good
# token: none, stale, one the worker could not open, 5 minutes or less left, or got with other
# values; another worker may have renewed it since it was read. It gives back the refresh token
# the side holds then, the one to sign in with. An engine move: no audit record.
_CLAIM = """
    UPDATE fcon.connection_token
    SET lease_id = %(lease_id)s, lease_until = statement_timestamp() + %(lease)s::interval,
        recent_calls = ARRAY(
            SELECT called FROM (
                SELECT called FROM unnest(recent_calls || statement_timestamp()) AS called
                ORDER BY called DESC LIMIT %(kept)s
            ) AS last ORDER BY called
        ),
        updated_at = %(stamped_at)s, updated_by = %(stamped_by)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND generation = %(generation)s
        AND (lease_until IS NULL OR lease_until <= statement_timestamp())
        AND (next_attempt_at IS NULL OR next_attempt_at <= statement_timestamp())
        AND (paused_until IS NULL OR paused_until <= statement_timestamp())
        AND (SELECT count(*) FROM unnest(recent_calls) AS called
            WHERE called > statement_timestamp() - %(window)s::interval) < %(kept)s
        AND (token_id IS NULL OR token_id = stale_token_id OR token_id = %(unopened_token_id)s
            OR expires_at <= statement_timestamp() + %(good_for)s::interval
            OR fingerprint IS DISTINCT FROM %(fingerprint)s)
    RETURNING id, refresh_sealed, refresh_key_id, refresh_hash
"""

# A busy answer, fenced by the lease and the generation: the next call's time and back-off; unaudited.
_PASSING = """
    UPDATE fcon.connection_token
    SET lease_id = NULL, lease_until = NULL, next_attempt_at = statement_timestamp() + %(wait)s::interval,
        backoff_s = %(backoff_s)s,
        updated_at = %(stamped_at)s, updated_by = %(stamped_by)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND lease_id = %(lease_id)s AND generation = %(generation)s
"""


@dataclass(frozen=True)
class _Claimed:
    """A claimed row's id and the refresh token it holds then, sealed and as its keyed hash, as the claim gives them back."""

    id: UUID
    refresh_sealed: bytes | None
    refresh_key_id: str | None
    refresh_hash: str | None


def _read(tx: Transaction, side: SideSignIn, *, held: bool = False) -> _Row:
    """The side's row, which exists once `_ensure_row` ran; `held` locks it till the transaction ends."""
    found = tx.fetch_one(_Row, _ROW_HELD if held else _ROW, {"connection": side.connection, "side": side.side})
    assert found is not None  # noqa: S101 - made before it is read, and never removed
    return found


def _ensure_row(tx: Transaction, side: SideSignIn) -> _Row:
    """The side's row, made once for every worker (`ON CONFLICT DO NOTHING`, A9)."""
    tx.insert_if_absent(CONNECTION_TOKEN, {"connection": side.connection, "side": side.side})
    return _read(tx, side)


def _is_given_under_another_grant(refresh_grant: str | None, side: SideSignIn) -> bool:
    """Whether a new refresh token given under `refresh_grant` is not to be signed in with by the side's grant now (A4).

    Only the refresh-token grant signs in with one, so a version signing in by client
    credentials keeps the token another version is given.
    """
    declared = side.declaration.grant
    return declared == "refresh_token" and refresh_grant is not None and refresh_grant != declared


@dataclass(frozen=True)
class RefreshHolder:
    """The side that holds a refresh token."""

    connection: str
    side: str


_HOLDER = """
    SELECT connection, side FROM fcon.connection_token
    WHERE tenant_id = %(tenant_id)s AND refresh_hash = %(hash)s AND id <> %(id)s
"""


def refresh_holder(tx: Transaction, refresh_hash: str, row_id: UUID) -> RefreshHolder | None:
    """The side other than row `row_id` that holds the refresh token whose keyed hash is `refresh_hash`; None when none does."""
    return tx.fetch_one(RefreshHolder, _HOLDER, {"hash": refresh_hash, "id": row_id})


def _drop_other_grants(tx: Transaction, side: SideSignIn, values: SideValues, key: EncryptionKey | None) -> None:
    """Drops, audited, a new refresh token given under another grant, so the operator's is signed in with again (A4).

    Decided again on the row locked: another worker may have dropped it, or kept a new one, since
    it was read. The hash goes back to the operator's refresh token's, so no other side may hold
    it (C3), unless one took it meanwhile; then none is kept.
    """
    held = _read(tx, side, held=True)
    if not _is_given_under_another_grant(held.refresh_grant, side):
        return
    pasted = values.parts.get("refresh_token")
    restored: dict[str, object] = {}
    if pasted is not None and key is not None:
        hashed = key.keyed_hash(pasted, REFRESH_HASH)
        if refresh_holder(tx, hashed, held.id) is None:
            restored = {"refresh_hash": hashed, "refresh_hash_key_id": key.key_id}
    tx.update(CONNECTION_TOKEN, {"id": held.id}, {**NO_NEW_REFRESH, **restored}, held.row_version)


def _row_and_values(
    tx: Transaction, context: Context, side: SideSignIn, key: EncryptionKey | None
) -> tuple[_Row, SideValues]:
    """The side's row, then its sign-in values, a new refresh token given under another grant dropped after.

    The row first: an edit committed between the two reads then moves the generation read past,
    so the claim fails rather than sign in with the values before the edit.
    """
    row = _ensure_row(tx, side)
    values = read_side_values(tx, context, side, key)
    if _is_given_under_another_grant(row.refresh_grant, side):
        _drop_other_grants(tx, side, values, key)
    return row, values


def _good(row: _Row, values: SideValues, left: timedelta) -> bool:
    """Whether the row's token may be handed: not stale, got with the side's values, with more than `left` to go."""
    return (
        row.token_id is not None
        and row.token_id != row.stale_token_id
        and row.fingerprint == values.fingerprint
        and row.expires_at is not None
        and row.expires_at - row.now > left
    )


def _token(context: Context, asked: tuple[SideSignIn, SideValues], row: _Row, key: EncryptionKey) -> Token | None:
    """The row's access token opened, sent after the side's scheme to its base origin; None when it does not open."""
    side, values = asked
    place = access_place(context.tenant_id, side.connection, side.side)
    try:  # a row with a token id holds its sealed token and key id (the table's check)
        opened = key.open(bytes(cast(bytes, row.access_sealed)), cast(str, row.access_key_id), place)
    except CannotOpenError:  # sealed under a key no longer given: a new one is got
        return None
    return Token(
        cast(UUID, row.token_id), opened, side.declaration.auth_scheme, origin_of(values.parts["base_url"] or "")
    )


def _in_force(row: _Row) -> SignInFailed | None:
    """The failure the side is held to now: a pause after a second rejection, or a refusal within its 5 minutes.

    A refusal whose 5 minutes have passed is not in force, though a busy answer since moved the
    next call's time on: the task then waits for that call (Codex review).
    """
    if row.paused_until is not None and row.paused_until > row.now:
        return SignInFailed(PAUSED)
    in_its_time = row.failed_at is not None and row.failed_at + REFUSED_FOR > row.now
    if row.failure is not None and in_its_time and row.next_attempt_at is not None and row.next_attempt_at > row.now:
        return SignInFailed(failed_message(cast(Failure, row.failure)))
    return None


def _wait(row: _Row) -> timedelta:
    """How long a task waits for the side's next call: till its next call's time, or the oldest call is 10 minutes old."""
    waits = [SHORTEST_WAIT]
    if row.next_attempt_at is not None:
        waits.append(row.next_attempt_at - row.now)
    recent = sorted(called for called in row.recent_calls if called > row.now - CALLS_WINDOW)
    if len(recent) >= CALLS_KEPT:
        waits.append(recent[-CALLS_KEPT] + CALLS_WINDOW - row.now)
    return max(waits)


# -- getting a token -----------------------------------------------------------------------------


@dataclass(frozen=True)
class _Asking:
    """A side whose worker claimed the right to call: the side and its values, its row as read, the claim, the lease it holds."""

    side: SideSignIn
    values: SideValues
    row: _Row
    claimed: _Claimed
    lease_id: UUID


def get_side_token(store: Store, context: Context, side: SideSignIn, kit: SignInKit) -> Outcome:
    """The side's access token for a task, in the context's tenant; or why the task fails, or how long it waits.

    Writes the side's row: made once, a failure found before any call recorded, a claim, and what
    the token address gave. Calls the token address at most once, outside any transaction.
    """
    with store.transaction(context) as tx:
        row, values = _row_and_values(tx, context, side, kit.key)
    signing_in = ready(values, side.declaration, allow_http=kit.allow_http)
    if isinstance(signing_in, NotReady):
        _record_not_ready(store, context, side, signing_in)
        return SignInFailed(signing_in.message)
    key = kit.key
    assert key is not None  # noqa: S101 - the side's secrets opened, so the worker has its key
    unopened = None
    if _good(row, values, GOOD_FOR):
        if (token := _token(context, (side, values), row, key)) is not None:
            return token
        unopened = row.token_id  # sealed under a key no longer given: a new one is got
    if (failed := _in_force(row)) is not None:
        return failed
    lease_id = new_id()
    with store.transaction(context) as tx:
        params = {"lease_id": lease_id, "lease": LEASE, "kept": CALLS_KEPT, "window": CALLS_WINDOW}
        fresh = {"unopened_token_id": unopened, "good_for": GOOD_FOR, "fingerprint": values.fingerprint}
        claimed = tx.fetch_one(
            _Claimed, _CLAIM, {"id": row.id, "generation": row.generation, **params, **fresh, **tx.stamp()}
        )
    if claimed is None:
        return _waited(store, context, (side, values), (key, kit.sleep), kit.poll_for_s)
    return _asked(store, context, _Asking(side, values, row, claimed, lease_id), signing_in, (key, kit.allow_http))


def _record_not_ready(store: Store, context: Context, side: SideSignIn, not_ready: NotReady) -> None:
    """Records on the side's row a failure found before any call, audited; one already recorded is left as it is."""
    with store.transaction(context) as tx:
        row = _read(tx, side, held=True)
        if row.failure != not_ready.code:
            tx.update(
                CONNECTION_TOKEN, {"id": row.id}, {"failed_at": row.now, "failure": not_ready.code}, row.row_version
            )


def _waited(
    store: Store,
    context: Context,
    asked: tuple[SideSignIn, SideValues],
    opening: tuple[EncryptionKey, Callable[[float], None]],
    poll_for_s: float,
) -> Outcome:
    """A token still good, the failure in force, or, after looking again for `poll_for_s` seconds, how long to wait.

    `opening` is the key that opens the token, and how to wait between looks.
    """
    key, sleep = opening
    deadline = time.monotonic() + poll_for_s
    while True:
        with store.transaction(context) as tx:
            row = _read(tx, asked[0])
        if _good(row, asked[1], timedelta(0)) and (token := _token(context, asked, row, key)) is not None:
            return token
        if (failed := _in_force(row)) is not None:
            return failed
        if time.monotonic() >= deadline:
            return WaitForSignIn(_wait(row))
        sleep(POLL_EVERY_S)


def _refresh_token(context: Context, asking: _Asking, pasted: str | None, key: EncryptionKey) -> str | None:
    """The refresh token to sign in with: the one the system last gave, on the row when claimed (A4), else the operator's."""
    claimed = asking.claimed
    if claimed.refresh_sealed is None or claimed.refresh_key_id is None:
        return pasted
    place = refresh_place(context.tenant_id, asking.side.connection, asking.side.side)
    try:
        return key.open(bytes(claimed.refresh_sealed), claimed.refresh_key_id, place)
    except CannotOpenError:  # sealed under a key no longer given: the operator's is the starting point again
        return pasted


def _asked(
    store: Store, context: Context, asking: _Asking, signing_in: SignInValues, calling: tuple[EncryptionKey, bool]
) -> Outcome:
    """Calls the token address, outside any transaction, and writes what came back fenced by the lease and generation.

    `calling` is the worker's key and the development setting. A token written is handed; a
    refusal written fails the task; a busy answer, or a result an edit or another worker
    superseded, leaves the task a token still good or a wait.
    """
    key, allow_http = calling
    refresh = _refresh_token(context, asking, signing_in.refresh_token, key)
    answer = oauth2.get_token(
        asking.side.declaration, replace(signing_in, refresh_token=refresh), allow_http=allow_http
    )
    _log_call(context, asking.side, answer)
    if isinstance(answer, Passing):
        _write_passing(store, context, asking, answer)
    elif (token_id := _write_answer(store, context, asking, answer, key)) is not None:
        if isinstance(answer, Refused):
            return SignInFailed(failed_message(answer.code))
        origin = origin_of(asking.values.parts["base_url"] or "")
        return Token(token_id, answer.access_token, asking.side.declaration.auth_scheme, origin)
    return _waited(store, context, (asking.side, asking.values), (key, time.sleep), 0.0)


def _log_call(context: Context, side: SideSignIn, answer: Issued | Refused | Passing) -> None:
    """One line per token call: the tenant, connection, side and how it ended, a refusal's code; never a token or a secret."""
    if isinstance(answer, Refused):
        ended = f"refused ({answer.code})"
    else:
        ended = "issued" if isinstance(answer, Issued) else "passing"
    log.info("tenant %s: connection %s, %s side: token call %s", context.tenant_id, side.connection, side.side, ended)


def _write_passing(store: Store, context: Context, asking: _Asking, answer: Passing) -> None:
    """Writes a busy answer, fenced: no call before the wait it asked for, or the back-off's (1, 2, 4 … 300 s, B7)."""
    backoff_s = asking.row.backoff_s or 1
    wait_s = backoff_s if answer.retry_after_s is None else answer.retry_after_s
    with store.transaction(context) as tx:
        tx.execute(
            _PASSING,
            {
                "id": asking.row.id,
                "lease_id": asking.lease_id,
                "generation": asking.row.generation,
                "wait": timedelta(seconds=wait_s),
                "backoff_s": min(backoff_s * 2, LONGEST_BACKOFF_S),
                **tx.stamp(),
            },
        )


def _rotated(context: Context, side: SideSignIn, refresh_token: str | None, key: EncryptionKey) -> dict[str, object]:
    """A new refresh token's columns: sealed at the side's `#refresh` place, with its keyed hash (C3) and its grant.

    None when none came.
    """
    if refresh_token is None:
        return {}
    place = refresh_place(context.tenant_id, side.connection, side.side)
    return {
        "refresh_sealed": key.seal(refresh_token, place),
        "refresh_key_id": key.key_id,
        "refresh_hash": key.keyed_hash(refresh_token, REFRESH_HASH),
        "refresh_hash_key_id": key.key_id,
        "refresh_grant": side.declaration.grant,
    }


def _still_holds(context: Context, asking: _Asking, row: _Row, key: EncryptionKey) -> bool:
    """Whether the side's row still holds the refresh token it had at the claim, by its hash.

    The hash may have moved to the current key since (`fcon_server.resealing`), the token the same.
    """
    if row.refresh_hash == asking.claimed.refresh_hash:
        return True
    used = _refresh_token(context, asking, asking.values.parts.get("refresh_token"), key)
    return used is not None and row.refresh_hash == key.keyed_hash(used, REFRESH_HASH)


def _write_answer(
    store: Store, context: Context, asking: _Asking, answer: Issued | Refused, key: EncryptionKey
) -> UUID | None:
    """Writes a token or a refusal, audited, if the lease and generation still hold; gives the id written under.

    A result superseded by an edit is dropped. One whose lease another worker took is dropped too,
    but a new refresh token that came with it is still kept while the generation holds (A4, C2) and
    the side still holds the refresh token it had at the claim: a call that outlasted its lease
    never overwrites the one a later call kept.
    """
    side = asking.side
    rotated = _rotated(context, side, answer.refresh_token, key)
    with store.transaction(context) as tx:
        row = _read(tx, side, held=True)
        if row.generation != asking.row.generation:
            return None
        if row.lease_id != asking.lease_id:
            if rotated and _still_holds(context, asking, row, key):
                tx.update(CONNECTION_TOKEN, {"id": row.id}, rotated, row.row_version)
            return None
        token_id = new_id()
        changes: dict[str, object] = {"lease_id": None, "lease_until": None, **rotated}
        if isinstance(answer, Issued):
            place = access_place(context.tenant_id, side.connection, side.side)
            changes |= {
                "token_id": token_id,
                "access_sealed": key.seal(answer.access_token, place),
                "access_key_id": key.key_id,
                "expires_at": row.now + timedelta(seconds=answer.expires_in),
                "fingerprint": asking.values.fingerprint,
                "failed_at": None,
                "failure": None,
                "next_attempt_at": None,
                "backoff_s": None,
            }
        else:
            changes |= {"failed_at": row.now, "failure": answer.code, "next_attempt_at": row.now + REFUSED_FOR}
        tx.update(CONNECTION_TOKEN, {"id": row.id}, changes, row.row_version)
    return token_id


# -- a token turned down in a task (design decision 8) --------------------------------------------

# Marks the token stale only while it is still the side's (C2): a token another worker has
# replaced meanwhile is left alone, so a burst of rejections starts one refresh. Neither the
# generation nor the lease moves, so a refresh under way still writes its result. A service's own
# move: no audit record (ADR 0030).
_MARK_STALE = """
    UPDATE fcon.connection_token
    SET stale_token_id = token_id,
        updated_at = %(stamped_at)s, updated_by = %(stamped_by)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND side = %(side)s AND token_id = %(token_id)s
"""


def turned_down(tx: Transaction, handed: HandedToken, *, rerun_used: bool) -> Rejection:
    """What follows the system turning down the token a task was handed: the task run again, or the side paused.

    In the caller's transaction, which ends the task. The token is marked stale, and the task
    runs again at once (B6), unless its rerun is used and the token was still the side's and not
    yet known as turned down: a token got anew turned down too. Then the side is paused for
    `REFUSED_FOR`, tied to that token (A6, C4), audited, and the task fails.
    """
    params = {"connection": handed.connection, "side": handed.side}
    row = tx.fetch_one(_Row, _ROW_HELD, params)
    is_new = row is not None and row.token_id == handed.token_id and row.stale_token_id != handed.token_id
    if row is None or not (rerun_used and is_new):
        tx.execute(_MARK_STALE, {**params, "token_id": handed.token_id, **tx.stamp()})
        return "rerun"
    until = row.now + REFUSED_FOR
    paused = {
        "stale_token_id": handed.token_id,
        "paused_until": until,
        "paused_token_id": handed.token_id,
        "next_attempt_at": until,
        "failed_at": row.now,
        "failure": "rejected",
    }
    tx.update(CONNECTION_TOKEN, {"id": row.id}, paused, row.row_version)
    return "paused"
