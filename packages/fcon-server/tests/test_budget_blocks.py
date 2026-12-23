"""Blocks of calls taken against a budget and given back (call-budgets design decisions 3, 5 and 7).

A take counts every window at once, the day's always, in one short transaction of the budget
service; it grants the whole block, or says to wait until the first full window ends, or that the
call could never fit. A give-back subtracts from the windows the block was taken in, only while
they are still current. The windows are the database's clock's, so a test that needs an older
window moves its row's start back by hand. Each test has a tenant of its own.
"""

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from fcon_server.budgets.blocks import Block, Granted, MustWait, NeverFits, give_back, take
from fcon_server.store.context import Context
from fcon_server.store.tables import BUDGET
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

type Limit = Callable[..., None]
type Used = Callable[[str], dict[str, int]]


@pytest.fixture
def limit(store: Store, tenant: Context) -> Limit:
    """A setter of the tenant's limits of shop-api, straight through the store."""

    def set_limits(**values: object) -> None:
        with store.transaction(tenant) as tx:
            tx.insert(BUDGET, {"name": "shop-api", **values})

    return set_limits


@pytest.fixture
def used(database_url: str, tenant: Context) -> Used:
    """The calls each window of a budget of the tenant has used, by length; a window with none counted is left out.

    Every length has a row once a take has run (`windows.made_and_held`), limited or not.
    """

    def read(budget: str) -> dict[str, int]:
        with psycopg.connect(database_url) as connection:
            rows = connection.execute(
                "SELECT length, used FROM fcon.budget_window WHERE tenant_id = %s AND budget = %s",
                [tenant.tenant_id, budget],
            ).fetchall()
        return {str(length): int(str(count)) for length, count in rows if int(str(count)) > 0}

    return read


def move_back(database_url: str, tenant: Context, length: str, used: int) -> None:
    """Moves shop-api's window `length` into the past, with `used` calls used then."""
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.budget_window SET window_start = window_start - interval '2 days', used = %s"
            " WHERE tenant_id = %s AND budget = 'shop-api' AND length = %s",
            [used, tenant.tenant_id, length],
        )


def granted(answer: Granted | MustWait | NeverFits) -> Block:
    assert isinstance(answer, Granted), answer
    return answer.block


def next_midnight(database_url: str) -> datetime:
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT date_bin(interval '1 day', statement_timestamp(), timestamptz '1970-01-01 00:00:00+00')"
            " + interval '1 day'"
        ).fetchone()
    assert row is not None and isinstance(row[0], datetime)
    return row[0]


# -- taking ---------------------------------------------------------------------


def test_a_budget_without_limits_grants_what_was_wanted(store: Store, tenant: Context):
    block = granted(take(store, tenant.tenant_id, "shop-api", "normal", want=30, cost=1))

    assert (block.budget, block.calls) == ("shop-api", 30)


def test_a_budget_without_limits_counts_its_day(store: Store, tenant: Context, used: Used):
    take(store, tenant.tenant_id, "shop-api", "normal", want=30, cost=1)

    assert used("shop-api") == {"day": 30}


def test_a_take_counts_every_limited_window_at_once(store: Store, tenant: Context, limit: Limit, used: Used):
    limit(per_second=100, per_hour=1000)

    take(store, tenant.tenant_id, "shop-api", "normal", want=5, cost=1)

    assert used("shop-api") == {"second": 5, "hour": 5, "day": 5}


def test_a_block_carries_the_start_of_each_window_it_counted(store: Store, tenant: Context, limit: Limit):
    limit(per_minute=100)

    block = granted(take(store, tenant.tenant_id, "shop-api", "normal", want=5, cost=1))

    assert [length for length, _ in block.windows] == ["minute", "day"]


def test_a_minute_windows_start_is_on_the_minute(store: Store, tenant: Context, limit: Limit):
    limit(per_minute=100)

    block = granted(take(store, tenant.tenant_id, "shop-api", "normal", want=5, cost=1))

    start = dict(block.windows)["minute"]
    assert (start.second, start.microsecond) == (0, 0)


def test_a_take_with_no_room_must_wait_until_the_full_window_ends(
    store: Store, tenant: Context, limit: Limit, database_url: str
):
    limit(per_day=5)
    for _ in range(5):  # blocks of one call: a tenth of 5, at least one
        take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)

    answer = take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)

    assert isinstance(answer, MustWait)
    midnight = next_midnight(database_url)
    assert replace(answer, waits_s=0.0) == MustWait(
        "shop-api",
        midnight,
        "day",
        1,
        "high",
        most_calls=5,
        most_window="day",
        waits_s=0.0,
        most_window_start=midnight - timedelta(days=1),
    )
    assert 0 < answer.waits_s <= 86400


def test_a_take_with_no_room_counts_nothing(store: Store, tenant: Context, limit: Limit, used: Used):
    limit(per_day=5)
    for _ in range(5):  # blocks of one call: a tenth of 5, at least one
        take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)

    take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)

    assert used("shop-api") == {"day": 5}


def test_normal_priority_stops_short_of_the_reserve(store: Store, tenant: Context, limit: Limit):
    limit(per_day=10, reserved_percent=30)
    answers = [take(store, tenant.tenant_id, "shop-api", "normal", want=1, cost=1) for _ in range(8)]

    assert [isinstance(answer, Granted) for answer in answers] == [True] * 7 + [False]


def test_high_priority_takes_the_reserve(store: Store, tenant: Context, limit: Limit):
    limit(per_day=10, reserved_percent=30)
    for _ in range(7):
        take(store, tenant.tenant_id, "shop-api", "normal", want=1, cost=1)

    answers = [take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1) for _ in range(4)]

    assert [isinstance(answer, Granted) for answer in answers] == [True] * 3 + [False]


def test_a_call_costing_more_than_is_left_waits_counting_nothing(
    store: Store, tenant: Context, limit: Limit, used: Used
):
    limit(per_day=100)
    take(store, tenant.tenant_id, "shop-api", "high", want=10, cost=1)
    for _ in range(8):
        take(store, tenant.tenant_id, "shop-api", "high", want=10, cost=1)
    take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=5)  # 95 used

    answer = take(store, tenant.tenant_id, "shop-api", "high", want=10, cost=6)

    assert (isinstance(answer, MustWait), used("shop-api")) == (True, {"day": 95})


def test_a_call_counted_over_a_limit_never_fits(store: Store, tenant: Context, limit: Limit):
    limit(per_second=10)

    answer = take(store, tenant.tenant_id, "shop-api", "high", want=20, cost=20)

    assert answer == NeverFits("shop-api", "one call counts as 20 and shop-api allows 10 a second")


def test_a_call_that_never_fits_counts_nothing(store: Store, tenant: Context, limit: Limit, used: Used):
    limit(per_second=10)

    take(store, tenant.tenant_id, "shop-api", "high", want=20, cost=20)

    assert used("shop-api") == {}


def test_a_window_from_before_is_counted_afresh(
    store: Store, tenant: Context, limit: Limit, database_url: str, used: Used
):
    limit(per_day=50)
    take(store, tenant.tenant_id, "shop-api", "high", want=5, cost=1)
    move_back(database_url, tenant, "day", used=50)

    take(store, tenant.tenant_id, "shop-api", "high", want=2, cost=1)

    assert used("shop-api") == {"day": 2}


def move_on(database_url: str, tenant: Context, length: str, used: int) -> datetime:
    """Moves shop-api's window `length` on to the next one, as a take later than the test's would, with `used` calls."""
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "UPDATE fcon.budget_window SET window_start = window_start + ('1 ' || length)::interval, used = %s"
            " WHERE tenant_id = %s AND budget = 'shop-api' AND length = %s RETURNING window_start",
            [used, tenant.tenant_id, length],
        ).fetchone()
    assert row is not None and isinstance(row[0], datetime)
    return row[0]


def test_a_take_never_moves_a_windows_start_back(
    store: Store, tenant: Context, limit: Limit, database_url: str, used: Used
):
    limit(per_hour=100)
    take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)
    later = move_on(database_url, tenant, "hour", used=3)

    block = granted(take(store, tenant.tenant_id, "shop-api", "high", want=2, cost=1))
    take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)

    assert (used("shop-api")["hour"], dict(block.windows)["hour"]) == (6, later)


def test_a_take_that_waited_for_the_lock_into_the_next_window_counts_in_that_window(
    store: Store, tenant: Context, limit: Limit, database_url: str, used: Used
):
    """Review round 1, L1-1: a take whose clock is behind the row's window never moves the row's start back.

    A take that waited for the lock across a second's end reads a time from before the row moved
    on; the row is set one second ahead here to stand for that, without racing the clock.
    """
    limit(per_second=1000)
    take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)
    with psycopg.connect(database_url) as holder:
        row = holder.execute(  # a take of the next second, counted before this one
            "UPDATE fcon.budget_window SET used = 1, window_start = date_bin(interval '1 second',"
            " clock_timestamp(), timestamptz '1970-01-01 00:00:00+00') + interval '1 second'"
            " WHERE tenant_id = %s AND budget = 'shop-api' AND length = 'second' RETURNING window_start",
            [tenant.tenant_id],
        ).fetchone()
    assert row is not None and isinstance(row[0], datetime)

    block = granted(take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1))

    assert (used("shop-api")["second"], dict(block.windows)["second"]) == (2, row[0])


def _wait_until_blocked_on_a_lock(database_url: str) -> None:
    """Waits until some session of the test database waits for a row lock, at most 5 seconds."""
    with psycopg.connect(database_url, autocommit=True) as watcher:
        for _ in range(100):
            row = watcher.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            ).fetchone()
            if row is not None and int(str(row[0])) > 0:
                return
            threading.Event().wait(0.05)
    raise AssertionError("no take waited for the window rows")


def test_a_take_that_waited_behind_a_lowered_limit_counts_against_the_new_one(
    store: Store, tenant: Context, limit: Limit, database_url: str, used: Used
):
    """Review (Codex round 1, L1): the limits are read once the window rows are held, so a change waited for is seen.

    An operator's change holds the window rows while it lowers the limit (`limits._set`); a take
    that read the old limits before waiting would grant a block the new limit has no room for.
    """
    limit(per_day=100)
    take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)
    answers: list[Granted | MustWait | NeverFits] = []
    with psycopg.connect(database_url) as change:  # stands for `limits._set`: windows held, then the limit lowered
        change.execute(
            "SELECT id FROM fcon.budget_window WHERE tenant_id = %s AND budget = 'shop-api' FOR UPDATE",
            [tenant.tenant_id],
        )
        change.execute(
            "UPDATE fcon.budget SET per_day = 5 WHERE tenant_id = %s AND name = 'shop-api'", [tenant.tenant_id]
        )
        taker = threading.Thread(
            target=lambda: answers.append(take(store, tenant.tenant_id, "shop-api", "high", want=50, cost=1))
        )
        taker.start()
        _wait_until_blocked_on_a_lock(database_url)
        change.commit()
    taker.join()

    assert used("shop-api")["day"] <= 5, answers


def test_a_normal_block_lasts_at_most_10_seconds(store: Store, tenant: Context):
    block = granted(take(store, tenant.tenant_id, "shop-api", "normal", want=1, cost=1))

    assert block.lasts_s <= 10.0


def test_a_block_ends_when_it_stops_lasting(store: Store, tenant: Context, database_url: str):
    block = granted(take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1))

    assert block.ends_at - timedelta(seconds=block.lasts_s) <= datetime.now(UTC)


def test_a_high_block_ends_with_its_shortest_window_or_after_10_seconds(store: Store, tenant: Context, limit: Limit):
    limit(per_minute=100)

    block = granted(take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1))

    assert block.ends_at <= dict(block.windows)["minute"] + timedelta(minutes=1)
    assert block.lasts_s <= 10.0


def test_one_tenants_calls_are_not_anothers(
    store: Store, tenant: Context, new_tenant: Callable[[], Context], limit: Limit
):
    limit(per_day=5)
    other = new_tenant()
    take(store, other.tenant_id, "shop-api", "high", want=5, cost=1)

    assert isinstance(take(store, tenant.tenant_id, "shop-api", "high", want=5, cost=1), Granted)


def test_takes_from_many_threads_never_pass_the_limit(store: Store, tenant: Context, limit: Limit, used: Used):
    limit(per_day=20)
    calls: list[int] = []

    def worker() -> None:
        for _ in range(10):
            answer = take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)
            if isinstance(answer, Granted):
                calls.append(answer.block.calls)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert (sum(calls), used("shop-api")) == (20, {"day": 20})


@pytest.mark.parametrize(("want", "cost"), [(0, 1), (1, 0)])
def test_a_take_of_nothing_is_a_bug(store: Store, tenant: Context, want: int, cost: int):
    with pytest.raises(ValueError, match="at least one"):
        take(store, tenant.tenant_id, "shop-api", "normal", want=want, cost=cost)


# -- giving back ----------------------------------------------------------------


def test_unused_calls_go_back_to_their_window(store: Store, tenant: Context, limit: Limit, used: Used):
    limit(per_minute=100)
    block = granted(take(store, tenant.tenant_id, "shop-api", "normal", want=8, cost=1))

    give_back(store, tenant.tenant_id, block, unused=3)

    assert used("shop-api") == {"minute": 5, "day": 5}


def test_unused_calls_never_go_back_to_a_window_that_has_moved_on(
    store: Store, tenant: Context, limit: Limit, database_url: str, used: Used
):
    limit(per_minute=100)
    block = granted(take(store, tenant.tenant_id, "shop-api", "normal", want=8, cost=1))
    move_back(database_url, tenant, "minute", used=8)

    give_back(store, tenant.tenant_id, block, unused=3)

    assert used("shop-api") == {"minute": 8, "day": 5}


def test_no_more_goes_back_than_the_block_held(store: Store, tenant: Context, used: Used):
    take(store, tenant.tenant_id, "shop-api", "normal", want=2, cost=1)
    block = granted(take(store, tenant.tenant_id, "shop-api", "normal", want=3, cost=1))

    give_back(store, tenant.tenant_id, block, unused=9)

    assert used("shop-api") == {"day": 2}


def test_a_block_all_used_gives_nothing_back(store: Store, tenant: Context, used: Used):
    block = granted(take(store, tenant.tenant_id, "shop-api", "normal", want=3, cost=1))

    give_back(store, tenant.tenant_id, block, unused=0)

    assert used("shop-api") == {"day": 3}


# -- logs -------------------------------------------------------------------------


def test_a_call_that_never_fits_is_logged(
    store: Store, tenant: Context, limit: Limit, caplog: pytest.LogCaptureFixture
):
    limit(per_second=10)

    with caplog.at_level(logging.WARNING, logger="fcon.budgets"):
        take(store, tenant.tenant_id, "shop-api", "high", want=20, cost=20)

    assert (
        f"tenant {tenant.tenant_id}: budget shop-api: a call never fits:"
        " one call counts as 20 and shop-api allows 10 a second"
    ) in caplog.text


def test_a_take_with_room_for_the_call_but_not_a_whole_block_gets_what_is_left(
    store: Store, tenant: Context, limit: Limit, used: Used
):
    """Adversarial round 1, L1-1: else a batch sized to fit its window could never finish its last call."""
    limit(per_day=25)
    for _ in range(12):  # blocks of two calls: a tenth of 25
        take(store, tenant.tenant_id, "shop-api", "high", want=50, cost=1)

    block = granted(take(store, tenant.tenant_id, "shop-api", "high", want=50, cost=1))

    assert (block.calls, used("shop-api")["day"]) == (1, 25)


def test_a_wait_names_the_longest_limited_windows_allowance_as_the_most_work_may_spend_without_progress(
    store: Store, tenant: Context, limit: Limit
):
    """Adversarial round 4, L1-5: calls between two cursors may span many minutes, so a minute's allowance is no bound."""
    limit(per_minute=2, per_day=100)
    for _ in range(2):
        take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)

    answer = take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)

    assert isinstance(answer, MustWait) and (answer.most_calls, answer.most_window) == (100, "day")


def test_a_wait_names_the_calls_the_asking_call_needs_so_the_park_looks_for_room_for_them(
    store: Store, tenant: Context, limit: Limit
):
    """Adversarial round 2, L2-11: a take grants what is left that pays for the call, so the park looks for that."""
    limit(per_day=100)
    for _ in range(10):
        take(store, tenant.tenant_id, "shop-api", "high", want=10, cost=1)

    answer = take(store, tenant.tenant_id, "shop-api", "high", want=10, cost=3)

    assert isinstance(answer, MustWait) and answer.calls == 3
