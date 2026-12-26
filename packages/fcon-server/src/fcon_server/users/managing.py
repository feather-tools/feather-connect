"""Managing users (design points 2 and 10): the list, disabling, enabling, a new role, a person's grants, a password reset.

For `fcon users` and the dashboard's Users pages. Each change is a store write, so it is audited;
disabling ends every session of the user at once, and so does a reset of a lost password (the owner,
25-Dec-2026, dashboard-pages design decision 14). The password a reset gives works for one sign-in,
as a new user's does; their API tokens stay, and the audit record never holds the password. A person's grants, to decide holds and to see
personal data, are given and taken here and nowhere else (dashboard-pages, design decision 10); a
session reads them with each request, so taking one ends nothing else.

A page's form names the version of the user it read: what was asked for already writes nothing, and
a change someone else made since refuses it (dashboard-pages, design decision 8).

Always an administrator (R10.13): the last active administrator is never
disabled or demoted. The check runs in the same transaction as the change,
on rows locked in the tenant in id order (convention 13): the user changed
and every active administrator. Of two administrators demoting each other at
once, the second waits for the first, then sees its change and is refused.
A refusal is audited as `refused` (decision 3).
"""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import LiteralString
from uuid import UUID

from fcon_server.store.clock import Clock
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.tables import USER
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import ACTIVE, WeakPasswordError
from fcon_server.users.names import names_of
from fcon_server.users.passwords import hash_password
from fcon_server.users.rights import Action, Caller, Role, require, role_kept
from fcon_server.users.rules import normal_name, password_problem
from fcon_server.users.sessions import end_sessions

DISABLED = "disabled"
PAGE = 25  # users a page shows


@dataclass(frozen=True)
class ListedUser:
    """One user as the list shows them: their role, state and grants, who added them, when they were last seen.

    `added_by` is by name on a page, and `row_version` what its forms send back.
    """

    name: str
    display_name: str | None
    role: Role
    state: str
    may_decide_holds: bool
    may_see_personal_data: bool
    added_at: datetime
    added_by: str
    last_seen_at: datetime | None
    row_version: int


class NoSuchUserError(Exception):
    """No user of the tenant has this name."""

    def __init__(self, name: str) -> None:
        super().__init__(f"no user is named {name!r}")
        self.name = name


class LastAdministratorError(Exception):
    """The change would leave the tenant with no active administrator."""

    def __init__(self, name: str) -> None:
        super().__init__(only_administrator(name))
        self.name = name


def only_administrator(name: str) -> str:
    """The reason given for refusing to disable or demote `name`, the only active administrator."""
    return f"{name} is the only administrator; make another one first."


@dataclass(frozen=True)
class _Listed:
    """One user as the list's query reads them, the role as text."""

    name: str
    display_name: str | None
    role: str
    state: str
    may_decide_holds: bool
    may_see_personal_data: bool
    added_at: datetime
    added_by: str
    last_seen_at: datetime | None
    row_version: int

    def shown(self) -> ListedUser:
        """The user as the list shows them."""
        return ListedUser(
            self.name,
            self.display_name,
            role_kept(self.role),
            self.state,
            self.may_decide_holds,
            self.may_see_personal_data,
            self.added_at,
            self.added_by,
            self.last_seen_at,
            self.row_version,
        )


_USERS: LiteralString = """
    SELECT u.name, u.display_name, u.role, u.state, u.is_hold_approver AS may_decide_holds,
        u.is_personal_data_reader AS may_see_personal_data, u.created_at AS added_at, u.created_by AS added_by,
        (SELECT max(s.last_seen_at) FROM fcon.session s WHERE s.tenant_id = %(tenant_id)s AND s.user_id = u.id)
            AS last_seen_at,
        u.row_version
    FROM fcon.user u WHERE u.tenant_id = %(tenant_id)s
"""
_LIST = _USERS + ' ORDER BY u.name COLLATE "und-x-icu"'
_PAGE_AFTER = (
    _USERS
    + """
        AND (%(after)s::text IS NULL OR u.name COLLATE "und-x-icu" > %(after)s)
    ORDER BY u.name COLLATE "und-x-icu" LIMIT %(limit)s
"""
)
_NAMED = _USERS + " AND u.name = %(name)s"


def list_users(store: Store, caller: Caller) -> list[ListedUser]:
    """The tenant's users, sorted by name for people; for an administrator only."""
    require(store, caller, Action.MANAGE_USERS)
    with store.transaction(caller.context) as tx:
        return [row.shown() for row in tx.fetch_all(_Listed, _LIST)]


@dataclass(frozen=True)
class UsersPage:
    """A page of the users by name, and the name the next page starts after; None when there is none."""

    users: tuple[ListedUser, ...]
    next_after: str | None


def users_page(store: Store, caller: Caller, after: str | None = None) -> UsersPage:
    """The page of users by name after the name `after` (else the first); for an administrator only."""
    require(store, caller, Action.MANAGE_USERS)
    with store.transaction(caller.context) as tx:
        found = [row.shown() for row in tx.fetch_all(_Listed, _PAGE_AFTER, {"after": after, "limit": PAGE + 1})]
    shown = tuple(found[:PAGE])
    return UsersPage(shown, shown[-1].name if len(found) > PAGE else None)


def show_user(store: Store, caller: Caller, name: str) -> ListedUser:
    """The user `name`, who added them by name; for an administrator only. Raises `NoSuchUserError`."""
    require(store, caller, Action.MANAGE_USERS)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_one(_Listed, _NAMED, {"name": normal_name(name)})
        if found is None:
            raise NoSuchUserError(normal_name(name))
        return replace(found.shown(), added_by=names_of(tx, [found.added_by])[found.added_by])


@dataclass(frozen=True)
class _Locked:
    """A user row locked for a change: the user changed, or an active administrator."""

    id: UUID
    name: str
    role: str
    state: str
    is_hold_approver: bool
    is_personal_data_reader: bool
    row_version: int

    @property
    def is_active_administrator(self) -> bool:
        """Whether the user is an administrator and active."""
        return self.role == Role.ADMINISTRATOR and self.state == ACTIVE


# The user changed, and every active administrator: locked in id order.
_LOCK = """
    SELECT id, name, role, state, is_hold_approver, is_personal_data_reader, row_version FROM fcon.user
    WHERE tenant_id = %(tenant_id)s
        AND (name = %(name)s OR (role = 'administrator' AND state = 'active'))
    ORDER BY id
    FOR UPDATE
"""


@dataclass(frozen=True)
class _Change:
    """What is asked of a user, each None left as it is; `read_version` is the user's as a page read it."""

    role: Role | None = None
    state: str | None = None
    may_decide_holds: bool | None = None
    may_see_personal_data: bool | None = None
    read_version: int | None = None

    def values(self, user: _Locked) -> dict[str, object]:
        """The columns that change from what they are, none when the user is so already."""
        asked: dict[str, object | None] = {
            "role": None if self.role is None else self.role.value,
            "state": self.state,
            "is_hold_approver": self.may_decide_holds,
            "is_personal_data_reader": self.may_see_personal_data,
        }
        return {column: value for column, value in asked.items() if value is not None and value != vars(user)[column]}


def _change(store: Store, caller: Caller, typed_name: str, asked: _Change, clock: Clock | None = None) -> bool:
    """Makes the change of the user for an administrator; False when they were so already.

    With a clock, every session of the user ends too. Raises `NoSuchUserError` for a name no user
    has, `ChangedBySomeoneElseError` for one no longer at the version read, and
    `LastAdministratorError`, after auditing the refusal, when the change would leave the tenant
    with no active administrator.
    """
    require(store, caller, Action.MANAGE_USERS)
    name = normal_name(typed_name)
    with store.transaction(caller.context) as tx:
        locked = tx.fetch_all(_Locked, _LOCK, {"name": name})
        target = next((row for row in locked if row.name == name), None)
        if target is None:
            raise NoSuchUserError(name)
        values = asked.values(target)
        if not values:
            return False
        if asked.read_version not in (None, target.row_version):
            raise ChangedBySomeoneElseError
        refused = _leaves_no_administrator(locked, target, values)
        if refused:
            tx.refuse(USER, str(target.id), only_administrator(name))
        else:
            tx.update(USER, {"id": target.id}, values, target.row_version)
            if clock is not None:
                end_sessions(tx, target.id, clock.now())
    if refused:
        raise LastAdministratorError(name)
    return True


def _leaves_no_administrator(locked: list[_Locked], target: _Locked, values: dict[str, object]) -> bool:
    """Whether the change takes the last active administrator away."""
    after = replace(target, role=str(values.get("role", target.role)), state=str(values.get("state", target.state)))
    others = [row for row in locked if row.id != target.id and row.is_active_administrator]
    return target.is_active_administrator and not after.is_active_administrator and not others


def disable_user(store: Store, clock: Clock, caller: Caller, name: str, read_version: int | None = None) -> bool:
    """True once disabled, with every session ended; False when it was already."""
    return _change(store, caller, name, _Change(state=DISABLED, read_version=read_version), clock)


def enable_user(store: Store, caller: Caller, name: str, read_version: int | None = None) -> bool:
    """Lets a disabled user sign in again; False when they were active already."""
    return _change(store, caller, name, _Change(state=ACTIVE, read_version=read_version))


def set_role(store: Store, caller: Caller, name: str, role: Role, read_version: int | None = None) -> bool:
    """Gives the user a new role; False when they had it already."""
    return _change(store, caller, name, _Change(role=role, read_version=read_version))


@dataclass(frozen=True)
class Grants:
    """The rights a person has besides their role, each None left as it is: to decide holds, and to see personal data."""

    may_decide_holds: bool | None = None
    may_see_personal_data: bool | None = None


def set_grants(store: Store, caller: Caller, name: str, grants: Grants, read_version: int | None = None) -> bool:
    """Gives the user the rights `grants` says, or takes them back; False when they were so already."""
    return _change(store, caller, name, _Change(**vars(grants), read_version=read_version))


def reset_password(  # noqa: PLR0913  # the store, the clock, who asks, whose, the password and the version read
    store: Store, clock: Clock, caller: Caller, name: str, password: str, read_version: int | None = None
) -> None:
    """Gives the user `password` for one sign-in, after which they choose their own, and ends every session of theirs.

    For an administrator. Raises `WeakPasswordError` for a password that breaks a rule, `NoSuchUserError`
    for a name no user has, and `ChangedBySomeoneElseError` for a user no longer at the version read.
    """
    require(store, caller, Action.MANAGE_USERS)
    typed = normal_name(name)
    if (problem := password_problem(password, typed)) is not None:
        raise WeakPasswordError(problem)
    password_hash = hash_password(password)  # before the transaction: it takes a while
    with store.transaction(caller.context) as tx:
        target = next((row for row in tx.fetch_all(_Locked, _LOCK, {"name": typed}) if row.name == typed), None)
        if target is None:
            raise NoSuchUserError(typed)
        if read_version not in (None, target.row_version):
            raise ChangedBySomeoneElseError
        values = {"password_hash": password_hash, "must_choose_password": True}
        tx.update(USER, {"id": target.id}, values, target.row_version)
        end_sessions(tx, target.id, clock.now())
