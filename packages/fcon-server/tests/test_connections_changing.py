"""Changing a connection's values (connection-secrets decisions 2 to 5 and 9; spec: connections).

An operator sets and clears a setting and sets a secret, always with a reason; a value of the
wrong kind, an unknown name, a short secret, a missing key or a stale read is refused, and every
change and refusal is audited and logged once, never with a secret's value. A test's outcome is
recorded.
"""

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from connections_kit import (
    API_KEY,
    AT,
    ERP,
    KEY_TEXT,
    OTHER_KEY_TEXT,
    SECRET_VALUE,
    WRITE_KEY,
    developer,
    operator,
    shop,
    viewer,
)

from fcon_server.api.environment import LONGEST_REASON
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Changed, Target, clear_setting, record_test, set_secret, set_setting
from fcon_server.connections.refusals import (
    BadValueError,
    ChangedSinceReadError,
    IsASecretError,
    NeedsAReasonError,
    NoEncryptionKeyError,
    NoSuchConnectionError,
    SecretTooShortError,
    UnknownSecretError,
    UnknownSettingError,
)
from fcon_server.connections.sealing import EncryptionKey, Place
from fcon_server.connections.viewing import show_connection
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.users.rights import Caller, NotAllowedError

pytestmark = pytest.mark.database

KEY = EncryptionKey.from_text(KEY_TEXT)
BASE = Target(ERP, "base_address")
TEST_ADDRESS = "https://erp-test.example.test/api"


type Change = Callable[[Store, Caller], object]


def set_base(store: Store, caller: Caller) -> object:
    return set_setting(store, caller, BASE, TEST_ADDRESS)


def clear_base(store: Store, caller: Caller) -> object:
    return clear_setting(store, caller, BASE)


def set_api_key(store: Store, caller: Caller) -> object:
    return set_secret(store, caller, Target(ERP, API_KEY), SECRET_VALUE, key=KEY)


def record_ok(store: Store, caller: Caller) -> object:
    return record_test(store, caller, ERP, None)


@pytest.fixture
def clocked(store_source: ConnectionSource) -> Store:
    """The store on the session's database, its clock fixed at AT."""
    return Store(store_source, FixedClock(AT), new_id)


@pytest.fixture
def recorded(clocked: Store, tenant: Context) -> Context:
    """A tenant where shop-flows 1.0 has been recorded."""
    record(clocked, developer(tenant), shop())
    return tenant


def in_force(store: Store, context: Context, name: str) -> str | None:
    shown = show_connection(store, operator(context), ERP)
    return next(each.value for each in shown.settings if each.setting == name)


def audit(database_url: str, context: Context, table: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT action, row_key, created_by, reason, before, after FROM fcon.audit"
            " WHERE tenant_id = %s AND table_name = %s ORDER BY created_at, id",
            (context.tenant_id, table),
        ).fetchall()


def connection_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [each.getMessage() for each in caplog.records if each.name == "fcon.connections"]


# -- setting and clearing a setting ------------------------------------------------


def test_a_set_gives_the_rows_new_version(clocked: Store, recorded: Context):
    assert set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS) == Changed(ERP, "base_address", 1)


def test_the_operators_value_is_in_force(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS)

    assert in_force(clocked, recorded, "base_address") == TEST_ADDRESS


def test_setting_it_again_moves_the_same_row_to_its_next_version(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS)

    assert set_setting(clocked, operator(recorded), BASE, "https://erp-2.example.test/api").version == 2


def test_a_value_is_kept_in_its_canonical_spelling(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), Target(ERP, "batch_size"), " 250 ")

    assert in_force(clocked, recorded, "batch_size") == "250"


def test_a_set_is_audited_from_no_operator_value_with_its_reason(clocked: Store, recorded: Context, database_url: str):
    set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS)

    [(action, _, who, reason, before, after)] = audit(database_url, recorded, "fcon.connection_setting")
    assert (action, who, reason, before, after["connection"], after["setting"], after["value"]) == (
        "insert",
        "system:test",
        "point the trial at the test system",
        None,
        ERP,
        "base_address",
        TEST_ADDRESS,
    )


def test_clearing_brings_back_the_codes_value(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS)

    clear_setting(clocked, operator(recorded), BASE)

    assert in_force(clocked, recorded, "base_address") == "https://erp.example.test/api"


def test_a_clear_gives_the_rows_new_version(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS)

    assert clear_setting(clocked, operator(recorded), BASE) == Changed(ERP, "base_address", 2)


def test_clearing_a_setting_without_an_operators_value_writes_nothing(
    clocked: Store, recorded: Context, database_url: str
):
    assert clear_setting(clocked, operator(recorded), BASE) == Changed(ERP, "base_address", 0)
    assert audit(database_url, recorded, "fcon.connection_setting") == []


def test_a_value_of_a_connection_no_longer_in_the_code_can_be_cleared(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), Target(ERP, "client_id"), "trial-client")
    record(clocked, developer(recorded), shop("1.1", source=None))

    assert clear_setting(clocked, operator(recorded), Target(ERP, "client_id")).version == 2


def test_a_value_of_a_connection_no_longer_in_the_code_cannot_be_set(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), Target(ERP, "client_id"), "trial-client")
    record(clocked, developer(recorded), shop("1.1", source=None))

    with pytest.raises(NoSuchConnectionError):
        set_setting(clocked, operator(recorded), Target(ERP, "client_id"), "other-client")


def test_a_value_not_of_the_settings_kind_is_refused_saying_what_is_expected(clocked: Store, recorded: Context):
    with pytest.raises(BadValueError, match="batch_size .*a whole number"):
        set_setting(clocked, operator(recorded), Target(ERP, "batch_size"), "many")


def test_a_setting_the_connection_lacks_is_refused_naming_its_settings(clocked: Store, recorded: Context):
    with pytest.raises(UnknownSettingError, match="base_address, batch_size, client_id"):
        set_setting(clocked, operator(recorded), Target(ERP, "colour"), "red")


def test_clearing_a_setting_the_connection_lacks_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(UnknownSettingError):
        clear_setting(clocked, operator(recorded), Target(ERP, "colour"))


@pytest.mark.parametrize("name", [API_KEY, "api_key"], ids=["the secret's name", "its field's name"])
def test_a_secret_set_as_a_setting_is_refused_pointing_at_set_secret(clocked: Store, recorded: Context, name: str):
    with pytest.raises(IsASecretError, match="set-secret"):
        set_setting(clocked, operator(recorded), Target(ERP, name), "not-this-way")


def test_a_set_on_an_unknown_connection_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(NoSuchConnectionError, match="erp-nope"):
        set_setting(clocked, operator(recorded), Target("erp-nope", "base_address"), TEST_ADDRESS)


def test_a_clear_on_an_unknown_connection_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(NoSuchConnectionError):
        clear_setting(clocked, operator(recorded), Target("erp-nope", "base_address"))


# -- reasons ---------------------------------------------------------------------


@pytest.mark.parametrize("reason", [None, "", "   "], ids=["none", "empty", "blank"])
def test_a_change_without_a_reason_is_refused(clocked: Store, recorded: Context, reason: str | None):
    with pytest.raises(NeedsAReasonError, match="every change to a connection needs a reason"):
        set_setting(clocked, operator(recorded, reason), BASE, TEST_ADDRESS)


def test_a_reason_longer_than_the_longest_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(NeedsAReasonError, match=f"at most {LONGEST_REASON} characters"):
        set_setting(clocked, operator(recorded, "x" * (LONGEST_REASON + 1)), BASE, TEST_ADDRESS)


def test_a_reason_of_the_longest_is_taken(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded, "x" * LONGEST_REASON), BASE, TEST_ADDRESS)

    assert in_force(clocked, recorded, "base_address") == TEST_ADDRESS


def test_a_clear_without_a_reason_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(NeedsAReasonError):
        clear_setting(clocked, operator(recorded, None), BASE)


def test_a_secret_without_a_reason_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(NeedsAReasonError):
        set_secret(clocked, operator(recorded, None), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)


@pytest.mark.parametrize(
    ("change", "table", "row_key"),
    [
        (
            set_base,
            "connection_setting",
            "erp-prices/base_address",
        ),
        (clear_base, "connection_setting", "erp-prices/base_address"),
        (
            set_api_key,
            "connection_secret",
            "erp-prices/(an unknown secret)",  # refused before its name is checked, so never repeated
        ),
    ],
    ids=["set", "clear", "set-secret"],
)
def test_a_refusal_is_audited_naming_the_connection_and_what_it_would_change(
    clocked: Store,
    recorded: Context,
    database_url: str,
    change: Change,
    table: str,
    row_key: str,
):
    with pytest.raises(NeedsAReasonError):
        change(clocked, operator(recorded, None))

    assert [row[:2] for row in audit(database_url, recorded, f"fcon.{table}")] == [("refused", row_key)]


def test_a_refusals_audit_record_gives_why(clocked: Store, recorded: Context, database_url: str):
    with pytest.raises(BadValueError):
        set_setting(clocked, operator(recorded), Target(ERP, "batch_size"), "many")

    [row] = audit(database_url, recorded, "fcon.connection_setting")
    assert "a whole number" in row[3]


def test_a_refused_change_writes_nothing_else(clocked: Store, recorded: Context):
    with pytest.raises(BadValueError):
        set_setting(clocked, operator(recorded), Target(ERP, "batch_size"), "many")

    assert in_force(clocked, recorded, "batch_size") == "500"


# -- versions ------------------------------------------------------------------


def test_a_change_at_the_version_read_applies(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS)

    assert (
        set_setting(clocked, operator(recorded), Target(ERP, "base_address", 1), "https://b.example.test").version == 2
    )


def test_a_first_value_at_version_0_applies(clocked: Store, recorded: Context):
    assert set_setting(clocked, operator(recorded), Target(ERP, "base_address", 0), TEST_ADDRESS).version == 1


def test_a_change_at_an_older_version_is_refused_naming_the_setting(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), Target(ERP, "base_address", 0), TEST_ADDRESS)

    with pytest.raises(ChangedSinceReadError, match="base_address .*someone else since it was read"):
        set_setting(clocked, operator(recorded), Target(ERP, "base_address", 0), "https://other.example.test")


def test_a_change_refused_as_stale_leaves_the_value(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), Target(ERP, "base_address", 0), TEST_ADDRESS)

    with pytest.raises(ChangedSinceReadError):
        set_setting(clocked, operator(recorded), Target(ERP, "base_address", 0), "https://other.example.test")

    assert in_force(clocked, recorded, "base_address") == TEST_ADDRESS


def test_a_version_of_a_row_that_is_not_there_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(ChangedSinceReadError):
        set_setting(clocked, operator(recorded), Target(ERP, "base_address", 3), TEST_ADDRESS)


def test_a_clear_at_an_older_version_is_refused(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS)
    set_setting(clocked, operator(recorded), BASE, "https://b.example.test")

    with pytest.raises(ChangedSinceReadError):
        clear_setting(clocked, operator(recorded), Target(ERP, "base_address", 1))


def test_a_secret_at_an_older_version_is_refused(clocked: Store, recorded: Context):
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    with pytest.raises(ChangedSinceReadError, match=API_KEY):
        set_secret(clocked, operator(recorded), Target(ERP, API_KEY, 0), "n3w-key-0f-the-trial", key=KEY)


def _wait_for_a_lock_wait(database_url: str) -> None:
    """Returns once some statement of the database waits on a lock; fails after 10 s."""
    deadline = time.monotonic() + 10
    with psycopg.connect(database_url, autocommit=True) as watch:
        while time.monotonic() < deadline:
            row = watch.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            ).fetchone()
            if row is not None and row[0] > 0:
                return
            time.sleep(0.01)
    pytest.fail("no statement waited on a lock within 10 s")


def test_a_first_value_racing_another_first_value_is_refused(clocked: Store, recorded: Context, database_url: str):
    outcome: list[BaseException | Changed] = []

    def second() -> None:
        try:
            outcome.append(set_setting(clocked, operator(recorded), BASE, "https://second.example.test"))
        except ChangedSinceReadError as refused:
            outcome.append(refused)

    with psycopg.connect(database_url) as first:
        first.execute(
            "INSERT INTO fcon.connection_setting (tenant_id, id, connection, setting, value, created_at, created_by,"
            " updated_at, updated_by, row_version) VALUES (%s, %s, %s, 'base_address', %s, %s, 'system:test', %s,"
            " 'system:test', 1)",
            (recorded.tenant_id, new_id(), ERP, TEST_ADDRESS, AT, AT),
        )
        racing = threading.Thread(target=second)
        racing.start()
        _wait_for_a_lock_wait(database_url)
        first.commit()
    racing.join(timeout=10)

    assert [type(each) for each in outcome] == [ChangedSinceReadError]


# -- secrets -----------------------------------------------------------------------


def test_a_secret_is_stored_sealed_under_the_key(clocked: Store, recorded: Context, database_url: str):
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT sealed, key_id FROM fcon.connection_secret WHERE tenant_id = %s", (recorded.tenant_id,)
        ).fetchone()
    assert row is not None
    assert KEY.open(bytes(row[0]), row[1], Place(recorded.tenant_id, ERP, API_KEY)) == SECRET_VALUE


def test_a_set_secret_gives_its_rows_new_version(clocked: Store, recorded: Context):
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    assert set_secret(clocked, operator(recorded), Target(ERP, API_KEY, 1), "n3w-key-0f-the-trial", key=KEY) == Changed(
        ERP, API_KEY, 2
    )


def test_a_replaced_secret_shows_the_second_change(clocked: Store, recorded: Context, store_source: ConnectionSource):
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)
    later = Store(store_source, FixedClock(AT.replace(minute=7)), new_id)

    set_secret(later, operator(recorded), Target(ERP, API_KEY), "n3w-key-0f-the-trial", key=KEY)

    [shown] = show_connection(clocked, operator(recorded), ERP).secrets
    assert (shown.is_set, shown.changed_at) == (True, AT.replace(minute=7))


def test_a_secret_without_the_key_is_refused_saying_to_give_the_server_one(clocked: Store, recorded: Context):
    with pytest.raises(NoEncryptionKeyError, match="FCON_ENCRYPTION_KEY"):
        set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=None)


@pytest.mark.parametrize("value", ["", "abc"])
def test_a_secret_shorter_than_4_characters_is_refused(clocked: Store, recorded: Context, value: str):
    with pytest.raises(SecretTooShortError, match="at least 4 characters"):
        set_secret(clocked, operator(recorded), Target(ERP, API_KEY), value, key=KEY)


def test_a_secret_of_4_characters_is_taken(clocked: Store, recorded: Context):
    assert set_secret(clocked, operator(recorded), Target(ERP, API_KEY), "abcd", key=KEY).version == 1


def test_a_secret_the_connection_lacks_is_refused_naming_its_secrets(clocked: Store, recorded: Context):
    with pytest.raises(UnknownSecretError, match=f"has no secret by that name; its secrets are {API_KEY}"):
        set_secret(clocked, operator(recorded), Target(ERP, WRITE_KEY), SECRET_VALUE, key=KEY)


def unreasoned(context: Context) -> Caller:
    return operator(context, None)


@pytest.mark.parametrize(
    ("make_caller", "connection", "refusal"),
    [
        (operator, ERP, UnknownSecretError),
        (unreasoned, ERP, NeedsAReasonError),
        (operator, "erp-nope", NoSuchConnectionError),
        (viewer, ERP, NotAllowedError),
    ],
    ids=["unknown secret", "no reason", "unknown connection", "not allowed"],
)
def test_a_value_typed_as_the_secrets_name_is_never_echoed(
    clocked: Store,
    recorded: Context,
    database_url: str,
    caplog: pytest.LogCaptureFixture,
    make_caller: Callable[[Context], Caller],
    connection: str,
    refusal: type[Exception],
):
    with caplog.at_level(logging.INFO, logger="fcon.connections"), pytest.raises(refusal) as refused:
        set_secret(clocked, make_caller(recorded), Target(connection, SECRET_VALUE), SECRET_VALUE, key=KEY)

    assert SECRET_VALUE not in str(refused.value)
    assert SECRET_VALUE not in repr(audit(database_url, recorded, "fcon.connection_secret"))
    assert all(SECRET_VALUE not in line for line in connection_lines(caplog))


def test_a_secret_of_an_unknown_connection_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(NoSuchConnectionError):
        set_secret(clocked, operator(recorded), Target("erp-nope", API_KEY), SECRET_VALUE, key=KEY)


def test_a_secrets_audit_record_shows_it_changed_never_its_value(clocked: Store, recorded: Context, database_url: str):
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    [row] = audit(database_url, recorded, "fcon.connection_secret")
    assert (row[0], row[5]["secret"], row[5]["sealed"]) == ("insert", API_KEY, "(secret changed)")


def test_no_table_holds_a_secrets_value(clocked: Store, recorded: Context, database_url: str):
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), "n3w-key-0f-the-trial", key=KEY)

    with psycopg.connect(database_url) as connection:
        audited = connection.execute(
            "SELECT count(*) FROM fcon.audit WHERE tenant_id = %s AND (before::text LIKE %s OR after::text LIKE %s"
            " OR reason LIKE %s)",
            (recorded.tenant_id, f"%{SECRET_VALUE}%", f"%{SECRET_VALUE}%", f"%{SECRET_VALUE}%"),
        ).fetchone()
        stored = connection.execute(
            "SELECT count(*) FROM fcon.connection_secret WHERE tenant_id = %s AND position(%s IN sealed) > 0",
            (recorded.tenant_id, SECRET_VALUE.encode()),
        ).fetchone()
    assert (audited, stored) == ((0,), (0,))


def test_a_secret_sealed_under_another_key_can_be_replaced(clocked: Store, recorded: Context):
    set_secret(
        clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=EncryptionKey.from_text(OTHER_KEY_TEXT)
    )

    assert set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY).version == 2


# -- tests ---------------------------------------------------------------------


def test_a_failed_test_is_recorded_with_its_reason(clocked: Store, recorded: Context, database_url: str):
    record_test(clocked, operator(recorded), ERP, "the ERP refused the key")

    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT connection, is_ok, reason FROM fcon.connection_test WHERE tenant_id = %s", (recorded.tenant_id,)
        ).fetchall()
    assert rows == [(ERP, False, "the ERP refused the key")]


# -- rights ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        set_base,
        clear_base,
        set_api_key,
        record_ok,
    ],
    ids=["set", "clear", "set-secret", "test"],
)
def test_a_viewer_may_not_change_or_test_a_connection(clocked: Store, recorded: Context, change: Change):
    with pytest.raises(NotAllowedError):
        change(clocked, viewer(recorded))


# -- the log -----------------------------------------------------------------------


def test_a_change_logs_one_line_naming_tenant_connection_setting_and_who(
    clocked: Store, recorded: Context, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger="fcon.connections"):
        set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS)

    [line] = connection_lines(caplog)
    assert all(word in line for word in (recorded.tenant_id, ERP, "base_address", "system:test", "set"))


def test_a_clear_logs_one_line(clocked: Store, recorded: Context, caplog: pytest.LogCaptureFixture):
    set_setting(clocked, operator(recorded), BASE, TEST_ADDRESS)

    with caplog.at_level(logging.INFO, logger="fcon.connections"):
        clear_setting(clocked, operator(recorded), BASE)

    [line] = connection_lines(caplog)
    assert "cleared" in line


def test_a_refusal_logs_one_line_saying_why(clocked: Store, recorded: Context, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO, logger="fcon.connections"), pytest.raises(NeedsAReasonError):
        set_setting(clocked, operator(recorded, None), BASE, TEST_ADDRESS)

    [line] = connection_lines(caplog)
    assert all(word in line for word in (recorded.tenant_id, ERP, "base_address", "refused", "reason"))


def test_a_rights_refusal_logs_one_line(clocked: Store, recorded: Context, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO, logger="fcon.connections"), pytest.raises(NotAllowedError):
        set_setting(clocked, viewer(recorded), BASE, TEST_ADDRESS)

    [line] = connection_lines(caplog)
    assert all(word in line for word in (recorded.tenant_id, ERP, "refused"))


@pytest.mark.parametrize(("failed", "outcome"), [(None, "ok"), ("the ERP refused the key", "failed")])
def test_a_test_logs_one_line_with_its_outcome(
    clocked: Store, recorded: Context, caplog: pytest.LogCaptureFixture, failed: str | None, outcome: str
):
    with caplog.at_level(logging.INFO, logger="fcon.connections"):
        record_test(clocked, operator(recorded), ERP, failed)

    [line] = connection_lines(caplog)
    assert all(word in line for word in (recorded.tenant_id, ERP, "tested", outcome))


def test_no_log_line_holds_a_secrets_value(clocked: Store, recorded: Context, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.DEBUG):
        set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)
        with pytest.raises(ChangedSinceReadError):
            set_secret(clocked, operator(recorded), Target(ERP, API_KEY, 0), SECRET_VALUE, key=KEY)
        with pytest.raises(NeedsAReasonError):
            set_secret(clocked, operator(recorded, None), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    assert len(connection_lines(caplog)) == 3
    assert SECRET_VALUE not in caplog.text
