"""The audit log as the page reads it (dashboard-pages, design decision 5; spec: The audit log on a page).

Newest first, 25 a page, narrowed by who, action, kind and item, for an administrator; the records
that only note a use left out; one record field by field, never with a secret.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.operator_settings import clear_setting, set_setting
from fcon_server.catalog.recording import record
from fcon_server.connections.sealing import EncryptionKey, new_key_text
from fcon_server.registry.administration import LimitsChange, NewIndex, add_index, remove_index, set_limits
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import BUDGET, RECORD_STATE, USER
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.audit_log import (
    ACTIONS,
    EVERYONE,
    LONGEST_VALUE,
    PAGE,
    SYSTEM,
    AuditFilter,
    AuditLine,
    audit_page,
    audit_record,
)
from fcon_server.users.managing import LastAdministratorError, disable_user, set_role
from fcon_server.users.rights import Caller, NotAllowedError, Role
from fcon_server.users.sessions import Attempt, sign_in
from fcon_server.users.tokens import NewToken, make_token, token_caller

pytestmark = pytest.mark.database

NOW = datetime.now(UTC).replace(microsecond=0)
PASSWORD = "blue-harbour-lamp"
INDEX = "https://packages.example.com/simple/"
PEOPLE_S = AuditFilter()  # what the page opens with: people and tokens


@dataclass(frozen=True)
class Office:
    """A tenant with its administrator "ann", as herself and as the command line."""

    store: Store
    clock: FixedClock
    ann: Caller
    command: Caller

    def lines(self, narrowed: AuditFilter = PEOPLE_S) -> list[AuditLine]:
        """The first page of the audit log so narrowed."""
        return list(audit_page(self.store, self.ann, narrowed).lines)

    def said(self, narrowed: AuditFilter = PEOPLE_S) -> list[tuple[str, str, str]]:
        """Who did what to which item, newest first."""
        return [(line.who, line.did, line.item) for line in self.lines(narrowed)]


@pytest.fixture
def office(store_source: ConnectionSource, tenant: Context) -> Office:
    clock = FixedClock(NOW)
    store = Store(store_source, clock, new_id)
    command = Caller(replace(tenant, actor="system:cli"), Role.ADMINISTRATOR)
    added = add_user(store, command, NewUser("ann", PASSWORD))
    ann = Caller(replace(tenant, actor=f"user:{added.id}"), Role.ADMINISTRATOR)
    return Office(store, clock, ann, command)


@pytest.fixture
def ben(office: Office) -> UUID:
    return add_user(office.store, office.ann, NewUser("ben", PASSWORD, Role.VIEWER)).id


@pytest.fixture
def daily(office: Office) -> str:
    """A flow in the catalog, recorded by the system."""
    data = {
        "package": "shop",
        "version": "1.0",
        "flows": [{"name": "shop.daily", "settings": {"schedule": "every 15m"}}],
    }
    record(office.store, office.command, read_definitions(data))
    return "shop.daily"


# -- who did what to which item ---------------------------------------------


@pytest.mark.usefixtures("ben")
def test_what_people_did_is_listed_newest_first(office: Office):
    set_role(office.store, office.ann, "ben", Role.OPERATOR)

    assert office.said() == [("ann", "changed", "user ben"), ("ann", "added", "user ben")]


@pytest.mark.usefixtures("ben")
def test_the_system_and_everyone_are_a_choice_away(office: Office):
    set_limits(office.store, office.command, LimitsChange(quota_bytes=1_000))

    system = [("system:cli", "changed", "registry limits"), ("system:cli", "added", "registry limits")]
    assert office.said(AuditFilter(by=SYSTEM))[:2] == system
    assert office.said(AuditFilter(by=EVERYONE))[:3] == [*system, ("ann", "added", "user ben")]


@pytest.mark.usefixtures("ben")
def test_the_log_is_narrowed_to_one_name(office: Office):
    made = make_token(office.store, office.ann, NewToken("ci", "ann", Role.OPERATOR))
    token = token_caller(office.store, office.ann.context, made.token)
    assert token is not None
    with office.store.transaction(token.context) as tx:
        tx.refuse(BUDGET, "x", "Not today.")

    assert office.said(AuditFilter(name=" Ben ")) == []
    assert [line.who for line in office.lines(AuditFilter(name="ann"))] == ["ann", "ann"]
    assert [line.who for line in office.lines(AuditFilter(name="ci"))] == ["token ci"]
    assert {line.who for line in office.lines(AuditFilter(name="system:cli"))} == {"system:cli"}
    assert office.lines(AuditFilter(name="nobody")) == []


@pytest.mark.usefixtures("daily")
def test_what_a_package_declares_is_named_by_its_entry_and_its_version(office: Office):
    items = {item for _, _, item in office.said(AuditFilter(by=SYSTEM))}

    assert {"flow shop.daily", "definition of flow shop.daily", "package version 1.0 of shop"} <= items


@pytest.mark.usefixtures("ben")
def test_the_log_is_narrowed_to_an_action_and_a_kind(office: Office):
    set_role(office.store, office.ann, "ben", Role.OPERATOR)
    make_token(office.store, office.ann, NewToken("ci", "ben", Role.OPERATOR))

    assert office.said(AuditFilter(action="changed")) == [("ann", "changed", "user ben")]
    assert office.said(AuditFilter(kind="API token")) == [("ann", "added", "API token ci")]
    assert office.said(AuditFilter(action="removed")) == []


def test_every_action_has_a_word():
    assert list(ACTIONS) == ["added", "changed", "removed", "refused"]


def test_a_refusal_says_why(office: Office):
    with pytest.raises(LastAdministratorError):
        disable_user(office.store, office.clock, office.ann, "ann")

    [line] = office.lines(AuditFilter(action="refused"))
    assert (line.who, line.item, line.reason) == (
        "ann",
        "user ann",
        "ann is the only administrator; make another one first.",
    )


def test_a_right_refused_is_listed(office: Office):
    with pytest.raises(NotAllowedError):
        set_role(office.store, replace(office.ann, role=Role.VIEWER), "ann", Role.VIEWER)

    [line] = office.lines(AuditFilter(action="refused"))
    assert line.item == "permission"


# -- by item ------------------------------------------------------------------


@pytest.mark.usefixtures("ben")
def test_an_item_is_found_by_its_name_or_id(office: Office, ben: UUID):
    make_token(office.store, office.ann, NewToken("ci", "ben", Role.OPERATOR))

    by_name, by_id = office.said(AuditFilter(item="ben")), office.said(AuditFilter(item=str(ben)))

    assert by_name == by_id == [("ann", "added", "user ben")]
    assert office.said(AuditFilter(item="ci")) == [("ann", "added", "API token ci")]
    assert office.said(AuditFilter(item="nothing")) == []


def test_a_flow_s_name_finds_its_settings(office: Office, daily: str):
    set_setting(office.store, office.ann, daily, "schedule", "every 30m", protected=False)
    clear_setting(office.store, office.ann, daily, "schedule", protected=False)

    assert office.said(AuditFilter(item=daily)) == [
        ("ann", "changed", "setting schedule of flow shop.daily"),
        ("ann", "added", "setting schedule of flow shop.daily"),
    ]


def test_a_setting_refused_is_found_by_the_flow_s_name(office: Office, daily: str):
    with pytest.raises(Exception, match="reason"):
        set_setting(office.store, office.ann, daily, "schedule", "every 30m", protected=True)

    [line] = office.lines(AuditFilter(item=daily))
    assert (line.did, line.item) == ("refused", "setting shop.daily/schedule")


def test_a_removed_index_is_found_by_its_address(office: Office):
    add_index(office.store, office.ann, NewIndex(INDEX), None)
    remove_index(office.store, office.ann, INDEX)

    assert office.said(AuditFilter(item=INDEX)) == [
        ("ann", "removed", f"package index {INDEX}"),
        ("ann", "added", f"package index {INDEX}"),
    ]


@pytest.mark.usefixtures("ben")
def test_a_kind_without_words_of_its_own_is_named_by_its_table(office: Office):
    with office.store.transaction(office.ann.context) as tx:
        tx.refuse(RECORD_STATE, "x", "Not today.")

    assert office.said(AuditFilter(item="x")) == [("ann", "refused", "record state x")]


# -- what is left out, and paging ----------------------------------------------


def test_a_last_use_alone_is_left_out(office: Office):
    made = make_token(office.store, office.ann, NewToken("ci", "ann", Role.OPERATOR))
    token_caller(office.store, office.ann.context, made.token)

    assert [line.did for line in office.lines(AuditFilter(by=EVERYONE, kind="API token"))] == ["added"]


def test_a_page_leads_to_the_older_one(office: Office):
    for number in range(PAGE + 1):
        add_index(office.store, office.ann, NewIndex(f"https://p{number}.example.com/"), None)

    first = audit_page(office.store, office.ann, AuditFilter())
    second = audit_page(office.store, office.ann, AuditFilter(), first.next_before)

    assert (len(first.lines), len(second.lines), second.next_before) == (PAGE, 1, None)
    assert first.lines[0].item.endswith("p25.example.com/")
    assert second.lines[0].item.endswith("p0.example.com/")


# -- one record ------------------------------------------------------------------


@pytest.mark.usefixtures("ben")
def test_a_change_shows_only_the_fields_that_changed(office: Office):
    set_role(office.store, office.ann, "ben", Role.OPERATOR)
    [changed, _] = office.lines()

    shown = audit_record(office.store, office.ann, changed.id)

    assert shown.line == changed
    assert [(field.name, field.before, field.after) for field in shown.fields] == [("role", "viewer", "operator")]


def test_a_secret_is_never_shown(office: Office):
    add_index(office.store, office.ann, NewIndex(INDEX, "ci", "hunter2-hunter2"), EncryptionKey(new_key_text()))
    add_user(office.store, office.ann, NewUser("cat", PASSWORD))
    [user, index] = [audit_record(office.store, office.ann, line.id) for line in office.lines()]

    assert {field.name: field.after for field in index.fields}["password"] == "(secret changed)"
    assert {field.name: field.after for field in user.fields}["password_hash"] == "(secret changed)"
    assert "hunter2" not in repr(index)


def test_a_new_password_shows_as_a_secret_changed(office: Office, ben: UUID, database_url: str):
    """Both sides read alike, so the field would else look unchanged."""
    with office.store.transaction(office.ann.context) as tx:
        tx.update(USER, {"id": ben}, {"password_hash": "scrypt$other"}, 1)

    shown = audit_record(office.store, office.ann, office.lines()[0].id)

    assert [(field.name, field.before, field.after) for field in shown.fields] == [
        ("password_hash", "(secret changed)", "(secret changed)")
    ]


def test_a_secret_an_old_record_holds_is_still_not_shown(office: Office, database_url: str):
    """The store never writes one; should a record hold one all the same, the page does not print it."""
    record_id = new_id()
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "INSERT INTO fcon.audit (tenant_id, id, created_at, created_by, request_id, table_name, action, row_key, after)"
            " VALUES (%s, %s, %s, 'user:x', 'r', 'fcon.user', 'insert', 'x', '{\"password_hash\": \"scrypt$leaked\"}')",
            [office.ann.context.tenant_id, record_id, NOW],
        )

    assert "leaked" not in repr(audit_record(office.store, office.ann, record_id))


def test_a_groups_digest_is_never_shown(office: Office, database_url: str):
    record_id = new_id()
    verdict = {"why": "4 deletes", "groups": {"ab" * 32: "low"}}
    after = Jsonb({"verdict": verdict, "group_digest": "ab" * 32, "rule": "low"})
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "INSERT INTO fcon.audit (tenant_id, id, created_at, created_by, request_id, table_name, action, row_key, after)"
            " VALUES (%s, %s, %s, 'user:x', 'r', 'fcon.delivery', 'insert', 'x', %s)",
            [office.ann.context.tenant_id, record_id, NOW, after],
        )

    shown = audit_record(office.store, office.ann, record_id)

    assert [(field.name, field.after) for field in shown.fields] == [
        ("rule", "low"),
        ("verdict", '{"why": "4 deletes"}'),
    ]


def test_a_long_value_is_cut(office: Office):
    address = "https://packages.example.com/" + "x" * 1900 + "/"
    add_index(office.store, office.ann, NewIndex(address), None)

    shown = audit_record(office.store, office.ann, office.lines()[0].id)

    url = {field.name: field.after for field in shown.fields}["url"]
    assert url == address[:LONGEST_VALUE] + "…"
    assert len(shown.line.item) < 300


# -- whose it is ------------------------------------------------------------------


def test_another_tenant_s_records_are_not_there(office: Office, new_tenant: Callable[[], Context]):
    add_index(office.store, office.ann, NewIndex(INDEX), None)
    other = Caller(new_tenant(), Role.ADMINISTRATOR)

    assert audit_page(office.store, other, AuditFilter(by=EVERYONE, item=INDEX)).lines == ()
    with pytest.raises(NotFoundError):
        audit_record(office.store, other, office.lines()[0].id)


@pytest.mark.parametrize("act", ["list", "record"])
def test_only_an_administrator_reads_it(office: Office, act: str):
    developer = replace(office.ann, role=Role.DEVELOPER)
    with pytest.raises(NotAllowedError):
        if act == "list":
            audit_page(office.store, developer, AuditFilter())
        else:
            audit_record(office.store, developer, uuid4())


def test_a_sign_in_is_listed_as_the_person_s(office: Office):
    attempt = Attempt(name="ann", password=PASSWORD, address="192.0.2.10", user_agent=None)
    sign_in(office.store, office.clock, replace(office.ann.context, actor="system:anonymous"), attempt)

    said = office.said(AuditFilter(by=EVERYONE, kind="sign-in"))

    assert {item for _, _, item in said} == {"sign-in of ann", "sign-in attempt ann"}
