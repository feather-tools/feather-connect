"""The scheduler's leader (scheduler design decision 1; ADR 0035): a session lock, and a term every decision checks.

Each test's leaderships are stepped down at its end, so the next test finds the lock free; the
term only ever goes up, so tests read it relative to what they found.
"""

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime

import psycopg
import pytest
from database_kit import free_the_scheduler
from psycopg import conninfo

from fcon_server.engine.leader import (
    Leadership,
    LostLeadershipError,
    check_term,
    lock_connection,
    scheduling,
    server_name,
    stalled_since,
)
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.migrate import upgrade
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

AT = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

type NewLeadership = Callable[[str], Leadership]


@pytest.fixture
def new_leadership(database_url: str) -> Iterator[NewLeadership]:
    """A maker of leaderships on the session's database, each stepped down when the test ends.

    The lease is ended before and after: a leader whose connection broke leaves its lease to run out.
    """
    made: list[Leadership] = []
    free_the_scheduler(database_url)

    def make(server: str) -> Leadership:
        leadership = Leadership(database_url, server, FixedClock(AT))
        made.append(leadership)
        return leadership

    yield make
    for leadership in made:
        leadership.step_down()
    free_the_scheduler(database_url)


def leader_row(url: str) -> tuple[object, ...]:
    with psycopg.connect(url) as connection:
        row = connection.execute("SELECT term, server, since FROM fcon.scheduler_leader").fetchone()
    assert row is not None
    return row


def test_the_upgrade_makes_one_leader_row_at_term_zero(empty_database_url: str):
    upgrade(empty_database_url, FixedClock(AT))

    assert leader_row(empty_database_url) == (0, None, None)


def test_a_server_that_takes_the_lock_raises_the_term_and_names_itself(
    database_url: str, new_leadership: NewLeadership
):
    term_before = leader_row(database_url)[0]
    assert isinstance(term_before, int)

    term = new_leadership("host-a:1").hold()

    assert term == term_before + 1
    assert leader_row(database_url) == (term, "host-a:1", AT)


def test_a_leader_keeps_its_term(new_leadership: NewLeadership):
    leader = new_leadership("host-a:1")
    term = leader.hold()

    assert leader.hold() == term


def test_a_second_server_follows_while_the_first_leads(new_leadership: NewLeadership):
    new_leadership("host-a:1").hold()

    assert new_leadership("host-b:2").hold() is None


def test_another_server_takes_over_once_the_leader_steps_down(database_url: str, new_leadership: NewLeadership):
    first, second = new_leadership("host-a:1"), new_leadership("host-b:2")
    first_term = first.hold()
    assert first_term is not None
    first.step_down()

    assert second.hold() == first_term + 1
    assert leader_row(database_url)[1] == "host-b:2"


def test_a_stale_term_writes_nothing(store: Store, tenant: Context, new_leadership: NewLeadership):
    first, second = new_leadership("host-a:1"), new_leadership("host-b:2")
    stale = first.hold()
    assert stale is not None
    first.step_down()
    second.hold()

    with pytest.raises(LostLeadershipError), store.transaction(tenant) as tx:
        check_term(tx, stale)


def test_the_term_in_force_passes_its_check(store: Store, tenant: Context, new_leadership: NewLeadership):
    term = new_leadership("host-a:1").hold()
    assert term is not None

    with store.transaction(tenant) as tx:
        check_term(tx, term)


def test_a_leader_whose_lock_connection_breaks_stops_leading(
    database_url: str, new_leadership: NewLeadership, caplog: pytest.LogCaptureFixture
):
    leader = new_leadership("host-a:1")
    leader.hold()
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE application_name = 'fcon-scheduler' AND datname = current_database()"
        )

    with caplog.at_level(logging.WARNING, logger="fcon.scheduler"):
        assert leader.hold() is None

    assert "lost" in caplog.text


def test_the_lock_once_free_is_taken_by_the_next_to_try(new_leadership: NewLeadership):
    leader = new_leadership("host-a:1")
    leader.hold()
    leader.step_down()

    assert new_leadership("host-b:2").hold() is not None


def test_taking_the_term_is_logged(new_leadership: NewLeadership, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO, logger="fcon.scheduler"):
        term = new_leadership("host-a:1").hold()

    assert f"term {term} taken by host-a:1" in caplog.text


def test_stepping_down_is_logged(new_leadership: NewLeadership, caplog: pytest.LogCaptureFixture):
    leader = new_leadership("host-a:1")
    term = leader.hold()

    with caplog.at_level(logging.INFO, logger="fcon.scheduler"):
        leader.step_down()

    assert f"term {term} lost by host-a:1" in caplog.text


def test_a_server_that_cannot_reach_the_database_follows(database_url: str, caplog: pytest.LogCaptureFixture):
    missing = conninfo.make_conninfo(database_url, dbname="fcon_no_such_database")
    leadership = Leadership(missing, "host-a:1", FixedClock(AT))

    with caplog.at_level(logging.WARNING, logger="fcon.scheduler"):
        assert leadership.hold() is None

    assert "cannot try to schedule" in caplog.text


def test_a_database_out_of_reach_is_said_once_while_it_lasts(database_url: str, caplog: pytest.LogCaptureFixture):
    missing = conninfo.make_conninfo(database_url, dbname="fcon_no_such_database")
    leadership = Leadership(missing, "host-a:1", FixedClock(AT))

    with caplog.at_level(logging.WARNING, logger="fcon.scheduler"):
        leadership.hold()
        leadership.hold()

    assert caplog.text.count("cannot try to schedule") == 1


def test_the_server_scheduling_is_shown_with_its_term(store: Store, tenant: Context, new_leadership: NewLeadership):
    term = new_leadership("host-a:1").hold()

    with store.transaction(tenant) as tx:
        shown = scheduling(tx)

    assert shown is not None
    assert (shown.server, shown.since, shown.term) == ("host-a:1", AT, term)


def test_no_server_is_shown_scheduling_while_none_holds_the_lock(
    store: Store, tenant: Context, new_leadership: NewLeadership
):
    leader = new_leadership("host-a:1")
    leader.hold()
    leader.step_down()

    with store.transaction(tenant) as tx:
        assert scheduling(tx) is None


def test_a_server_is_named_by_its_host_and_process():
    host, _, pid = server_name().rpartition(":")

    assert host
    assert pid.isdigit()


def test_the_lock_connection_asks_the_client_to_notice_a_silent_database_in_seconds(database_url: str):
    with lock_connection(database_url) as connection:
        given = connection.info.get_parameters()

    assert {name: given.get(name) for name in KEEPALIVES} == KEEPALIVES


KEEPALIVES = {
    "keepalives": "1",
    "keepalives_idle": "10",
    "keepalives_interval": "5",
    "keepalives_count": "3",
    "tcp_user_timeout": "15000",
}


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("tcp_keepalives_idle", "10"),
        ("tcp_keepalives_interval", "5"),
        ("tcp_keepalives_count", "3"),
        ("tcp_user_timeout", "15000"),
    ],
)
def test_the_lock_connection_asks_the_database_to_notice_a_vanished_leader_in_seconds(
    database_url: str, setting: str, value: str
):
    with lock_connection(database_url) as connection:
        row = connection.execute("SELECT current_setting(%s)", [setting]).fetchone()

    assert row == (value,)


def test_a_database_that_lets_a_server_in_but_not_lead_is_said_once_while_it_lasts(
    caplog: pytest.LogCaptureFixture, database_url: str
):
    """A decision under way holds the leader row for five seconds and more: each try to raise the term gives up."""
    leadership = Leadership(database_url, "host-a:1", FixedClock(AT))

    with psycopg.connect(database_url) as deciding, caplog.at_level(logging.WARNING, logger="fcon.scheduler"):
        deciding.execute("SELECT term FROM fcon.scheduler_leader FOR SHARE")
        leadership.hold()
        leadership.hold()
    leadership.step_down()

    assert caplog.text.count("cannot try to schedule") == 1


def run_out_lease(url: str, ago: str = "1 second") -> None:
    """The leader's lease ran out `ago`, as when its server froze and renewed it no more."""
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute(
            "UPDATE fcon.scheduler_leader SET lease_ends_at = statement_timestamp() - %s::interval", [ago]
        )


def test_a_second_server_takes_over_once_a_frozen_leaders_lease_runs_out(
    database_url: str, new_leadership: NewLeadership
):
    frozen, second = new_leadership("host-a:1"), new_leadership("host-b:2")
    term = frozen.hold()
    assert term is not None
    assert second.hold() is None  # while its lease lasts

    run_out_lease(database_url)

    assert second.hold() == term + 1


def test_a_frozen_leader_that_wakes_after_a_takeover_writes_nothing_and_stops_leading(
    store: Store, tenant: Context, database_url: str, new_leadership: NewLeadership
):
    frozen, second = new_leadership("host-a:1"), new_leadership("host-b:2")
    stale = frozen.hold()
    assert stale is not None
    run_out_lease(database_url)
    second.hold()

    with pytest.raises(LostLeadershipError), store.transaction(tenant) as tx:
        check_term(tx, stale)
    assert frozen.hold() is None


def test_a_term_whose_lease_ran_out_writes_nothing_though_none_took_over(
    store: Store, tenant: Context, database_url: str, new_leadership: NewLeadership
):
    term = new_leadership("host-a:1").hold()
    assert term is not None
    run_out_lease(database_url)

    with pytest.raises(LostLeadershipError), store.transaction(tenant) as tx:
        check_term(tx, term)


def test_a_leader_renews_its_lease_at_each_hold(database_url: str, new_leadership: NewLeadership):
    leader = new_leadership("host-a:1")
    term = leader.hold()
    run_out_lease(database_url, "-1 second")  # a second left

    assert leader.hold() == term
    assert new_leadership("host-b:2").hold() is None


def test_nothing_is_stalled_while_a_server_leads(store: Store, tenant: Context, new_leadership: NewLeadership):
    new_leadership("host-a:1").hold()

    with store.transaction(tenant) as tx:
        assert stalled_since(tx) is None


def test_nothing_scheduled_for_minutes_is_stalled_since_the_lease_ran_out(
    store: Store, tenant: Context, database_url: str, new_leadership: NewLeadership
):
    new_leadership("host-a:1").hold()
    run_out_lease(database_url, "4 minutes")

    with store.transaction(tenant) as tx:
        since = stalled_since(tx)
        shown = scheduling(tx)

    assert since is not None
    assert shown is None


def test_a_leader_that_cannot_end_its_lease_as_it_steps_down_says_so_and_lets_it_run_out(
    new_leadership: NewLeadership, caplog: pytest.LogCaptureFixture
):
    leader = new_leadership("host-a:1")
    leader.hold()
    leader._session().close()  # pyright: ignore[reportPrivateUsage]  # its connection broke

    with caplog.at_level(logging.WARNING, logger="fcon.scheduler"):
        leader.step_down()

    assert "host-a:1 could not end its lease" in caplog.text


def test_each_decisions_check_renews_the_lease_so_a_long_step_keeps_its_turn(
    store: Store, tenant: Context, database_url: str, new_leadership: NewLeadership
):
    term = new_leadership("host-a:1").hold()
    assert term is not None
    run_out_lease(database_url, "-1 second")  # a second left, a step well under way

    with store.transaction(tenant) as tx:
        check_term(tx, term)

    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT lease_ends_at - statement_timestamp() > interval '15 seconds' FROM fcon.scheduler_leader"
        ).fetchone()
    assert row == (True,)


def test_a_leader_whose_lease_ran_out_renews_nothing_and_takes_the_turn_again_in_a_new_term(
    database_url: str, new_leadership: NewLeadership
):
    leader = new_leadership("host-a:1")
    term = leader.hold()
    assert term is not None
    run_out_lease(database_url)  # it froze past its lease, and no other server took over

    assert leader.hold() is None
    assert leader.hold() == term + 1
