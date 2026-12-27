"""Fault tests 12 and 13 (newest-version-wins, design § "The fault tests that prove it"): a complete read's checks.

A comparison whose list lacks records the hub holds asks the shop for each of them by key before
anything is deleted (design decision 7). Test 12: what the shop answers, or doesn't, deletes nothing
but a clear "not there". Test 13: a mass delete checked across several windows of the budget of
the `stock` dataset, whose source spends a call for each batch and one for each key, signed in: a
worker killed, or an access token that expires every few fetches, changes nothing.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fault_kit import Hub, open_hub, order

from fcon_server.store.context import Context
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

LISTED, LACKED, GONE = 1001, 1002, 1003


@pytest.fixture
def hub(
    store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
) -> Iterator[Hub]:
    """The package recorded, its flows on, and orders 1001, 1002 and 1003 held as "new"."""
    with open_hub(store, store_source, tenant, database_url, tmp_path) as opened:
        opened.shop.has({str(key): order(key, "new") for key in (LISTED, LACKED, GONE)})
        opened.push(LISTED, LACKED, GONE)
        opened.run_until_quiet(opened.worker())
        yield opened


def compared(hub: Hub, dataset: str = "orders", ends: str = "succeeded") -> None:
    """A comparison of the dataset runs, and all the work it brings, until none is left: its run `ends` so, no read left open."""
    hub.start_comparison(f"{dataset}-copy")
    hub.run_until_quiet(hub.worker())
    assert (hub.run_states(f"{dataset}-copy")[-1], hub.open_versions(dataset)) == (ends, 0)


# 12. An incomplete list, an error, a time-out and a silent source each delete nothing.


@pytest.mark.parametrize("says", ["busy", "slow", "silent"])
def test_12_a_lacked_order_the_shop_gives_no_clear_answer_for_is_kept(hub: Hub, says: str):
    hub.set("orders", "fetch-time-limit", "1s")
    hub.shop.has({str(LISTED): order(LISTED, "new"), str(LACKED): says, str(GONE): order(GONE, "new")})

    compared(hub)

    assert (hub.kept(LACKED) or {}).get("status") == "new"


def an_incomplete_list(hub: Hub) -> list[int]:
    """The hub holds 150 orders; the shop still has them all, but lists only 10. Gives their keys."""
    keys = list(range(2001, 2151))
    hub.shop.has({str(key): order(key, "new") for key in keys})
    hub.push(*keys)
    hub.run_until_quiet(hub.worker())
    hub.shop.has({str(key): order(key, "new", unlisted=key > 2010) for key in keys})
    return keys


def test_12_an_incomplete_list_deletes_nothing(hub: Hub):
    keys = an_incomplete_list(hub)

    compared(hub, ends="failed")

    assert hub.held(keys) == len(keys)


def test_12_an_incomplete_list_fails_the_read_saying_so(hub: Hub):
    an_incomplete_list(hub)

    compared(hub, ends="failed")

    assert [error for error in hub.errors("seal") + hub.errors("read") if "the source's list is incomplete" in error]


def test_12_an_order_the_shop_always_fails_on_is_kept_while_the_reads_other_changes_and_deletes_are_sealed(hub: Hub):
    hub.set("orders", "fetch-batch-size", "1")  # a batch that fails fails for all its keys: one order a batch
    hub.shop.has({str(LISTED): order(LISTED, "paid"), str(LACKED): "refused"})  # 1003 is gone

    compared(hub)

    kept = [(hub.kept(key) or {}).get("status") for key in (LISTED, LACKED, GONE)]
    assert kept == ["paid", "new", None]


def test_12_an_order_the_shop_refuses_is_set_aside_though_a_later_batch_of_its_request_runs_out_of_time(hub: Hub):
    """Review 2, level 2.3: a failure for good the host reported is kept, whatever stopped its request after."""
    hub.set("orders", "fetch-batch-size", "1")
    hub.set("orders", "fetch-time-limit", "1s")
    # 1002 is asked first, in hash order: refused for good; then 1003, past the request's time
    hub.shop.has({str(LISTED): order(LISTED, "new"), str(LACKED): "refused", str(GONE): "slow"})

    compared(hub)

    assert (len(hub.set_aside(LACKED)), (hub.kept(GONE) or {}).get("status")) == (1, "new")


def test_12_an_order_the_shop_refuses_is_set_aside_though_the_worker_dies_once_it_is_noted(hub: Hub):
    hub.shop.has({str(LISTED): order(LISTED, "new"), str(LACKED): "refused", str(GONE): order(GONE, "new")})
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    dying = hub.worker()
    dying.kill_when(lambda: hub.noted_unanswered(LACKED))  # its no-answer noted, so it is not asked again

    hub.run_next(dying, "read")
    hub.take_over()
    hub.run_until_quiet(hub.worker())

    assert len(hub.set_aside(LACKED)) == 1


# 13. A mass delete checked across six budget windows.

STOCK = list(range(1, 66))  # 65 orders: 5 the shop keeps, 60 it deleted
BATCH = 10  # the stock dataset's fetch batch; a batch costs 11 calls, and a window allows 12


def a_mass_delete(hub: Hub) -> int:
    """The hub holds 65 stock orders, the shop 5 of them, under a budget a window of which pays for one check's batch.

    Gives how many fetches were asked before the comparison.
    """
    hub.shop.has({str(key): order(key, "new") for key in STOCK})
    hub.push(*STOCK, dataset="stock")
    hub.run_until_quiet(hub.worker())
    hub.shop.has({str(key): order(key, "new") for key in STOCK[:5]})
    hub.set("stock", "fetch-batch-size", str(BATCH))
    hub.limit(calls_a_day=BATCH + 2)
    return len(hub.shop.asked("fetch"))


def checked_window_by_window(hub: Hub, *, killed_after: int | None = None, token_expiring: bool = False) -> None:
    """The stock's comparison runs, a window of its budget at a time, until it is sealed.

    A worker is killed once if asked; if `token_expiring`, the access token expires every other
    window, a fetch a window: every few fetches.
    """
    hub.start_comparison("stock-copy")
    for window in range(12):
        worker = hub.worker()
        if window == 1 and killed_after is not None:
            worker.kill_after(killed_after)
        hub.run_until_quiet(worker)
        if hub.run_states("stock-copy")[-1] not in ("queued", "running"):
            assert (hub.run_states("stock-copy")[-1], hub.open_versions("stock")) == ("succeeded", 0)
            return
        if token_expiring and window % 2:
            hub.expire_token()
        hub.take_over()
        hub.next_window()
    raise AssertionError("the comparison was never sealed")


FAULTS = pytest.mark.parametrize(
    ("killed_after", "token_expiring"),
    [(None, False), (3, False), (None, True)],
    ids=["alive", "a-worker-killed", "a-token-expiring-every-few-fetches"],
)


@FAULTS
def test_13_a_mass_delete_checked_across_budget_windows_asks_for_no_answered_key_again(
    hub: Hub, killed_after: int | None, token_expiring: bool
):
    before = a_mass_delete(hub)

    checked_window_by_window(hub, killed_after=killed_after, token_expiring=token_expiring)

    asked = [key for keys in hub.shop.asked("fetch")[before:] for key in keys or []]
    assert sorted(asked, key=int) == [str(key) for key in STOCK[5:]]


@FAULTS
def test_13_a_mass_delete_checked_across_budget_windows_is_sealed_in_one_version(
    hub: Hub, killed_after: int | None, token_expiring: bool
):
    a_mass_delete(hub)

    checked_window_by_window(hub, killed_after=killed_after, token_expiring=token_expiring)

    assert hub.deleted_by_version("stock") == [len(STOCK) - 5]


def test_13_checks_that_fail_for_now_in_every_window_end_keeping_their_records(hub: Hub):
    stock = [1, 2, 3]
    hub.shop.has({str(key): order(key, "new") for key in stock})
    hub.push(*stock, dataset="stock")
    hub.run_until_quiet(hub.worker())
    hub.shop.has({"1": order(1, "new"), "2": "busy", "3": "busy"})  # 2 and 3 lacked, and the shop is busy for them
    hub.set("stock", "fetch-batch-size", "1")
    hub.limit(calls_a_day=3)  # a window pays for the list and one batch: the second batch always waits

    checked_window_by_window(hub)

    assert hub.held(stock, dataset="stock") == len(stock)


def test_13_an_incomplete_list_judged_after_a_crash_cut_its_sample_still_fails(hub: Hub):
    an_incomplete_list(hub)
    hub.set("orders", "fetch-batch-size", "10")  # answers stored ten at a time
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    killed = hub.worker()
    killed.kill_when(lambda: 0 < hub.answers() < 100)  # mid-way through its sample
    hub.run_next(killed, "read")
    sampled = hub.answers()
    hub.take_over()

    hub.run_until_quiet(hub.worker())

    incomplete = [error for error in hub.errors("read") if "the source's list is incomplete" in error]
    assert (0 < sampled < 100, len(hub.shop.asked("list")), len(incomplete)) == (True, 1, 1)
