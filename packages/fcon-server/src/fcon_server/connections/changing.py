"""Changing a connection's values, and recording its tests (connection-secrets decisions 2 to 5, 8 and 9).

- Every change needs a reason (non-blank, at most `LONGEST_REASON` characters), in every
  environment; the store writes it on the change's audit record.
- A setting takes only a value its schema property's kind takes, checked with the SDK's own
  conversion, so what the server takes the host takes too; it is kept as the environment's text.
- A secret is at least `SHORTEST` characters (the masker's shortest) and is sealed under the
  server's key; without one it is refused.
- A change may name the version it read (`Target.seen_version`): applied only at that version,
  else refused as changed since it was read; a first value racing another meets the unique
  constraint and gets the same refusal. Without one, the row is held (`FOR UPDATE`).
- A refusal is rolled back, audited in a transaction of its own, then raised.
- Each change, refusal and test writes one line on the logger `fcon.connections`, never a value
  of a secret. A test of a connector package's connection keeps its self-check's lines.
- A change to a side's OAuth2 sign-in setting or secret starts the side's shared token afresh in
  the same transaction, the side's token row locked first; a new address clears the side's
  secrets, a refresh token another side holds is refused, and a sign-in secret keeps the
  addresses it was saved under (`sign_in_edits`; oauth2-tokens decision 9).
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import LiteralString
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_sdk.boundary.secrets import SHORTEST
from fcon_sdk.boundary.self_check import CheckLine
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.settings import environment_value
from fcon_server.api.environment import LONGEST_REASON
from fcon_server.connections.named import NamedConnection, as_text, settable_connections
from fcon_server.connections.refusals import (
    BadValueError,
    ChangedSinceReadError,
    ConnectionRefusedError,
    IsASecretError,
    NeedsAReasonError,
    NoEncryptionKeyError,
    NoSuchConnectionError,
    RefreshTokenInUseError,
    SecretTooShortError,
    UnknownSecretError,
    UnknownSettingError,
)
from fcon_server.connections.sealing import EncryptionKey, Place
from fcon_server.connections.self_check import as_json
from fcon_server.connections.sign_in_edits import HeldSide, edited_part, hold, secret_edited, setting_edited
from fcon_server.store.context import Context
from fcon_server.store.errors import AlreadyExistsError
from fcon_server.store.tables import CONNECTION_SECRET, CONNECTION_SETTING, CONNECTION_TEST, Table
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, NotAllowedError, require

logger = logging.getLogger("fcon.connections")

# What a refused unknown secret's audit record and log line say instead of the name given, which
# may be the value typed in the name's place.
UNKNOWN_SECRET = "(an unknown secret)"  # noqa: S105 - a placeholder name, not a secret


@dataclass(frozen=True)
class Target:
    """What a change is to: a connection's setting or secret, by name, and the version it read, if it says."""

    connection: str
    name: str
    seen_version: int | None = None


@dataclass(frozen=True)
class Changed:
    """What a change did: the setting's or secret's version now, 0 when it has never had a row."""

    connection: str
    name: str
    version: int


@dataclass(frozen=True)
class _Held:
    """A setting's or secret's row, locked for the change: its id, its value (a secret's: none) and version."""

    id: UUID
    value: str | None
    row_version: int


_SETTING_HELD = """
    SELECT id, value, row_version FROM fcon.connection_setting
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND setting = %(name)s
    FOR UPDATE
"""

_SEALED_HELD = """
    SELECT id, NULL::text AS value, row_version FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND secret = %(name)s
    FOR UPDATE
"""


@dataclass(frozen=True)
class _Kind:
    """A kind of change: the table it writes, the column naming what it changes, the query holding its row, the log's verb."""

    table: Table
    name_column: str
    held: LiteralString
    done: str


_SET = _Kind(CONNECTION_SETTING, "setting", _SETTING_HELD, "set the setting")
_CLEARED = _Kind(CONNECTION_SETTING, "setting", _SETTING_HELD, "cleared the setting")
_SET_SECRET = _Kind(CONNECTION_SECRET, "secret", _SEALED_HELD, "set the secret")


# The refusals of a secret that come after its name was found among the connection's secrets:
# only they may repeat the name given.
_AFTER_THE_NAME = (ChangedSinceReadError, SecretTooShortError, NoEncryptionKeyError, RefreshTokenInUseError)


def _shown(kind: _Kind, target: Target, refused: Exception | None) -> Target:
    """The target as a refusal's audit record and log line name it.

    A secret's name is shown only once it is known to be one of the connection's secrets: before
    that it may be the value typed in the name's place, so it shows as `UNKNOWN_SECRET`.
    """
    if kind is _SET_SECRET and not isinstance(refused, _AFTER_THE_NAME):
        return replace(target, name=UNKNOWN_SECRET)
    return target


def _log_refusal(caller: Caller, target: Target, refused: Exception) -> None:
    """Writes the log line of a refused change: the tenant, who, the connection and name, and why."""
    context = caller.context
    logger.warning(
        "tenant %s: refused %s's change to %s of %s: %s",
        context.tenant_id,
        context.actor,
        target.name,
        target.connection,
        refused,
    )


def _require(store: Store, caller: Caller, action: Action, target: Target) -> None:
    """Refuses a caller below the role `action` needs, as `require` does, and logs the refusal."""
    try:
        require(store, caller, action)
    except NotAllowedError as refused:
        _log_refusal(caller, target, refused)
        raise


def _check_reason(context: Context) -> None:
    """Raises `NeedsAReasonError` for a change with no reason, or with one longer than `LONGEST_REASON`."""
    reason = context.reason or ""
    if not reason.strip():
        raise NeedsAReasonError
    if len(reason) > LONGEST_REASON:
        raise NeedsAReasonError(too_long=True)


def _changing(
    store: Store, caller: Caller, target: Target, kind: _Kind, work: Callable[[Transaction], Changed]
) -> Changed:
    """Runs one change: checks the right and the reason, runs `work(tx)`, logs it; audits and logs a refusal.

    A unique violation of a racing first value becomes `ChangedSinceReadError`.
    """
    _require(store, caller, Action.CHANGE_CONNECTIONS, _shown(kind, target, None))
    context = caller.context
    try:
        _check_reason(context)
        with store.transaction(context) as tx:
            try:
                changed = work(tx)
            except AlreadyExistsError as raced:
                raise ChangedSinceReadError(target.connection, target.name) from raced
    except ConnectionRefusedError as refused:
        named = _shown(kind, target, refused)
        with store.transaction(context) as tx:
            tx.refuse(kind.table, f"{named.connection}/{named.name}", f"{refused}.")
        _log_refusal(caller, named, refused)
        raise
    logger.info(
        "tenant %s: %s %s %s of %s, now at version %d",
        context.tenant_id,
        context.actor,
        kind.done,
        target.name,
        target.connection,
        changed.version,
    )
    return changed


def _named(tx: Transaction, connection: str) -> NamedConnection:
    """The connection the code or an installed version names `connection`; raises `NoSuchConnectionError` when none does."""
    found = settable_connections(tx).get(connection)
    if found is None:
        raise NoSuchConnectionError(connection)
    return found


def _held_row(tx: Transaction, kind: _Kind, target: Target) -> _Held | None:
    """The target's setting or secret row, locked, once checked against the version the change read.

    None when it has never had a row. Raises `ChangedSinceReadError` when the change read another version.
    """
    params = {"connection": target.connection, "name": target.name}
    row = tx.fetch_one(_Held, kind.held, params)
    version = 0 if row is None else row.row_version
    if target.seen_version is not None and target.seen_version != version:
        raise ChangedSinceReadError(target.connection, target.name)
    return row


def _write(tx: Transaction, kind: _Kind, target: Target, values: dict[str, object]) -> Changed:
    """Writes the target's row: the first one, or the locked one at its version; gives its version now."""
    row = _held_row(tx, kind, target)
    if row is None:
        tx.insert(kind.table, {"connection": target.connection, kind.name_column: target.name, **values})
        return Changed(target.connection, target.name, 1)
    return Changed(target.connection, target.name, tx.update(kind.table, {"id": row.id}, values, row.row_version))


def _held_sign_in(tx: Transaction, connection: NamedConnection | None, name: str) -> HeldSide | None:
    """The side whose sign-in the setting or secret `name` is part of, its token row locked; None when it is none's."""
    edited = edited_part(connection, name)
    return None if edited is None else hold(tx, edited)


def _set(tx: Transaction, target: Target, value: str) -> Changed:
    """Sets the setting in `tx`, in the environment's spelling; raises a refusal when it cannot be taken.

    A sign-in setting starts its side afresh (`sign_in_edits.setting_edited`).
    """
    connection = _named(tx, target.connection)
    if target.name in connection.secrets or target.name in connection.secrets.values():
        raise IsASecretError(target.connection, target.name)
    schema = connection.settings.get(target.name)
    if schema is None:
        raise UnknownSettingError(target.connection, target.name, connection.settings)
    try:
        typed = environment_value(target.name, schema, value)
    except FlowCodeError as wrong:
        raise BadValueError(target.connection, f"{wrong.message}. {wrong.fix}") from wrong
    held = _held_sign_in(tx, connection, target.name)
    changed = _write(tx, _SET, target, {"value": as_text(typed)})
    if held is not None:
        setting_edited(tx, held)
    return changed


def set_setting(store: Store, caller: Caller, target: Target, value: str) -> Changed:
    """Sets the operator's value of a connection's setting, for a caller who may change connections.

    Raises `NotAllowedError`, or a `ConnectionRefusedError` once audited: no reason, an unknown
    connection or setting, a secret's name, a value not of the setting's kind, a stale version.
    """
    return _changing(store, caller, target, _SET, lambda tx: _set(tx, target, value))


def _clear(tx: Transaction, target: Target) -> Changed:
    """Clears the setting in `tx`; with no operator's value, checks the name and writes nothing.

    A sign-in setting cleared starts its side afresh (`sign_in_edits.setting_edited`).
    """
    held = _held_sign_in(tx, settable_connections(tx).get(target.connection), target.name)
    row = _held_row(tx, _CLEARED, target)
    if row is not None and row.value is not None:
        version = tx.update(CONNECTION_SETTING, {"id": row.id}, {"value": None}, row.row_version)
        if held is not None:
            setting_edited(tx, held)
        return Changed(target.connection, target.name, version)
    connection = _named(tx, target.connection)
    if target.name not in connection.settings:
        raise UnknownSettingError(target.connection, target.name, connection.settings)
    return Changed(target.connection, target.name, 0 if row is None else row.row_version)


def clear_setting(store: Store, caller: Caller, target: Target) -> Changed:
    """Clears the operator's value of a connection's setting (to null), so the code's is in force again.

    Allowed on a connection the code no longer names. Raises as `set_setting` does.
    """
    return _changing(store, caller, target, _CLEARED, lambda tx: _clear(tx, target))


def _set_secret(tx: Transaction, context: Context, target: Target, value: str, key: EncryptionKey | None) -> Changed:
    """Seals and stores the secret in `tx`; raises a refusal when it cannot be taken.

    A sign-in secret starts its side afresh (`sign_in_edits.secret_edited`) and keeps the
    fingerprint of the addresses in force; any other keeps none.
    """
    connection = _named(tx, target.connection)
    if target.name not in connection.secrets:
        raise UnknownSecretError(target.connection, connection.secrets)
    if len(value) < SHORTEST:
        raise SecretTooShortError(SHORTEST)
    if key is None:
        raise NoEncryptionKeyError
    held = _held_sign_in(tx, connection, target.name)
    if held is not None:
        secret_edited(tx, held, value, key)
    sealed = key.seal(value, Place(context.tenant_id, target.connection, target.name))
    addresses = None if held is None else held.addresses
    return _write(tx, _SET_SECRET, target, {"sealed": sealed, "key_id": key.key_id, "addresses_fingerprint": addresses})


def set_secret(store: Store, caller: Caller, target: Target, value: str, *, key: EncryptionKey | None) -> Changed:
    """Sets or replaces a connection's secret, sealed under `key`, for a caller who may change connections.

    Raises `NotAllowedError`, or a `ConnectionRefusedError` once audited: no reason, an unknown
    connection or secret, a value shorter than `SHORTEST`, no key, a stale version. The value is
    never logged, audited or returned.
    """
    return _changing(store, caller, target, _SET_SECRET, lambda tx: _set_secret(tx, caller.context, target, value, key))


def record_test(
    store: Store, caller: Caller, connection: str, failed: str | None, lines: Sequence[CheckLine] = ()
) -> None:
    """Records a test of `connection`: OK when `failed` is None, else failed for that (masked) reason.

    `lines` are a connector package's self-check's, kept with the test. For a caller who may
    test connections; raises `NotAllowedError` otherwise.
    """
    _require(store, caller, Action.TEST_CONNECTIONS, Target(connection, "test"))
    context = caller.context
    kept = as_json(lines)
    values = {"connection": connection, "is_ok": failed is None, "reason": failed}
    with store.transaction(context) as tx:
        tx.insert(CONNECTION_TEST, values | {"lines": None if kept is None else Jsonb(kept)})
    outcome = "ok" if failed is None else "failed"
    logger.info("tenant %s: %s tested %s: %s", context.tenant_id, context.actor, connection, outcome)
