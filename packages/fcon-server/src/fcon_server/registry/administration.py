"""An administrator's package indexes and registry limits (package-registry, design decision 6).

For `fcon registry indexes add | remove | list` and `fcon registry limits`, run on the server's
machine like `fcon users` and `fcon tokens`, as an administrator; and for the dashboard's Registry
page, whose forms name the version of what they read (dashboard-pages, design decision 8). Every change is a store write,
so it is audited. An index's password is sealed under FCON_ENCRYPTION_KEY, as a connection's
secrets are (ADR 0036), and never shown again: the list says only whether one is set. The publish
service reads the indexes to ask through `indexes_to_ask`, PyPI when none is listed.
"""

import re
from dataclasses import dataclass, field, fields, replace
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from fcon_server.connections.sealing import EncryptionKey, Place
from fcon_server.registry.indexes import PYPI, PackageIndex, is_allowed_address
from fcon_server.registry.limits import Limits, read_limits, stored_bytes
from fcon_server.store.errors import AlreadyExistsError, ChangedBySomeoneElseError
from fcon_server.store.tables import PACKAGE_INDEX, REGISTRY_LIMIT
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.names import names_of
from fcon_server.users.rights import Action, Caller, require

LONGEST_ADDRESS = 2000  # characters, as the table's check
_PLAIN = re.compile(r"[\x21-\x7e]+")  # printable ASCII, no space or control character


class IndexAddressNotAllowedError(Exception):
    """An index's address is not an HTTPS address (or one on this machine) with no password, query or fragment."""

    def __init__(self, why: str) -> None:
        super().__init__(f"the package index's address {why}")


class IndexListedAlreadyError(Exception):
    """The index is listed already."""

    def __init__(self, url: str) -> None:
        super().__init__(f"the package index {url} is listed already")
        self.url = url


class NoSuchIndexError(Exception):
    """No index of the tenant has the address."""

    def __init__(self, url: str) -> None:
        super().__init__(f"no package index {url} is listed")
        self.url = url


class NoKeyForPasswordError(Exception):
    """An index's password can't be sealed or opened: the server has no FCON_ENCRYPTION_KEY."""

    def __init__(self, url: str) -> None:
        super().__init__(f"the password of the package index {url} needs FCON_ENCRYPTION_KEY, which is not set")
        self.url = url


class LimitNotAllowedError(Exception):
    """A limit is not a whole number above zero."""

    def __init__(self, name: str, value: int) -> None:
        super().__init__(f"{name} must be a whole number above zero, not {value}")


@dataclass(frozen=True)
class NewIndex:
    """An index to add: its address, and the username and password it takes, if any."""

    url: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ListedIndex:
    """An index as the list shows it: its address, its username, and whether a password is set, never the password."""

    url: str
    username: str | None
    has_password: bool


@dataclass(frozen=True)
class LimitsChange:
    """The limits to set; one left None stays as it is."""

    file_bytes: int | None = None
    quota_bytes: int | None = None
    publishes_per_hour: int | None = None

    def check(self) -> None:
        """Refuses a limit that is not above zero, with `LimitNotAllowedError`."""
        for each in fields(self):
            value: int | None = getattr(self, each.name)
            if value is not None and value <= 0:
                raise LimitNotAllowedError(each.name, value)

    def values(self) -> dict[str, int]:
        """The limits to set, by column."""
        return {each.name: getattr(self, each.name) for each in fields(self) if getattr(self, each.name) is not None}


def index_address(url: str) -> str:
    """The index's address as it is kept, ending in `/`; raises `IndexAddressNotAllowedError` for one not allowed.

    Allowed: HTTPS, or plain HTTP to this machine; a host; no username or password (they are
    given apart, so the password is sealed), query or fragment; printable, at most 2000 characters.
    """
    if not url:
        raise IndexAddressNotAllowedError("is needed")
    if len(url) > LONGEST_ADDRESS or not _PLAIN.fullmatch(url):
        raise IndexAddressNotAllowedError(f"is not one line of at most {LONGEST_ADDRESS} printable characters")
    if not is_allowed_address(url):
        raise IndexAddressNotAllowedError("is not over HTTPS")
    parts = urlsplit(url)
    if not parts.hostname:
        raise IndexAddressNotAllowedError("has no host")
    if parts.username is not None or parts.password is not None:
        raise IndexAddressNotAllowedError("holds a username or password: give them as the index's own")
    if parts.query or parts.fragment:
        raise IndexAddressNotAllowedError("has a query or a fragment")
    return url if url.endswith("/") else url + "/"


def password_place(tenant_id: str, url: str) -> Place:
    """Where an index's password is sealed: its tenant and its address."""
    return Place(tenant_id, f"package index {url}", "password")


@dataclass(frozen=True)
class _Index:
    """An index's row, with its sealed password."""

    id: UUID
    url: str
    username: str | None
    password: bytes | None
    password_key_id: str | None
    row_version: int


_INDEXES = """
    SELECT id, url, username, password, password_key_id, row_version FROM fcon.package_index
    WHERE tenant_id = %(tenant_id)s ORDER BY position, id
"""
_BY_ADDRESS = """
    SELECT id, url, username, password, password_key_id, row_version FROM fcon.package_index
    WHERE tenant_id = %(tenant_id)s AND url = %(url)s FOR UPDATE
"""


@dataclass(frozen=True)
class _Position:
    """The place after the last listed index."""

    position: int


_NEXT = "SELECT coalesce(max(position), 0) + 1 AS position FROM fcon.package_index WHERE tenant_id = %(tenant_id)s"


def add_index(store: Store, caller: Caller, new: NewIndex, key: EncryptionKey | None) -> ListedIndex:
    """Lists the index after the others, its password sealed under `key`, for an administrator; gives it as listed.

    Raises `IndexAddressNotAllowedError`, `NoKeyForPasswordError` for a password with no key, and
    `IndexListedAlreadyError`.
    """
    require(store, caller, Action.MANAGE_REGISTRY)
    url = index_address(new.url)
    if new.password is not None and key is None:
        raise NoKeyForPasswordError(url)
    try:
        with store.transaction(caller.context) as tx:
            found = tx.fetch_one(_Position, _NEXT)
            values: dict[str, object] = {"url": url, "position": 1 if found is None else found.position}
            values["username"] = new.username
            if new.password is not None and key is not None:
                values["password"] = key.seal(new.password, password_place(tx.tenant_id, url))
                values["password_key_id"] = key.key_id
            tx.insert(PACKAGE_INDEX, values)
    except AlreadyExistsError:
        raise IndexListedAlreadyError(url) from None
    return ListedIndex(url, new.username, new.password is not None)


def remove_index(store: Store, caller: Caller, url: str) -> None:
    """Takes the index `url` off the list, for an administrator.

    Raises `IndexAddressNotAllowedError` for an address no index can have, so one holding a
    password is never echoed, and `NoSuchIndexError` when it is not listed.
    """
    require(store, caller, Action.MANAGE_REGISTRY)
    kept = index_address(url)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_one(_Index, _BY_ADDRESS, {"url": kept})
        if found is None:
            raise NoSuchIndexError(kept)
        tx.delete(PACKAGE_INDEX, {"id": found.id}, found.row_version)


def list_indexes(store: Store, caller: Caller) -> list[ListedIndex]:
    """The tenant's indexes in the order they are asked, for an administrator; never a password. Empty: PyPI is asked."""
    require(store, caller, Action.MANAGE_REGISTRY)
    with store.transaction(caller.context) as tx:
        rows = tx.fetch_all(_Index, _INDEXES)
    return [ListedIndex(row.url, row.username, row.password is not None) for row in rows]


def indexes_to_ask(tx: Transaction, key: EncryptionKey | None) -> list[PackageIndex]:
    """The tenant's indexes in order, each password opened under `key`; PyPI alone when none is listed.

    Raises `NoKeyForPasswordError` for a password with no key, and the sealing's `CannotOpenError`
    for one that does not open.
    """
    indexes: list[PackageIndex] = []
    for row in tx.fetch_all(_Index, _INDEXES):
        password = None
        if row.password is not None and row.password_key_id is not None:
            if key is None:
                raise NoKeyForPasswordError(row.url)
            password = key.open(row.password, row.password_key_id, password_place(tx.tenant_id, row.url))
        indexes.append(PackageIndex(row.url, row.username, password))
    return indexes or [PYPI]


def show_limits(store: Store, caller: Caller) -> Limits:
    """The tenant's limits, each not set the default, for an administrator."""
    require(store, caller, Action.MANAGE_REGISTRY)
    with store.transaction(caller.context) as tx:
        return read_limits(tx)


@dataclass(frozen=True)
class ShownIndex:
    """An index as the Registry page shows it, who added it by name, and the version its form sends back."""

    id: UUID
    url: str
    username: str | None
    has_password: bool
    added_at: datetime
    added_by: str
    row_version: int


@dataclass(frozen=True)
class ShownRegistry:
    """The registry as its page shows it: the indexes in order, the limits in force and the bytes it holds."""

    indexes: tuple[ShownIndex, ...]
    limits: Limits
    limits_version: int
    used_bytes: int


@dataclass(frozen=True)
class _LimitsRow:
    """The limits row: its version, and each limit set, None for the default."""

    row_version: int
    file_bytes: int | None
    quota_bytes: int | None
    publishes_per_hour: int | None


_SHOWN = """
    SELECT id, url, username, password IS NOT NULL AS has_password, created_at AS added_at, created_by AS added_by,
        row_version
    FROM fcon.package_index WHERE tenant_id = %(tenant_id)s ORDER BY position, id
"""
_LIMITS_ROW = """
    SELECT row_version, file_bytes, quota_bytes, publishes_per_hour
    FROM fcon.registry_limit WHERE tenant_id = %(tenant_id)s
"""


def show_registry(store: Store, caller: Caller) -> ShownRegistry:
    """The indexes, never a password, the limits, and the space used, for an administrator."""
    require(store, caller, Action.MANAGE_REGISTRY)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_all(ShownIndex, _SHOWN)
        names = names_of(tx, [index.added_by for index in found])
        row = tx.fetch_one(_LimitsRow, _LIMITS_ROW)
        return ShownRegistry(
            tuple(replace(index, added_by=names[index.added_by]) for index in found),
            read_limits(tx),
            1 if row is None else row.row_version,  # the row is added, at version 1, before its first change
            stored_bytes(tx),
        )


def remove_shown_index(store: Store, caller: Caller, index: UUID, read_version: int) -> None:
    """Takes the index with the id `index` off the list, for an administrator.

    Raises `NotFoundError` when it is not listed, and `ChangedBySomeoneElseError` when it is no
    longer at the version read.
    """
    require(store, caller, Action.MANAGE_REGISTRY)
    with store.transaction(caller.context) as tx:
        tx.delete(PACKAGE_INDEX, {"id": index}, read_version)


def set_limits(store: Store, caller: Caller, change: LimitsChange, read_version: int | None = None) -> Limits:
    """Sets the limits `change` gives, the others kept, for an administrator; gives the limits now.

    A limit that is so already changes nothing. Raises `LimitNotAllowedError` for a limit not above
    zero, and `ChangedBySomeoneElseError` when the limits are no longer at the version read.
    """
    require(store, caller, Action.MANAGE_REGISTRY)
    change.check()
    with store.transaction(caller.context) as tx:
        tx.insert_if_absent(REGISTRY_LIMIT, {})
        [row] = tx.fetch_all(_LimitsRow, _LIMITS_ROW + " FOR UPDATE")
        values = {limit: value for limit, value in change.values().items() if value != vars(row)[limit]}
        if values and read_version not in (None, row.row_version):
            raise ChangedBySomeoneElseError
        if values:
            tx.update(REGISTRY_LIMIT, {}, values, row.row_version)
        return read_limits(tx)
