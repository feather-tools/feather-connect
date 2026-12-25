"""An administrator's package indexes and limits (package-registry, design decision 6).

On the server's machine, as `fcon users` and `fcon tokens`: indexes are added, removed and listed
in order, a password sealed under FCON_ENCRYPTION_KEY and only ever shown as set; the limits are
shown and set. Every change is audited, never with a password. With no index listed, PyPI.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import cast

import psycopg
import pytest

from fcon_server.connections.sealing import CannotOpenError, EncryptionKey, new_key_text
from fcon_server.registry.administration import (
    IndexAddressNotAllowedError,
    IndexListedAlreadyError,
    LimitNotAllowedError,
    LimitsChange,
    ListedIndex,
    NewIndex,
    NoKeyForPasswordError,
    NoSuchIndexError,
    add_index,
    index_address,
    indexes_to_ask,
    list_indexes,
    remove_index,
    remove_shown_index,
    set_limits,
    show_limits,
    show_registry,
)
from fcon_server.registry.indexes import PYPI, PackageIndex
from fcon_server.registry.limits import DEFAULTS, Limits
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import STORED_FILE
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role

KEY = EncryptionKey(new_key_text())
TEAM = "https://packages.example.com/simple/"


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("https://packages.example.com/simple/", "https://packages.example.com/simple/"),
        ("https://packages.example.com/simple", "https://packages.example.com/simple/"),
        ("http://127.0.0.1:9000/simple/", "http://127.0.0.1:9000/simple/"),
    ],
    ids=["https", "no-slash", "loopback"],
)
def test_an_index_is_kept_by_its_address_ending_in_a_slash(given: str, kept: str):
    assert index_address(given) == kept


@pytest.mark.parametrize(
    "url",
    [
        "http://packages.example.com/simple/",
        "https://ci:hunter2@packages.example.com/simple/",
        "https://packages.example.com/simple/?page=1",
        "https://packages.example.com/simple/#top",
        "https:///simple/",
        "https://packages.example.com/sim ple/",
        "https://packages.example.com/" + "x" * 2000,
    ],
    ids=["plain-http", "password-in-it", "query", "fragment", "no-host", "space", "too-long"],
)
def test_an_index_address_that_is_not_plain_https_is_refused(url: str):
    with pytest.raises(IndexAddressNotAllowedError):
        index_address(url)


def test_a_refused_address_never_shows_a_password_in_it():
    with pytest.raises(IndexAddressNotAllowedError) as refused:
        index_address("https://ci:hunter2@packages.example.com/simple/")

    assert "hunter2" not in str(refused.value)


@pytest.mark.parametrize(
    "change",
    [LimitsChange(file_bytes=0), LimitsChange(quota_bytes=-1), LimitsChange(publishes_per_hour=0)],
    ids=["file", "quota", "rate"],
)
def test_a_limit_is_a_whole_number_above_zero(change: LimitsChange):
    with pytest.raises(LimitNotAllowedError):
        change.check()


def test_a_new_index_never_shows_its_password_in_its_repr():
    assert "hunter2" not in repr(NewIndex(TEAM, "ci", "hunter2"))


def administrator(context: Context) -> Caller:
    return Caller(replace(context, actor="system:fcon-registry"), Role.ADMINISTRATOR)


type Row = dict[str, object] | None


def audited(database_url: str, context: Context, table: str) -> list[tuple[str, Row, Row]]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT action, before, after FROM fcon.audit WHERE tenant_id = %s AND table_name = %s ORDER BY created_at",
            [context.tenant_id, table],
        ).fetchall()
    return cast(list[tuple[str, Row, Row]], rows)


@pytest.mark.database
def test_a_listed_index_shows_its_password_only_as_set(store: Store, tenant: Context):
    add_index(store, administrator(tenant), NewIndex(TEAM, "ci", "hunter2"), KEY)

    [listed] = list_indexes(store, administrator(tenant))

    assert (listed, listed.has_password) == (ListedIndex(TEAM, "ci", has_password=True), True)


@pytest.mark.database
def test_indexes_are_listed_in_the_order_they_were_added(store: Store, tenant: Context):
    add_index(store, administrator(tenant), NewIndex(TEAM), KEY)
    add_index(store, administrator(tenant), NewIndex(PYPI.url), None)

    listed = list_indexes(store, administrator(tenant))

    assert [each.url for each in listed] == [TEAM, PYPI.url]


@pytest.mark.database
def test_an_index_is_listed_once(store: Store, tenant: Context):
    add_index(store, administrator(tenant), NewIndex(TEAM), None)

    with pytest.raises(IndexListedAlreadyError):
        add_index(store, administrator(tenant), NewIndex(TEAM.rstrip("/")), None)


@pytest.mark.database
def test_a_password_without_a_key_to_seal_it_is_refused(store: Store, tenant: Context):
    with pytest.raises(NoKeyForPasswordError):
        add_index(store, administrator(tenant), NewIndex(TEAM, "ci", "hunter2"), None)


@pytest.mark.database
def test_adding_an_index_is_audited_without_its_password(store: Store, tenant: Context, database_url: str):
    add_index(store, administrator(tenant), NewIndex(TEAM, "ci", "hunter2"), KEY)

    [(action, _, after)] = audited(database_url, tenant, "fcon.package_index")
    assert after is not None and (action, after["url"], after["password"]) == ("insert", TEAM, "(secret changed)")


@pytest.mark.database
def test_a_removed_index_is_no_longer_listed(store: Store, tenant: Context):
    add_index(store, administrator(tenant), NewIndex(TEAM), None)

    remove_index(store, administrator(tenant), TEAM)

    assert list_indexes(store, administrator(tenant)) == []


@pytest.mark.database
def test_removing_an_index_is_audited_without_its_password(store: Store, tenant: Context, database_url: str):
    add_index(store, administrator(tenant), NewIndex(TEAM, "ci", "hunter2"), KEY)

    remove_index(store, administrator(tenant), TEAM)

    [_, (action, before, after)] = audited(database_url, tenant, "fcon.package_index")
    assert before is not None and (action, before["password"], after) == ("delete", "(secret changed)", None)


@pytest.mark.database
def test_removing_an_index_no_one_listed_is_refused(store: Store, tenant: Context):
    with pytest.raises(NoSuchIndexError):
        remove_index(store, administrator(tenant), TEAM)


@pytest.mark.database
def test_removing_an_address_with_a_password_in_it_is_refused_never_showing_it(store: Store, tenant: Context):
    with pytest.raises(IndexAddressNotAllowedError) as refused:
        remove_index(store, administrator(tenant), "https://ci:hunter2@packages.example.com/simple/")

    assert "hunter2" not in str(refused.value)


@pytest.mark.database
def test_with_no_index_listed_pypi_is_asked(store: Store, tenant: Context):
    with store.transaction(tenant) as tx:
        assert indexes_to_ask(tx, None) == [PYPI]


@pytest.mark.database
def test_the_indexes_to_ask_carry_their_opened_password(store: Store, tenant: Context):
    add_index(store, administrator(tenant), NewIndex(TEAM, "ci", "hunter2"), KEY)

    with store.transaction(tenant) as tx:
        assert indexes_to_ask(tx, KEY) == [PackageIndex(TEAM, "ci", "hunter2")]


@pytest.mark.database
def test_a_password_that_cannot_be_opened_is_refused(store: Store, tenant: Context):
    add_index(store, administrator(tenant), NewIndex(TEAM, "ci", "hunter2"), KEY)

    with store.transaction(tenant) as tx, pytest.raises(CannotOpenError):
        indexes_to_ask(tx, EncryptionKey(new_key_text()))


@pytest.mark.database
def test_a_password_with_no_key_to_open_it_is_refused(store: Store, tenant: Context):
    add_index(store, administrator(tenant), NewIndex(TEAM, "ci", "hunter2"), KEY)

    with store.transaction(tenant) as tx, pytest.raises(NoKeyForPasswordError):
        indexes_to_ask(tx, None)


@pytest.mark.database
def test_another_tenants_indexes_are_not_its_own(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    add_index(store, administrator(tenant), NewIndex(TEAM), None)

    assert list_indexes(store, administrator(new_tenant())) == []


@pytest.mark.database
def test_only_an_administrator_manages_the_indexes(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        add_index(store, Caller(tenant, Role.DEVELOPER), NewIndex(TEAM), None)


@pytest.mark.database
def test_the_limits_shown_are_the_defaults_until_set(store: Store, tenant: Context):
    assert show_limits(store, administrator(tenant)) == DEFAULTS


@pytest.mark.database
def test_a_limit_set_is_shown_with_the_others_unchanged(store: Store, tenant: Context):
    set_limits(store, administrator(tenant), LimitsChange(quota_bytes=20_000_000_000))

    shown = set_limits(store, administrator(tenant), LimitsChange(publishes_per_hour=40))

    assert shown == Limits(file_bytes=DEFAULTS.file_bytes, quota_bytes=20_000_000_000, publishes_per_hour=40)


@pytest.mark.database
def test_setting_no_limit_changes_none(store: Store, tenant: Context):
    assert set_limits(store, administrator(tenant), LimitsChange()) == DEFAULTS


@pytest.mark.database
def test_setting_a_limit_is_audited(store: Store, tenant: Context, database_url: str):
    set_limits(store, administrator(tenant), LimitsChange(file_bytes=1_000_000))

    actions = [action for action, _, _ in audited(database_url, tenant, "fcon.registry_limit")]
    assert actions == ["insert", "update"]


@pytest.mark.database
def test_only_an_administrator_sets_the_limits(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        set_limits(store, Caller(tenant, Role.OPERATOR), LimitsChange(file_bytes=1))


# -- as the dashboard's page shows and changes them (dashboard-pages, design decision 8) ----------


@pytest.mark.database
def test_the_registry_shows_its_indexes_limits_and_space_used(store: Store, tenant: Context):
    admin = administrator(tenant)
    add_index(store, admin, NewIndex(TEAM, "ci", "hunter2"), KEY)
    with store.transaction(tenant) as tx:
        tx.insert(STORED_FILE, {"sha256": "a" * 64, "size": 1234, "is_complete": True})

    shown = show_registry(store, admin)

    [index] = shown.indexes
    assert (index.url, index.username, index.has_password, index.added_by) == (TEAM, "ci", True, admin.context.actor)
    assert (shown.limits, shown.used_bytes) == (DEFAULTS, 1234)


@pytest.mark.database
def test_an_index_shown_is_removed(store: Store, tenant: Context):
    admin = administrator(tenant)
    add_index(store, admin, NewIndex(TEAM), KEY)
    [index] = show_registry(store, admin).indexes

    remove_shown_index(store, admin, index.id, index.row_version)

    assert show_registry(store, admin).indexes == ()


@pytest.mark.database
def test_an_index_of_another_tenant_is_not_found(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    add_index(store, administrator(tenant), NewIndex(TEAM), KEY)
    [index] = show_registry(store, administrator(tenant)).indexes

    with pytest.raises(NotFoundError):
        remove_shown_index(store, administrator(new_tenant()), index.id, index.row_version)


@pytest.mark.database
def test_a_limit_changed_since_it_was_read_is_kept(store: Store, tenant: Context):
    admin = administrator(tenant)
    read = show_registry(store, admin).limits_version
    set_limits(store, admin, LimitsChange(quota_bytes=20_000_000_000), read)

    with pytest.raises(ChangedBySomeoneElseError):
        set_limits(store, admin, LimitsChange(quota_bytes=30_000_000_000), read)

    assert show_limits(store, admin).quota_bytes == 20_000_000_000


@pytest.mark.database
def test_a_limit_that_is_so_already_changes_nothing(store: Store, tenant: Context, database_url: str):
    admin = administrator(tenant)
    set_limits(store, admin, LimitsChange(quota_bytes=20_000_000_000), 1)
    before = audited(database_url, tenant, "fcon.registry_limit")

    set_limits(store, admin, LimitsChange(quota_bytes=20_000_000_000), 1)

    assert audited(database_url, tenant, "fcon.registry_limit") == before


@pytest.mark.database
@pytest.mark.parametrize("act", ["show", "remove"])
def test_only_an_administrator_sees_the_registrys_page(store: Store, tenant: Context, act: str):
    developer = Caller(tenant, Role.DEVELOPER)
    with pytest.raises(NotAllowedError):
        if act == "show":
            show_registry(store, developer)
        else:
            remove_shown_index(store, developer, new_id(), 1)
