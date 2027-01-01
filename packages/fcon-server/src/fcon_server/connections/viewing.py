"""Seeing connections: the list, and one connection's values in force (connection-secrets decisions 2, 5 and 8).

A setting's value in force is the operator's, else the code's (`default` in the schema), else
not set; each comes with its row's version, 0 when it has none, which a change may name. A
secret shows only as set or not, with who set it and when: no read path here touches its sealed
bytes. The last test comes with its self-check's lines, when it was one. A connection that signs
in with OAuth2 shows, for each side set (a setting or a secret of it given), where its sign-in
stands (`sign_in_shown`; issue 88, point 5); where its package lets the write side take the read
side's client, the write side's client shows as `read_client_shown` says (issue 218). One whose operator chooses how each side signs in
shows each side whole (`sides_shown`; ADR 0057), and counts only what the chosen kinds need. A connection the code no longer names is still shown while it has stored values, flagged.
For `fcon connections list|show` now, and the pages (#87) later; seeing needs `SEE_CONNECTIONS`.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial

from fcon_sdk.boundary.self_check import CheckLine
from fcon_sdk.kit.sign_in import SIGN_IN_MARK
from fcon_server.connections.named import (
    SIDES,
    NamedConnection,
    Schema,
    as_text,
    coming_connections,
    named_connections,
    settable_connections,
)
from fcon_server.connections.read_client_shown import addresses_shown, is_same_client, with_read_client
from fcon_server.connections.refusals import NoSuchConnectionError
from fcon_server.connections.self_check import from_json
from fcon_server.connections.shown_values import ShownSecret, ShownSetting, Source
from fcon_server.connections.sides_shown import ShownSide, set_by_name, shown_sides
from fcon_server.connections.sign_in_shown import ShownSignIn, side_sign_ins
from fcon_server.connections.sign_in_values import SideSignIn, side_sign_in, stored_names
from fcon_server.connections.test_requests import is_testing
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.names import names_of
from fcon_server.users.rights import Action, Caller, require

NO_LONGER_IN_THE_CODE = "no longer in the code"


@dataclass(frozen=True)
class LastTest:
    """A connection's last test: OK, or the reason it failed; who ran it and when; a self-check's lines, if it was one."""

    is_ok: bool
    reason: str | None
    tested_by: str
    tested_at: datetime
    lines: tuple[CheckLine, ...] = ()


@dataclass(frozen=True)
class ShownConnection:
    """A connection: what uses it, whether the code still names it, its settings and secrets by name, its last test.

    One with `users` that is not `is_in_code` is named only by an installed version never switched on yet.
    `is_testing` says a test asked for on its page is not done yet (run-actions, design decision 4).
    `sides` are both sides of one whose operator chooses how each signs in, none for any other;
    `settings` and `secrets` still hold their values.
    """

    name: str
    users: tuple[str, ...]
    is_in_code: bool
    settings: tuple[ShownSetting, ...]
    secrets: tuple[ShownSecret, ...]
    last_test: LastTest | None
    is_testing: bool = False
    sign_ins: tuple[ShownSignIn, ...] = ()
    sides: tuple[ShownSide, ...] = ()

    @property
    def used_by(self) -> str:
        """What uses it, or will once its version is switched on, or that the code no longer names it."""
        if not self.users:
            return NO_LONGER_IN_THE_CODE
        once = dict.fromkeys(self.users)  # two installed versions may name the same user
        return ", ".join(once) + ("" if self.is_in_code else ", not switched on yet")

    @property
    def other_settings(self) -> tuple[ShownSetting, ...]:
        """Its settings that are no part of a choice of sign-in."""
        chosen = {each.setting for side in self.sides for each in side.settings.values()}
        return tuple(each for each in self.settings if each.setting not in chosen)

    @property
    def other_secrets(self) -> tuple[ShownSecret, ...]:
        """Its secrets that are no part of a choice of sign-in."""
        chosen = {each.secret for side in self.sides for each in side.secrets.values()}
        return tuple(each for each in self.secrets if each.secret not in chosen)

    @property
    def settings_count(self) -> tuple[int, int]:
        """How many of its settings have a value in force, and how many it needs: of a side's sign-in, the chosen kind's."""
        needed = [each.value is not None for each in self.other_settings]
        needed += [is_set for side in self.sides for is_set in side.needed_settings()]
        return sum(needed), len(needed)

    @property
    def secrets_count(self) -> tuple[int, int]:
        """How many of its secrets are set, and how many it needs: of a side's sign-in, the chosen kind's.

        A write side's client secret taken from the read side's counts as set.
        """
        needed = [each.is_set or each.from_read_side for each in self.other_secrets]
        needed += [is_set for side in self.sides for is_set in side.needed_secrets()]
        return sum(needed), len(needed)


@dataclass(frozen=True)
class _SettingRow:
    """An operator's value of one setting, null once cleared, as the query reads it."""

    connection: str
    setting: str
    value: str | None
    updated_by: str
    updated_at: datetime
    row_version: int


@dataclass(frozen=True)
class _SecretRow:
    """A secret's row without its sealed bytes."""

    connection: str
    secret: str
    updated_by: str
    updated_at: datetime
    row_version: int
    addresses_fingerprint: str | None


@dataclass(frozen=True)
class _TestRow:
    """A connection's last test as the query reads it."""

    connection: str
    is_ok: bool
    reason: str | None
    created_by: str
    created_at: datetime
    lines: object


@dataclass
class _Stored:
    """What is stored for one connection: its setting and secret rows by name, and its last test."""

    settings: dict[str, _SettingRow] = field(default_factory=dict[str, _SettingRow])
    secrets: dict[str, _SecretRow] = field(default_factory=dict[str, _SecretRow])
    last_test: _TestRow | None = None

    @property
    def has_values(self) -> bool:
        """Whether it holds any value: a setting not cleared, or a secret."""
        return bool(self.secrets) or any(row.value is not None for row in self.settings.values())

    def sides_set(self) -> list[str]:
        """The sides of a package's connection given a value: a setting not cleared, or a secret, named `<side>.<name>`."""
        names = [*self.secrets, *(name for name, row in self.settings.items() if row.value is not None)]
        return [side for side in SIDES if any(name.startswith(f"{side}.") for name in names)]


# Each query reads one connection's rows, or, given None, every connection's.
_SETTINGS = """
    SELECT connection, setting, value, updated_by, updated_at, row_version FROM fcon.connection_setting
    WHERE tenant_id = %(tenant_id)s AND (%(connection)s::text IS NULL OR connection = %(connection)s)
"""

_SECRETS = """
    SELECT connection, secret, updated_by, updated_at, row_version, addresses_fingerprint FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND (%(connection)s::text IS NULL OR connection = %(connection)s)
"""

_LAST_TESTS = """
    SELECT DISTINCT ON (connection) connection, is_ok, reason, created_by, created_at, lines FROM fcon.connection_test
    WHERE tenant_id = %(tenant_id)s AND (%(connection)s::text IS NULL OR connection = %(connection)s)
    ORDER BY connection, created_at DESC, id DESC
"""


def _stored(tx: Transaction, connection: str | None) -> dict[str, _Stored]:
    """What is stored for the connection named, or for every connection given None, by connection."""
    found: dict[str, _Stored] = {}
    params = {"connection": connection}
    for row in tx.fetch_all(_SettingRow, _SETTINGS, params):
        found.setdefault(row.connection, _Stored()).settings[row.setting] = row
    for row in tx.fetch_all(_SecretRow, _SECRETS, params):
        found.setdefault(row.connection, _Stored()).secrets[row.secret] = row
    for row in tx.fetch_all(_TestRow, _LAST_TESTS, params):
        found.setdefault(row.connection, _Stored()).last_test = row
    return found


def _setting(name: str, schema: Schema | None, row: _SettingRow | None) -> ShownSetting:
    """One setting in force, given its schema property (None when the code no longer has it) and its row."""
    version = 0 if row is None else row.row_version
    has_default = schema is not None and "default" in schema
    if row is not None and row.value is not None:
        return ShownSetting(name, row.value, Source.OPERATOR, row.updated_by, row.updated_at, version, has_default)
    if schema is not None and has_default:
        return ShownSetting(name, as_text(schema["default"]), Source.CODE, None, None, version, has_default=True)
    return ShownSetting(name, None, Source.NOT_SET, None, None, version)


def _secret(name: str, row: _SecretRow | None) -> ShownSecret:
    """One secret, set when it has a row."""
    if row is None:
        return ShownSecret(name, False, None, None, 0)
    return ShownSecret(name, True, row.updated_by, row.updated_at, row.row_version, row.addresses_fingerprint)


def _to_set(settable: NamedConnection | None, coming: frozenset[str]) -> NamedConnection | None:
    """The connection as an installed version names it; with what will use it only while that version has never served."""
    return settable if settable is None or settable.name in coming else replace(settable, users=())


def _with_addresses(
    named: NamedConnection, settings: tuple[ShownSetting, ...], secrets: tuple[ShownSecret, ...]
) -> tuple[ShownSecret, ...]:
    """The secrets, each one of a side's sign-in with the fingerprint of the addresses that side is shown with.

    Made from the settings read, never by a second query: the page's form carries it, so it must be
    of the addresses the page shows (refuse-stale-secret-form design decision 3).
    """
    signs_in = None if named.sign_in is None else side_sign_in(named.sign_in)
    if signs_in is None:
        return secrets
    by_setting = {each.setting: each for each in settings}
    entered_for: dict[str, str] = {}
    for side in (replace(signs_in, side=each) for each in SIDES):
        addresses = addresses_shown(side, by_setting)
        entered_for |= {stored: addresses for stored, is_secret in stored_names(side).values() if is_secret}
    return tuple(replace(each, entered_for=entered_for.get(each.secret)) for each in secrets)


def _shown(name: str, named: NamedConnection | None, stored: _Stored, is_in_code: bool) -> ShownConnection:
    """The connection `name` as shown: from the fields of what names it, else from what is stored."""
    test = stored.last_test
    last_test = (
        None
        if test is None
        else LastTest(test.is_ok, test.reason, test.created_by, test.created_at, from_json(test.lines))
    )
    if named is None:
        kept = sorted(setting for setting, row in stored.settings.items() if row.value is not None)
        settings = tuple(_setting(each, None, stored.settings[each]) for each in kept)
        secrets = tuple(_secret(each, stored.secrets[each]) for each in sorted(stored.secrets))
        return ShownConnection(name, (), False, settings, secrets, last_test)
    fields: Mapping[str, Schema] = named.settings
    settings = tuple(_setting(each, fields[each], stored.settings.get(each)) for each in sorted(fields))
    secrets = tuple(_secret(each, stored.secrets.get(each)) for each in sorted(named.secrets))
    write = _write_sign_in(named)
    if write is not None:
        settings, secrets = with_read_client(write, settings, secrets)
    secrets = _with_addresses(named, settings, secrets)
    sides = shown_sides(named, settings, secrets)
    return ShownConnection(name, named.users, is_in_code, settings, secrets, last_test, sides=sides)


def list_connections(store: Store, caller: Caller) -> list[ShownConnection]:
    """Every connection the code names, or an installed version still to be switched on names, and every one no longer named that holds values, by name."""
    require(store, caller, Action.SEE_CONNECTIONS)
    with store.transaction(caller.context) as tx:
        named = named_connections(tx)
        settable, coming = settable_connections(tx), coming_connections(tx)
        stored = _stored(tx, None)
    names = set(named) | coming | {name for name, values in stored.items() if values.has_values}
    return [
        _shown(name, named.get(name) or _to_set(settable.get(name), coming), stored.get(name, _Stored()), name in named)
        for name in sorted(names)
    ]


def _write_sign_in(named: NamedConnection) -> SideSignIn | None:
    """The write side of a connection a connector signs in to with the one OAuth2 its package declares; None for any other."""
    side = None if named.sign_in is None else side_sign_in(named.sign_in)
    return None if side is None else replace(side, side="write")


def _with_same_client(shown: ShownConnection, named: NamedConnection | None) -> tuple[ShownSignIn, ...]:
    """The connection's Sign-in lines, the write side's saying when it signs in with the read side's client id.

    Only while both sides are set, as the self-check warns only then: a side not set shares nothing.
    """
    write = None if named is None else _write_sign_in(named)
    both_set = {each.side for each in shown.sign_ins} == set(SIDES)
    same = write is not None and both_set and is_same_client(write, shown.settings)
    return tuple(replace(each, same_client=same and each.side == "write") for each in shown.sign_ins)


def _signs_in(named: NamedConnection) -> bool:
    """Whether a connector using the connection signs in with the one OAuth2 its package declares: its schema marks its settings."""
    is_chosen = named.sign_in is not None and "kinds" in named.sign_in["sign_in"]
    return not is_chosen and any(schema.get(SIGN_IN_MARK) is True for schema in named.settings.values())


def show_connection(store: Store, caller: Caller, name: str) -> ShownConnection:
    """The connection `name`, each value in force with its source and version, whether a test of it is open, its sign-ins.

    With the fields an installed version not switched on yet names too, since its values are set
    before its switch (`settable_connections`). Raises `NoSuchConnectionError` when neither names
    it and it holds no values.
    """
    require(store, caller, Action.SEE_CONNECTIONS)
    with store.transaction(caller.context) as tx:
        is_in_code = name in named_connections(tx)
        named = settable_connections(tx).get(name)
        if not is_in_code:
            named = _to_set(named, coming_connections(tx))
        stored = _stored(tx, name).get(name, _Stored())
        testing = is_testing(tx, name)
        signs_in = named is not None and _signs_in(named)
        sign_ins = side_sign_ins(tx, name, stored.sides_set()) if signs_in else ()
        tokens = {each.side: each for each in side_sign_ins(tx, name, SIDES)}
        if named is None and not stored.has_values:
            raise NoSuchConnectionError(name)
        shown = replace(_shown(name, named, stored, is_in_code), sign_ins=sign_ins)
        sides = tuple(
            replace(set_by_name(each, partial(names_of, tx)), token=tokens[each.side]) for each in shown.sides
        )
    return replace(shown, is_testing=testing, sign_ins=_with_same_client(shown, named), sides=sides)
