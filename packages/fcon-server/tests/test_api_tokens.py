"""API tokens: made, listed and revoked by an administrator, found by the API (server-commands, design decision 1).

A token is `fcon_` and 43 URL-safe characters, shown once; only its SHA-256 is kept. Unknown,
revoked and expired tokens find no caller alike. Every change is a store write, so it is audited.
A token belongs to a user and never acts above it (design decision 1, answer A on #57): each test
starts with the user "build-bot", a developer who may see personal data.
"""

import hashlib
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest

from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.users.managing import NoSuchUserError, disable_user, set_role
from fcon_server.users.rights import Caller, NotAllowedError, Role
from fcon_server.users.tokens import (
    PAGE,
    ExpiryOutOfRangeError,
    NewToken,
    NoSuchTokenError,
    PublishingNeedsAnOperatorError,
    RoleNotAllowedError,
    TokenNameNotAllowedError,
    TokenNameTakenError,
    UserDisabledError,
    list_tokens,
    make_token,
    revoke_token,
    show_token,
    token_caller,
    tokens_page,
)

pytestmark = pytest.mark.database

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
TOKEN_FORM = r"fcon_[A-Za-z0-9_-]{43}"


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def at_now(store_source: ConnectionSource, clock: FixedClock) -> Store:
    """The store on the session's database, on a clock the test moves."""
    return Store(store_source, clock, new_id)


def administrator(context: Context) -> Caller:
    return Caller(replace(context, actor="system:fcon-tokens"), Role.ADMINISTRATOR)


@pytest.fixture(autouse=True)
def build_bot(add_api_user: Callable[..., UUID], tenant: Context) -> UUID:
    """The user "build-bot", a developer who may see personal data, whom the tokens belong to."""
    return add_api_user(administrator(tenant).context, "build-bot")


def rows(database_url: str, query: str, tenant: Context) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(query.encode(), [tenant.tenant_id]).fetchall()


def test_a_token_is_fcon_and_43_url_safe_characters(at_now: Store, tenant: Context):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    assert re.fullmatch(TOKEN_FORM, made.token)


def test_only_the_tokens_sha_256_is_kept(at_now: Store, tenant: Context, database_url: str):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    kept = rows(database_url, "SELECT token_hash FROM fcon.api_token WHERE tenant_id = %s", tenant)

    assert kept == [(hashlib.sha256(made.token.encode()).hexdigest(),)]


def test_a_token_lasts_90_days_unless_told_otherwise(at_now: Store, tenant: Context):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    assert made.expires_at == NOW + timedelta(days=90)


@pytest.mark.parametrize("days", [0, 366], ids=["none", "over-a-year"])
def test_a_token_lasts_from_1_to_365_days(at_now: Store, tenant: Context, days: int):
    with pytest.raises(ExpiryOutOfRangeError):
        make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER, expires_in_days=days))


def test_no_token_has_the_administrators_role(at_now: Store, tenant: Context):
    with pytest.raises(RoleNotAllowedError):
        make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.ADMINISTRATOR))


@pytest.mark.parametrize(
    "name", ["", "CI", "ci token", "x" * 65, "-ci"], ids=["empty", "upper", "space", "long", "dash"]
)
def test_a_token_name_is_lowercase_letters_digits_and_dot_dash_underscore(at_now: Store, tenant: Context, name: str):
    with pytest.raises(TokenNameNotAllowedError):
        make_token(at_now, administrator(tenant), NewToken(name, "build-bot", Role.DEVELOPER))


def test_two_tokens_of_a_tenant_never_share_a_name(at_now: Store, tenant: Context):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    with pytest.raises(TokenNameTakenError):
        make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.VIEWER))


def test_only_an_administrator_makes_tokens(at_now: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        make_token(at_now, Caller(tenant, Role.DEVELOPER), NewToken("ci", "build-bot", Role.VIEWER))


def test_making_a_token_is_audited_without_its_hash(at_now: Store, tenant: Context, database_url: str):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    audited = rows(
        database_url,
        "SELECT action, after ->> 'name', after ->> 'token_hash' FROM fcon.audit"
        " WHERE tenant_id = %s AND table_name = 'fcon.api_token'",
        tenant,
    )

    assert audited == [("insert", "ci", "(secret changed)")]


def test_a_live_token_gives_its_role_and_grant(at_now: Store, tenant: Context):
    made = make_token(
        at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR, may_see_personal_data=True)
    )

    caller = token_caller(at_now, tenant, made.token)

    assert caller is not None and (caller.role, caller.may_see_personal_data) == (Role.OPERATOR, True)


def test_a_tokens_caller_acts_as_the_token(at_now: Store, tenant: Context, database_url: str):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))
    [(token_id,)] = rows(database_url, "SELECT id FROM fcon.api_token WHERE tenant_id = %s", tenant)

    caller = token_caller(at_now, tenant, made.token)

    assert caller is not None and caller.context == replace(tenant, actor=f"token:{token_id}")


def test_an_unknown_token_gives_no_caller(at_now: Store, tenant: Context):
    assert token_caller(at_now, tenant, "fcon_" + "x" * 43) is None


def test_text_that_is_no_token_gives_no_caller(at_now: Store, tenant: Context):
    assert token_caller(at_now, tenant, "Basic abc") is None


def test_another_tenants_token_gives_no_caller(at_now: Store, tenant: Context, new_tenant: Callable[[], Context]):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))

    assert token_caller(at_now, new_tenant(), made.token) is None


def test_an_expired_token_gives_no_caller(at_now: Store, tenant: Context, clock: FixedClock):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR, expires_in_days=1))
    clock.at = NOW + timedelta(days=1)

    assert token_caller(at_now, tenant, made.token) is None


def test_a_revoked_token_gives_no_caller(at_now: Store, tenant: Context):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))

    revoke_token(at_now, administrator(tenant), "ci")

    assert token_caller(at_now, tenant, made.token) is None


def test_revoking_is_audited(at_now: Store, tenant: Context, database_url: str):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))

    revoke_token(at_now, administrator(tenant), "ci")

    audited = rows(
        database_url,
        "SELECT action, after ->> 'name', after ->> 'revoked_at' IS NOT NULL FROM fcon.audit"
        " WHERE tenant_id = %s AND table_name = 'fcon.api_token' AND action = 'update'",
        tenant,
    )
    assert audited == [("update", "ci", True)]


def test_revoking_a_revoked_token_changes_nothing(at_now: Store, tenant: Context):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))
    revoke_token(at_now, administrator(tenant), "ci")

    assert revoke_token(at_now, administrator(tenant), "ci") is False


def test_revoking_a_token_no_one_made_is_refused(at_now: Store, tenant: Context):
    with pytest.raises(NoSuchTokenError):
        revoke_token(at_now, administrator(tenant), "ci")


def test_the_list_shows_each_tokens_state_never_the_token(at_now: Store, tenant: Context, clock: FixedClock):
    make_token(at_now, administrator(tenant), NewToken("old", "build-bot", Role.VIEWER, expires_in_days=1))
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER, may_see_personal_data=True))
    make_token(at_now, administrator(tenant), NewToken("gone", "build-bot", Role.OPERATOR))
    revoke_token(at_now, administrator(tenant), "gone")
    clock.at = NOW + timedelta(days=2)

    listed = list_tokens(at_now, administrator(tenant))

    assert [(each.name, each.role, each.may_see_personal_data, each.state) for each in listed] == [
        ("ci", Role.DEVELOPER, True, "active"),
        ("gone", Role.OPERATOR, False, "revoked"),
        ("old", Role.VIEWER, False, "expired"),
    ]


def test_a_token_belongs_to_its_user(at_now: Store, tenant: Context, database_url: str, build_bot: UUID):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    assert rows(database_url, "SELECT user_id FROM fcon.api_token WHERE tenant_id = %s", tenant) == [(build_bot,)]


def test_a_token_for_a_user_no_one_has_is_refused(at_now: Store, tenant: Context):
    with pytest.raises(NoSuchUserError):
        make_token(at_now, administrator(tenant), NewToken("ci", "nobody", Role.DEVELOPER))


def test_a_token_for_a_disabled_user_is_refused(at_now: Store, tenant: Context, clock: FixedClock):
    disable_user(at_now, clock, administrator(tenant), "build-bot")

    with pytest.raises(UserDisabledError):
        make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))


def test_a_token_only_belongs_to_a_user_of_its_tenant(at_now: Store, tenant: Context, database_url: str):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    with psycopg.connect(database_url) as connection, pytest.raises(psycopg.errors.ForeignKeyViolation):
        connection.execute(b"UPDATE fcon.api_token SET user_id = %s WHERE tenant_id = %s", [uuid4(), tenant.tenant_id])


def test_a_token_whose_user_was_demoted_acts_with_the_users_role(at_now: Store, tenant: Context):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))
    set_role(at_now, administrator(tenant), "build-bot", Role.VIEWER)

    caller = token_caller(at_now, tenant, made.token)

    assert caller is not None and caller.role is Role.VIEWER


def test_a_disabled_users_token_gives_no_caller(at_now: Store, tenant: Context, clock: FixedClock):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))
    disable_user(at_now, clock, administrator(tenant), "build-bot")

    assert token_caller(at_now, tenant, made.token) is None


def test_a_token_without_a_user_gives_no_caller(at_now: Store, tenant: Context, database_url: str):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))
    with psycopg.connect(database_url) as connection:
        connection.execute(b"UPDATE fcon.api_token SET user_id = NULL WHERE tenant_id = %s", [tenant.tenant_id])

    assert token_caller(at_now, tenant, made.token) is None


def test_personal_data_needs_the_users_grant_too(at_now: Store, tenant: Context, add_api_user: Callable[..., UUID]):
    add_api_user(administrator(tenant).context, "no-reader", may_see_personal_data=False)
    new = NewToken("ci", "no-reader", Role.OPERATOR, may_see_personal_data=True)
    made = make_token(at_now, administrator(tenant), new)

    caller = token_caller(at_now, tenant, made.token)

    assert caller is not None and caller.may_see_personal_data is False


def test_the_list_shows_each_tokens_user(at_now: Store, tenant: Context):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    assert [each.user for each in list_tokens(at_now, administrator(tenant))] == ["build-bot"]


def make_approver(database_url: str, tenant: Context, name: str) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.user SET is_hold_approver = true WHERE tenant_id = %s AND name = %s", [tenant.tenant_id, name]
        )


def test_an_approvers_token_of_an_approver_may_decide_holds(at_now: Store, tenant: Context, database_url: str):
    make_approver(database_url, tenant, "build-bot")
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR, may_decide_holds=True))

    caller = token_caller(at_now, tenant, made.token)

    assert caller is not None and caller.may_decide_holds is True


def test_deciding_holds_needs_the_users_grant_too(at_now: Store, tenant: Context):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR, may_decide_holds=True))

    caller = token_caller(at_now, tenant, made.token)

    assert caller is not None and caller.may_decide_holds is False


def test_a_token_made_without_the_grant_decides_no_holds(at_now: Store, tenant: Context, database_url: str):
    make_approver(database_url, tenant, "build-bot")
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))

    caller = token_caller(at_now, tenant, made.token)

    assert caller is not None and caller.may_decide_holds is False


def test_the_list_shows_whether_a_token_may_decide_holds(at_now: Store, tenant: Context):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR, may_decide_holds=True))

    assert [each.may_decide_holds for each in list_tokens(at_now, administrator(tenant))] == [True]


def test_a_token_that_may_only_publish_gives_a_caller_that_may_only_publish(at_now: Store, tenant: Context):
    """package-registry, design decision 7."""
    new = NewToken("ci-publish", "build-bot", Role.OPERATOR, may_only_publish=True)
    made = make_token(at_now, administrator(tenant), new)

    caller = token_caller(at_now, tenant, made.token)

    assert caller is not None and (caller.role, caller.may_only_publish) == (Role.OPERATOR, True)


def test_a_token_made_as_before_may_do_all_its_role_allows(at_now: Store, tenant: Context, database_url: str):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))

    assert rows(database_url, "SELECT scope FROM fcon.api_token WHERE tenant_id = %s", tenant) == [("all",)]


def test_a_publishing_token_is_kept_with_its_scope(at_now: Store, tenant: Context, database_url: str):
    make_token(at_now, administrator(tenant), NewToken("ci-publish", "build-bot", Role.OPERATOR, may_only_publish=True))

    assert rows(database_url, "SELECT scope FROM fcon.api_token WHERE tenant_id = %s", tenant) == [("publish",)]


def test_a_publishing_token_for_a_user_who_may_not_publish_is_refused(at_now: Store, tenant: Context):
    set_role(at_now, administrator(tenant), "build-bot", Role.VIEWER)

    with pytest.raises(PublishingNeedsAnOperatorError, match="build-bot is a viewer"):
        make_token(
            at_now, administrator(tenant), NewToken("ci-publish", "build-bot", Role.OPERATOR, may_only_publish=True)
        )


def test_a_publishing_token_below_an_operator_is_refused(at_now: Store, tenant: Context):
    with pytest.raises(PublishingNeedsAnOperatorError, match="would be a viewer's: "):
        make_token(
            at_now, administrator(tenant), NewToken("ci-publish", "build-bot", Role.VIEWER, may_only_publish=True)
        )


def test_the_list_shows_a_token_that_may_only_publish(at_now: Store, tenant: Context):
    make_token(at_now, administrator(tenant), NewToken("ci-publish", "build-bot", Role.OPERATOR, may_only_publish=True))
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.OPERATOR))

    listed = list_tokens(at_now, administrator(tenant))

    assert [(each.name, each.may_only_publish) for each in listed] == [("ci", False), ("ci-publish", True)]


def test_a_token_shows_who_made_it_when(at_now: Store, tenant: Context):
    make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    shown = show_token(at_now, administrator(tenant), "ci")

    assert (shown.name, shown.user, shown.made_at, shown.last_used_at) == ("ci", "build-bot", NOW, None)


def test_a_token_no_one_made_is_not_shown(at_now: Store, tenant: Context):
    with pytest.raises(NoSuchTokenError):
        show_token(at_now, administrator(tenant), "ci")


def test_a_page_of_tokens_leads_to_the_next(at_now: Store, tenant: Context):
    for number in range(PAGE + 1):
        make_token(at_now, administrator(tenant), NewToken(f"ci-{number:02}", "build-bot", Role.VIEWER))

    first = tokens_page(at_now, administrator(tenant))
    second = tokens_page(at_now, administrator(tenant), first.next_after)

    assert (len(first.tokens), first.tokens[0].name, first.next_after) == (PAGE, "ci-00", "ci-24")
    assert ([token.name for token in second.tokens], second.next_after) == (["ci-25"], None)


def showing_ci(store: Store, caller: Caller) -> object:
    return show_token(store, caller, "ci")


@pytest.mark.parametrize("read", [tokens_page, showing_ci])
def test_only_an_administrator_sees_the_tokens(at_now: Store, tenant: Context, read: Callable[..., object]):
    with pytest.raises(NotAllowedError):
        read(at_now, Caller(tenant, Role.DEVELOPER))


# -- when a token was last used (dashboard-pages, design decision 5) ----------


def uses(database_url: str, tenant: Context) -> list[tuple[object, ...]]:
    """The audit records of the tokens' changes, by who made them."""
    return rows(
        database_url,
        "SELECT created_by, after ->> 'last_used_at' IS NOT NULL FROM fcon.audit"
        " WHERE tenant_id = %s AND table_name = 'fcon.api_token' AND action = 'update' ORDER BY id",
        tenant,
    )


def test_a_tokens_use_is_kept(at_now: Store, tenant: Context, database_url: str):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))

    caller = token_caller(at_now, tenant, made.token)

    assert caller is not None
    assert show_token(at_now, administrator(tenant), "ci").last_used_at == NOW
    assert uses(database_url, tenant) == [(caller.context.actor, True)]


def test_a_tokens_use_is_written_at_most_once_an_hour(
    at_now: Store, tenant: Context, database_url: str, clock: FixedClock
):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))
    for minutes in (0, 30, 59, 60, 61):
        clock.at = NOW + timedelta(minutes=minutes)
        token_caller(at_now, tenant, made.token)

    assert show_token(at_now, administrator(tenant), "ci").last_used_at == NOW + timedelta(minutes=60)
    assert len(uses(database_url, tenant)) == 2


def test_a_token_that_finds_no_caller_has_no_use_kept(at_now: Store, tenant: Context, database_url: str):
    made = make_token(at_now, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))
    revoke_token(at_now, administrator(tenant), "ci")

    assert token_caller(at_now, tenant, made.token) is None
    assert show_token(at_now, administrator(tenant), "ci").last_used_at is None


class ClockOfABusyToken(FixedClock):
    """A clock whose first look is when another request changes the token's row."""

    database_url: str | None = None

    def now(self) -> datetime:
        """The time, once the row has changed."""
        if self.database_url is not None:
            with psycopg.connect(self.database_url) as connection:
                connection.execute("UPDATE fcon.api_token SET row_version = row_version + 1")
            self.database_url = None
        return super().now()


def test_a_use_another_request_wrote_first_does_not_fail_the_request(
    store_source: ConnectionSource, tenant: Context, database_url: str
):
    """Between the look-up and the write the row changed: this request goes on as the token all the same."""
    busy = ClockOfABusyToken(NOW)
    store = Store(store_source, busy, new_id)
    made = make_token(store, administrator(tenant), NewToken("ci", "build-bot", Role.DEVELOPER))
    busy.database_url = database_url

    caller = token_caller(store, tenant, made.token)

    assert caller is not None and caller.role == Role.DEVELOPER
    assert show_token(store, administrator(tenant), "ci").last_used_at is None
