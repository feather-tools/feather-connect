"""Sealing every stored secret again under the current key, so the previous one can be removed (reseal-secrets, R10.14).

`fcon secrets reseal` calls `reseal`. It lists the rows, of every tenant, that hold something under
another key than the current FCON_ENCRYPTION_KEY: connection secrets, OAuth2 tokens with the refresh
token's keyed hash, and package indexes' passwords. It moves each in a short transaction of its own,
under the row's lock, so a value replaced meanwhile is never overwritten by its older one, and a run
that stops half way leaves the rest for the next. Then it lists them again, to say whether the
previous key is still needed.

A moved row keeps its version and who changed it and when, its value being the same, and has no
audit record of its own: the run has one in each tenant, with its counts (ADR 0051). No secret and
no key is logged, audited or returned. A table that gets a sealed column is added here; a test
compares the schema's `*key_id` columns with `KEY_ID_COLUMNS`.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from uuid import UUID

from fcon_server.connections.refusals import NoEncryptionKeyError
from fcon_server.connections.sealing import CannotOpenError, EncryptionKey, Place, SealedUnderAnotherKeyError
from fcon_server.connections.tokens import REFRESH_HASH, access_place, refresh_place
from fcon_server.registry.administration import password_place
from fcon_server.store.errors import AlreadyExistsError
from fcon_server.store.tables import ENCRYPTION_KEY
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

# Every column that names the key a value is sealed or hashed under, by table: what `reseal` covers.
KEY_ID_COLUMNS: Mapping[str, frozenset[str]] = {
    "connection_secret": frozenset({"key_id"}),
    "connection_token": frozenset({"access_key_id", "refresh_key_id", "refresh_hash_key_id"}),
    "package_index": frozenset({"password_key_id"}),
}


@dataclass(frozen=True)
class NotOpened:
    """A sealed value neither key opens: its tenant, what it is, why it does not open and what to do; never the value.

    `needs_a_person` is false for one the product replaces by itself.
    """

    tenant_id: str
    what: str
    why: str
    fix: str
    needs_a_person: bool = True


@dataclass(frozen=True)
class Resealed:
    """How a run ended: the values sealed again, those that do not open, and the rows found under another key after it.

    `left` counts rows a server or worker still running with another key sealed while the run went on.
    """

    count: int
    not_opened: tuple[NotOpened, ...]
    left: int


@dataclass(frozen=True)
class _Found:
    """A row holding something under another key: its tenant, its table (a name of `KEY_ID_COLUMNS`) and its id."""

    tenant_id: str
    kind: str
    id: UUID


@dataclass(frozen=True)
class _Moved:
    """What became of one row: the values sealed again, those that do not open, and whether all of it is under the current key."""

    count: int = 0
    not_opened: tuple[NotOpened, ...] = ()
    is_whole: bool = True


@dataclass(frozen=True)
class _Sealed:
    """A sealed value as its row holds it, with what to say when it does not open."""

    sealed: bytes
    key_id: str
    place: Place
    what: str
    fix: str
    needs_a_person: bool = True


def _open(key: EncryptionKey, held: _Sealed) -> str | NotOpened:
    """The value, opened at its own row's place; or why neither key opens it."""
    try:
        return key.open(bytes(held.sealed), held.key_id, held.place)
    except SealedUnderAnotherKeyError:
        why = "was sealed under a key that is neither the current nor the previous one"
    except CannotOpenError:
        why = "is broken"
    return NotOpened(held.place.tenant_id, held.what, why, held.fix, held.needs_a_person)


# -- a connection's secret -----------------------------------------------------------------------


@dataclass(frozen=True)
class _Secret:
    """A connection's secret as its row holds it."""

    connection: str
    secret: str
    sealed: bytes
    key_id: str


# Locked first, then checked: a value replaced under the current key while the lock was waited for
# is no longer found.
_VALUE = """
    SELECT connection, secret, sealed, key_id FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND key_id <> %(key_id)s FOR UPDATE
"""
_WRITE_VALUE = """
    UPDATE fcon.connection_secret SET sealed = %(sealed)s, key_id = %(key_id)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def _held_secret(tenant_id: str, row: _Secret) -> _Sealed:
    """The connection's secret, with what to do when it does not open."""
    return _Sealed(
        row.sealed,
        row.key_id,
        Place(tenant_id, row.connection, row.secret),
        f"the secret {row.secret} of {row.connection}",
        f'set it again: fcon connections set-secret {row.connection} {row.secret} --reason "..."',
    )


def _move_secret(tx: Transaction, row_id: UUID, key: EncryptionKey) -> _Moved:
    """Seals one connection's secret again, unless it is gone or under the current key already."""
    row = tx.fetch_one(_Secret, _VALUE, {"id": row_id, "key_id": key.key_id})
    if row is None:
        return _Moved()
    held = _held_secret(tx.tenant_id, row)
    value = _open(key, held)
    if isinstance(value, NotOpened):
        return _Moved(0, (value,), is_whole=False)
    tx.execute(_WRITE_VALUE, {"id": row_id, "sealed": key.seal(value, held.place), "key_id": key.key_id})
    return _Moved(1)


# -- a package index's password ------------------------------------------------------------------


@dataclass(frozen=True)
class _Index:
    """A package index's password as its row holds it."""

    url: str
    password: bytes
    password_key_id: str


_INDEX = """
    SELECT url, password, password_key_id FROM fcon.package_index
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND password_key_id <> %(key_id)s FOR UPDATE
"""
_WRITE_INDEX = """
    UPDATE fcon.package_index SET password = %(sealed)s, password_key_id = %(key_id)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def _move_password(tx: Transaction, row_id: UUID, key: EncryptionKey) -> _Moved:
    """Seals one package index's password again, unless the index is gone or it is under the current key already."""
    row = tx.fetch_one(_Index, _INDEX, {"id": row_id, "key_id": key.key_id})
    if row is None:
        return _Moved()
    place = password_place(tx.tenant_id, row.url)
    fix = "remove the index and add it again: fcon registry indexes remove, then add"
    value = _open(
        key, _Sealed(row.password, row.password_key_id, place, f"the password of the package index {row.url}", fix)
    )
    if isinstance(value, NotOpened):
        return _Moved(0, (value,), is_whole=False)
    tx.execute(_WRITE_INDEX, {"id": row_id, "sealed": key.seal(value, place), "key_id": key.key_id})
    return _Moved(1)


# -- a side's OAuth2 tokens ----------------------------------------------------------------------


@dataclass(frozen=True)
class _Tokens:
    """A side's tokens as its row holds them: each sealed value or hash with its key's id, None where there is none."""

    connection: str
    side: str
    access_sealed: bytes | None
    access_key_id: str | None
    refresh_sealed: bytes | None
    refresh_key_id: str | None
    refresh_hash: str | None
    refresh_hash_key_id: str | None


_TOKENS = """
    SELECT connection, side, access_sealed, access_key_id, refresh_sealed, refresh_key_id,
        refresh_hash, refresh_hash_key_id
    FROM fcon.connection_token WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE
"""
_WRITE_TOKENS = """
    UPDATE fcon.connection_token
    SET access_sealed = %(access_sealed)s, access_key_id = %(access_key_id)s,
        refresh_sealed = %(refresh_sealed)s, refresh_key_id = %(refresh_key_id)s,
        refresh_hash = %(refresh_hash)s, refresh_hash_key_id = %(refresh_hash_key_id)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""
_SIDES_VALUES = """
    SELECT connection, secret, sealed, key_id FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND starts_with(secret, %(side)s || '.')
"""


def _held_tokens(tenant_id: str, row: _Tokens) -> dict[str, _Sealed]:
    """The side's sealed tokens, by the start of their columns' names, each with what to do when it does not open."""
    where = f"the {row.side} side of {row.connection}"
    held: dict[str, _Sealed] = {}
    if row.access_sealed is not None and row.access_key_id is not None:
        place = access_place(tenant_id, row.connection, row.side)
        fix = "nothing to do, a worker gets a new one"
        held["access"] = _Sealed(
            row.access_sealed, row.access_key_id, place, f"the access token of {where}", fix, needs_a_person=False
        )
    if row.refresh_sealed is not None and row.refresh_key_id is not None:
        place = refresh_place(tenant_id, row.connection, row.side)
        fix = (
            f"set the side's refresh token again, by the name fcon connections show {row.connection} lists it under: "
            f'fcon connections set-secret {row.connection} {row.side}.<name> --reason "..."'
        )
        held["refresh"] = _Sealed(
            row.refresh_sealed, row.refresh_key_id, place, f"the refresh token the system gave {where}", fix
        )
    return held


def _hashed_value(tx: Transaction, row: _Tokens, key: EncryptionKey, given: Iterable[str]) -> str | None:
    """The refresh token the side's hash was made from: one of `given`, or a secret of the side; None when none is it."""
    assert row.refresh_hash is not None and row.refresh_hash_key_id is not None  # noqa: S101 - the caller looked
    secrets = tx.fetch_all(_Secret, _SIDES_VALUES, {"connection": row.connection, "side": row.side})
    opened = [_open(key, _held_secret(tx.tenant_id, secret)) for secret in secrets]
    for value in (*given, *opened):
        if isinstance(value, str) and key.is_hash_of(row.refresh_hash, row.refresh_hash_key_id, value, REFRESH_HASH):
            return value
    return None


def _move_tokens(tx: Transaction, row_id: UUID, key: EncryptionKey, *, keep_hash: bool = True) -> _Moved:
    """Seals a side's tokens again, those not under the current key, and moves its refresh token's hash with them.

    Without `keep_hash` the hash is dropped: another side took the same refresh token meanwhile,
    which raises `AlreadyExistsError` with it. A hash whose token is not found is left as it is.
    """
    row = tx.fetch_one(_Tokens, _TOKENS, {"id": row_id})
    if row is None:
        return _Moved()
    changes: dict[str, object] = {}
    opened: dict[str, str] = {}
    not_opened: list[NotOpened] = []
    for name, held in _held_tokens(tx.tenant_id, row).items():
        value = _open(key, held)
        if held.key_id == key.key_id:
            opened |= {name: value} if isinstance(value, str) else {}
        elif isinstance(value, NotOpened):
            not_opened.append(value)
        else:
            opened[name] = value
            changes |= {f"{name}_sealed": key.seal(value, held.place), f"{name}_key_id": key.key_id}
    count = len(changes) // 2
    is_whole = not not_opened
    if row.refresh_hash is not None and row.refresh_hash_key_id != key.key_id:
        value = _hashed_value(tx, row, key, [opened["refresh"]] if "refresh" in opened else [])
        if value is None:
            is_whole = False
        elif keep_hash:
            changes |= {"refresh_hash": key.keyed_hash(value, REFRESH_HASH), "refresh_hash_key_id": key.key_id}
        else:
            changes |= {"refresh_hash": None, "refresh_hash_key_id": None}
    if changes:
        tx.execute(_WRITE_TOKENS, {**vars(row), **changes, "id": row_id})
    return _Moved(count, tuple(not_opened), is_whole)


# -- the run -------------------------------------------------------------------------------------

_MOVES: Mapping[str, Callable[[Transaction, UUID, EncryptionKey], _Moved]] = {
    "connection_secret": _move_secret,
    "connection_token": _move_tokens,
    "package_index": _move_password,
}


def _under_another_key(store: Store, caller: Caller, key: EncryptionKey) -> list[_Found]:
    """The rows of every tenant that hold something under another key than the current one."""
    with store.transaction(caller.context) as tx:
        return tx.fetch_across_tenants(_Found, "sealed_under_another_key", {"key_id": key.key_id})


def _move(store: Store, caller: Caller, found: _Found, key: EncryptionKey) -> _Moved:
    """Moves one row to the current key, in its tenant and in a transaction of its own."""
    context = replace(caller.context, tenant_id=found.tenant_id)
    try:
        return store.run(context, lambda tx: _MOVES[found.kind](tx, found.id, key))
    except AlreadyExistsError:  # only a refresh token's hash is unique, and another side holds it by now
        return store.run(context, lambda tx: _move_tokens(tx, found.id, key, keep_hash=False))


def _record(store: Store, caller: Caller, moved: Mapping[_Found, _Moved], *, is_complete: bool) -> None:
    """Writes the run's audit record in the caller's tenant and in each it moved rows of, with that tenant's counts."""
    for tenant_id in sorted({caller.context.tenant_id} | {found.tenant_id for found in moved}):
        rows = [each for found, each in moved.items() if found.tenant_id == tenant_id]
        with store.transaction(replace(caller.context, tenant_id=tenant_id)) as tx:
            tx.record_run(
                ENCRYPTION_KEY,
                {
                    "secrets_sealed_again": sum(each.count for each in rows),
                    "secrets_not_opened": sum(len(each.not_opened) for each in rows),
                    "is_complete": is_complete,
                },
            )


def _left(store: Store, caller: Caller, moved: dict[_Found, _Moved], key: EncryptionKey) -> int:
    """How many rows came under another key since they were looked at: a process still seals with it.

    A row holding a value that does not open is looked at once more, since a value written beside it,
    or in its place, may open: one that does is moved, added to `moved`, and its row counted.
    A row no longer listed was set again or removed meanwhile, and is no longer named.
    """
    left = 0
    listed = _under_another_key(store, caller, key)
    for found in moved.keys() - set(listed):
        moved[found] = replace(moved[found], not_opened=())
    for found in listed:
        before = moved.get(found)
        if before is None or before.is_whole:
            left += 1
            continue
        again = _move(store, caller, found, key)
        moved[found] = replace(again, count=before.count + again.count)
        left += again.count > 0
    return left


def reseal(store: Store, caller: Caller, key: EncryptionKey | None) -> Resealed:
    """Seals again under the current key everything sealed under another, in every tenant, for an administrator.

    Each row in a transaction of its own; the run is audited when it ends, also when it is stopped
    or fails part of the way. Raises `NotAllowedError`, and `NoEncryptionKeyError` without a key.
    """
    require(store, caller, Action.RESEAL_SECRETS)
    if key is None:
        raise NoEncryptionKeyError
    moved: dict[_Found, _Moved] = {}
    is_complete = False
    try:
        for found in _under_another_key(store, caller, key):
            moved[found] = _move(store, caller, found, key)
        left = _left(store, caller, moved, key)
        is_complete = True
    finally:
        _record(store, caller, moved, is_complete=is_complete)
    return Resealed(
        sum(each.count for each in moved.values()),
        tuple(value for each in moved.values() for value in each.not_opened),
        left,
    )
