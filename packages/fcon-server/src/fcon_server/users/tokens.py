"""API tokens (server-commands, design decision 1; ADR 0032): made, listed and revoked, and found for a request.

An administrator makes a token on the server's machine (`fcon tokens`) or on the dashboard's page; a program sends it to the
API as `Authorization: Bearer <token>`. A token is `fcon_` and 43 URL-safe characters (32 random
bytes), shown once; `fcon.api_token` keeps only its SHA-256, a secret column the audit log never
shows. A token has a name unique in its tenant, a role (viewer or operator: never the
administrator's), the right to see personal data or not, and an expiry, 90 days unless told, at
most 365. Making and revoking are store writes, so both are audited.

A token belongs to an active user of its tenant and never acts above it (design decision 1, the
owner's answer A on #57): the API's check (`token_caller`) reads the token and its user together,
fresh on each request, within the request's tenant only. The token acts with the lower of its own
role and the user's role now; it may see personal data only when both it and its user may; a
disabled user's token, or one with no user, is refused like an unknown one.

When a token was last used is kept to the hour: a request writes it when the time kept is older
than that, so a busy token adds at most one audit record an hour (dashboard-pages, design
decision 5). That write never stands in the request's way.

A token may also be made to only publish package versions (package-registry, design decision 7):
its scope is `publish` instead of `all`, it is an operator's or above, for a user who may publish,
and the rights check refuses it every other action.
"""

import contextlib
import hashlib
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import LiteralString
from uuid import UUID

from fcon_server.store.context import Context
from fcon_server.store.errors import AlreadyExistsError, StoreError
from fcon_server.store.tables import API_TOKEN
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import ACTIVE as USER_ACTIVE
from fcon_server.users.managing import NoSuchUserError
from fcon_server.users.rights import RIGHTS, Action, Caller, Role, require, role_kept
from fcon_server.users.rules import normal_name

PREFIX = "fcon_"
RANDOM_BYTES = 32  # 43 URL-safe characters: a 256-bit token can't be guessed (design decision 1)
LONGEST = len(PREFIX) + 43
DAYS = 90  # how long a token lasts unless told (design decision 1)
MOST_DAYS = 365
USED_EVERY = timedelta(hours=1)  # a token's last use is written at most this often
PAGE = 25  # tokens a page shows
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
ACTIVE, REVOKED, EXPIRED = "active", "revoked", "expired"
ALL, PUBLISH = "all", "publish"  # a token's scope: all its role allows, or only publishing


@dataclass(frozen=True)
class NewToken:
    """A token to make: its name, its user, its role, its personal-data grant, how many days it lasts, its grants.

    `may_decide_holds` is the approver grant; `may_only_publish` makes a publishing token.
    """

    name: str
    user: str
    role: Role
    may_see_personal_data: bool = False
    expires_in_days: int = DAYS
    may_decide_holds: bool = False
    may_only_publish: bool = False


@dataclass(frozen=True)
class MadeToken:
    """A token just made: its name, role and expiry, and the token itself, which is shown only this once."""

    name: str
    role: Role
    expires_at: datetime
    token: str = field(repr=False)


@dataclass(frozen=True)
class ListedToken:
    """A token as the list shows it, never the token itself: `user` is None for one made before tokens had users.

    `last_used_at` is to the hour, and None for one never used.
    """

    name: str
    user: str | None
    role: Role
    may_see_personal_data: bool
    expires_at: datetime
    state: str
    may_decide_holds: bool
    may_only_publish: bool
    made_at: datetime
    last_used_at: datetime | None


class TokenNameNotAllowedError(Exception):
    """The name is not 1 to 64 of a-z, 0-9, `.`, `_` and `-`, starting with a letter or digit."""

    def __init__(self, name: str) -> None:
        super().__init__(f"{name!r} cannot name a token")
        self.name = name


class TokenNameTakenError(Exception):
    """Another token of the tenant has the name, revoked or not."""

    def __init__(self, name: str) -> None:
        super().__init__(f"a token is named {name} already")
        self.name = name


class RoleNotAllowedError(Exception):
    """A token never carries the administrator's role: administration stays on the server's machine."""

    def __init__(self) -> None:
        super().__init__("a token is a viewer's or an operator's, never an administrator's")


def _with_article(role: Role) -> str:
    """The role with its article, "an operator" or "a viewer"."""
    return ("an " if role.value[0] in "aeiou" else "a ") + role.value


class PublishingNeedsAnOperatorError(Exception):
    """A token that may only publish needs an operator's role or above, and a user who may publish."""

    def __init__(self, why: str) -> None:
        super().__init__(f"{why}: a token that may only publish needs an operator or above, as publishing does")


class ExpiryOutOfRangeError(Exception):
    """A token lasts from 1 to `MOST_DAYS` days."""

    def __init__(self, days: int) -> None:
        super().__init__(f"a token lasts from 1 to {MOST_DAYS} days, not {days}")
        self.days = days


class UserDisabledError(Exception):
    """The user a token would belong to is disabled: their tokens would be refused anyway."""

    def __init__(self, name: str) -> None:
        super().__init__(f"the user {name} is disabled")
        self.name = name


class NoSuchTokenError(Exception):
    """No token of the tenant has the name."""

    def __init__(self, name: str) -> None:
        super().__init__(f"no token is named {name}")
        self.name = name


def _hash(token: str) -> str:
    """The token's SHA-256, as hex: what the table keeps and the lookup finds."""
    return hashlib.sha256(token.encode()).hexdigest()


def _refuse_new(new: NewToken) -> None:
    """Raises the refusal of a token that cannot be made: its name, its role or its expiry."""
    if not NAME.fullmatch(new.name):
        raise TokenNameNotAllowedError(new.name)
    if new.role is Role.ADMINISTRATOR:
        raise RoleNotAllowedError
    if not 1 <= new.expires_in_days <= MOST_DAYS:
        raise ExpiryOutOfRangeError(new.expires_in_days)
    if new.may_only_publish and new.role.rank < RIGHTS[Action.PUBLISH].rank:
        raise PublishingNeedsAnOperatorError(f"the token {new.name} would be {_with_article(new.role)}'s")


def make_token(store: Store, caller: Caller, new: NewToken) -> MadeToken:
    """Makes a token for an administrator, and gives it, with the token shown only this once.

    Raises `TokenNameNotAllowedError`, `RoleNotAllowedError`, `ExpiryOutOfRangeError`,
    `NoSuchUserError` or `UserDisabledError` for the user, `PublishingNeedsAnOperatorError` for a
    publishing token below an operator or for a user who may not publish, or `TokenNameTakenError`
    when another token of the tenant has the name.
    """
    require(store, caller, Action.MANAGE_TOKENS)
    _refuse_new(new)
    user_name = normal_name(new.user)
    token = PREFIX + secrets.token_urlsafe(RANDOM_BYTES)
    try:
        with store.transaction(caller.context) as tx:
            user = tx.fetch_one(_User, _USER, {"name": user_name})
            if user is None:
                raise NoSuchUserError(user_name)
            if user.state != USER_ACTIVE:
                raise UserDisabledError(user_name)
            user_role = role_kept(user.role)
            if new.may_only_publish and user_role.rank < RIGHTS[Action.PUBLISH].rank:
                raise PublishingNeedsAnOperatorError(f"the user {user_name} is {_with_article(user_role)}")
            expires_at = tx.now() + timedelta(days=new.expires_in_days)
            tx.insert(
                API_TOKEN,
                {
                    "name": new.name,
                    "user_id": user.id,
                    "role": new.role.value,
                    "is_personal_data_allowed": new.may_see_personal_data,
                    "is_hold_approver": new.may_decide_holds,
                    "scope": PUBLISH if new.may_only_publish else ALL,
                    "token_hash": _hash(token),
                    "expires_at": expires_at,
                },
            )
    except AlreadyExistsError:
        raise TokenNameTakenError(new.name) from None
    return MadeToken(new.name, new.role, expires_at, token)


@dataclass(frozen=True)
class _User:
    """The user a new token is to belong to, as `make_token` reads them."""

    id: UUID
    state: str
    role: str


_USER = "SELECT id, state, role FROM fcon.user WHERE tenant_id = %(tenant_id)s AND name = %(name)s"


@dataclass(frozen=True)
class _Token:
    """A token's row as the queries read it, without its hash."""

    id: UUID
    name: str
    role: str
    is_personal_data_allowed: bool
    is_hold_approver: bool
    expires_at: datetime
    revoked_at: datetime | None
    row_version: int
    scope: str

    def state(self, now: datetime) -> str:
        """Revoked, expired at `now`, or active."""
        if self.revoked_at is not None:
            return REVOKED
        return EXPIRED if self.expires_at <= now else ACTIVE


_COLUMNS = (
    "SELECT id, name, role, is_personal_data_allowed, is_hold_approver, expires_at, revoked_at, row_version, scope"
    " FROM fcon.api_token"
)
_BY_NAME = _COLUMNS + " WHERE tenant_id = %(tenant_id)s AND name = %(name)s FOR UPDATE"


@dataclass(frozen=True)
class _Presented:
    """A presented token's row read with its user's: a token with no user is never found."""

    id: UUID
    role: str
    is_personal_data_allowed: bool
    is_hold_approver: bool
    expires_at: datetime
    revoked_at: datetime | None
    user_role: str
    user_state: str
    is_personal_data_reader: bool
    user_is_hold_approver: bool
    scope: str
    last_used_at: datetime | None
    row_version: int

    def caller(self, context: Context, now: datetime) -> Caller | None:
        """The caller the token acts as at `now`: the lower role, both grants and its scope; None unless both are live."""
        if self.revoked_at is not None or self.expires_at <= now or self.user_state != USER_ACTIVE:
            return None
        role = min(role_kept(self.role), role_kept(self.user_role), key=lambda each: each.rank)
        may_see = self.is_personal_data_allowed and self.is_personal_data_reader
        may_decide = self.is_hold_approver and self.user_is_hold_approver
        return Caller(
            replace(context, actor=f"token:{self.id}"),
            role,
            may_see,
            may_decide,
            may_only_publish=self.scope == PUBLISH,
        )


_BY_HASH = """
    SELECT t.id, t.role, t.is_personal_data_allowed, t.is_hold_approver, t.expires_at, t.revoked_at,
        u.role AS user_role, u.state AS user_state, u.is_personal_data_reader,
        u.is_hold_approver AS user_is_hold_approver, t.scope, t.last_used_at, t.row_version
    FROM fcon.api_token t
    JOIN fcon.user u ON u.tenant_id = t.tenant_id AND u.id = t.user_id
    WHERE t.tenant_id = %(tenant_id)s AND u.tenant_id = %(tenant_id)s AND t.token_hash = %(token_hash)s
"""


@dataclass(frozen=True)
class _Listed(_Token):
    """A token's row as the list reads it, with its user's name."""

    user_name: str | None
    created_at: datetime
    last_used_at: datetime | None

    def shown(self, now: datetime) -> ListedToken:
        """The token as the list shows it at `now`."""
        return ListedToken(
            self.name,
            self.user_name,
            role_kept(self.role),
            self.is_personal_data_allowed,
            self.expires_at,
            self.state(now),
            self.is_hold_approver,
            self.scope == PUBLISH,
            self.created_at,
            self.last_used_at,
        )


_TOKENS: LiteralString = """
    SELECT t.id, t.name, t.role, t.is_personal_data_allowed, t.is_hold_approver, t.expires_at, t.revoked_at,
        t.row_version, t.scope, u.name AS user_name, t.created_at, t.last_used_at
    FROM fcon.api_token t
    LEFT JOIN fcon.user u ON u.tenant_id = %(tenant_id)s AND u.id = t.user_id
    WHERE t.tenant_id = %(tenant_id)s
"""
_ALL = _TOKENS + ' ORDER BY t.name COLLATE "und-x-icu"'
_PAGE_AFTER = (
    _TOKENS
    + """
        AND (%(after)s::text IS NULL OR t.name COLLATE "und-x-icu" > %(after)s)
    ORDER BY t.name COLLATE "und-x-icu" LIMIT %(limit)s
"""
)
_ONE = _TOKENS + " AND t.name = %(name)s"


def token_caller(store: Store, context: Context, token: str) -> Caller | None:
    """The caller a live token of the context's tenant acts as, or None for one not valid.

    Not valid: unknown, revoked, expired, with no user, or its user disabled. The caller is the
    context as `token:<id>`, with the lower of the token's and its user's role and both their
    grants, read now. Text that is not a token's form is never looked up.
    """
    if not token.startswith(PREFIX) or len(token) > LONGEST:
        return None
    with store.transaction(context) as tx:
        found = tx.fetch_one(_Presented, _BY_HASH, {"token_hash": _hash(token)})
        now = tx.now()
    caller = None if found is None else found.caller(context, now)
    if found is not None and caller is not None:
        _note_use(store, caller.context, found, now)
    return caller


def _note_use(store: Store, context: Context, token: _Presented, now: datetime) -> None:
    """Writes, as the token, that it was used at `now`, unless the time kept is less than `USED_EVERY` old.

    A write that fails, such as one another request made first, changes nothing for this request.
    """
    if token.last_used_at is not None and now - token.last_used_at < USED_EVERY:
        return
    with contextlib.suppress(StoreError), store.transaction(context) as tx:
        tx.update(API_TOKEN, {"id": token.id}, {"last_used_at": now}, token.row_version)


def revoke_token(store: Store, caller: Caller, name: str) -> bool:
    """Revokes the token `name` for an administrator, at once; False when it was revoked already.

    Raises `NoSuchTokenError` when no token of the tenant has the name.
    """
    require(store, caller, Action.MANAGE_TOKENS)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_one(_Token, _BY_NAME, {"name": name})
        if found is None:
            raise NoSuchTokenError(name)
        if found.revoked_at is not None:
            return False
        tx.update(API_TOKEN, {"id": found.id}, {"revoked_at": tx.now()}, found.row_version)
    return True


def list_tokens(store: Store, caller: Caller) -> list[ListedToken]:
    """The tenant's tokens, sorted by name, each with its state; for an administrator. Never a token or its hash."""
    require(store, caller, Action.MANAGE_TOKENS)
    with store.transaction(caller.context) as tx:
        now = tx.now()
        return [row.shown(now) for row in tx.fetch_all(_Listed, _ALL)]


@dataclass(frozen=True)
class TokensPage:
    """A page of the tokens by name, and the name the next page starts after; None when there is none."""

    tokens: tuple[ListedToken, ...]
    next_after: str | None


def tokens_page(store: Store, caller: Caller, after: str | None = None) -> TokensPage:
    """The page of tokens by name after the name `after` (else the first); for an administrator."""
    require(store, caller, Action.MANAGE_TOKENS)
    with store.transaction(caller.context) as tx:
        now = tx.now()
        found = [row.shown(now) for row in tx.fetch_all(_Listed, _PAGE_AFTER, {"after": after, "limit": PAGE + 1})]
    shown = tuple(found[:PAGE])
    return TokensPage(shown, shown[-1].name if len(found) > PAGE else None)


def show_token(store: Store, caller: Caller, name: str) -> ListedToken:
    """The token `name` as the list shows it; for an administrator. Raises `NoSuchTokenError`."""
    require(store, caller, Action.MANAGE_TOKENS)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_one(_Listed, _ONE, {"name": name})
        if found is None:
            raise NoSuchTokenError(name)
        return found.shown(tx.now())
