"""Fault tests 12 and 13 (newest-version-wins, design § "The fault tests that prove it"): a complete read's checks.

A comparison whose list lacks records the hub holds asks the shop for each of them by key before
anything is deleted (design decision 7). Test 12: what the shop answers, or doesn't, deletes nothing
but a clear "not there". Test 13: a mass delete checked across several windows of the budget of
the `stock` dataset, whose source spends a call for each batch and one for each key.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fault_kit import Hub, open_hub, order

from fcon_server.store.context import Context
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

LISTED, LACKED, GONE = 1001, 1002, 1003
CHECKS = "task 3.11: a complete read checks what its list lacked"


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


def compared(hub: Hub, dataset: str = "orders") -> None:
    """A comparison of the dataset runs, and all the work it brings, until none is left."""
    hub.start_comparison(f"{dataset}-copy")
    hub.run_until_quiet(hub.worker())


# 12. An incomplete list, an error, a time-out and a silent source each delete nothing.


@pytest.mark.parametrize("says", ["busy", "slow", "silent"])
@pytest.mark.xfail(strict=True, reason=CHECKS)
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


@pytest.mark.xfail(strict=True, reason=CHECKS)
def test_12_an_incomplete_list_deletes_nothing(hub: Hub):
    keys = an_incomplete_list(hub)

    compared(hub)

    assert hub.held(keys) == len(keys)


@pytest.mark.xfail(strict=True, reason=CHECKS + ": the early stop, judged once 100 answers are stored")
def test_12_an_incomplete_list_fails_the_read_saying_so(hub: Hub):
    an_incomplete_list(hub)

    compared(hub)

    assert [error for error in hub.errors("seal") + hub.errors("read") if "the source's list is incomplete" in error]


@pytest.mark.xfail(strict=True, reason=CHECKS + ": what has no answer kept, the rest sealed")
def test_12_an_order_the_shop_always_fails_on_is_kept_while_the_reads_other_changes_and_deletes_are_sealed(hub: Hub):
    hub.shop.has({str(LISTED): order(LISTED, "paid"), str(LACKED): "refused"})  # 1003 is gone

    compared(hub)

    kept = [(hub.kept(key) or {}).get("status") for key in (LISTED, LACKED, GONE)]
    assert kept == ["paid", "new", None]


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


def checked_window_by_window(hub: Hub, *, killed_after: int | None = None) -> None:
    """The stock's comparison runs, a window of its budget at a time, until it is sealed; a worker killed once if asked."""
    hub.start_comparison("stock-copy")
    for window in range(12):
        worker = hub.worker()
        if window == 1 and killed_after is not None:
            worker.kill_after(killed_after)
        hub.run_until_quiet(worker)
        if hub.run_states("stock-copy")[-1] not in ("queued", "running"):
            return
        hub.take_over()
        hub.next_window()
    raise AssertionError("the comparison was never sealed")


@pytest.mark.parametrize("killed_after", [None, 3], ids=["alive", "a-worker-killed"])
@pytest.mark.xfail(strict=True, reason=CHECKS + ", window by window, taken over from what is stored")
def test_13_a_mass_delete_checked_across_budget_windows_asks_for_no_answered_key_again(
    hub: Hub, killed_after: int | None
):
    before = a_mass_delete(hub)

    checked_window_by_window(hub, killed_after=killed_after)

    asked = [key for keys in hub.shop.asked("fetch")[before:] for key in keys or []]
    assert sorted(asked, key=int) == [str(key) for key in STOCK[5:]]


def test_13_a_mass_delete_checked_across_budget_windows_is_sealed_in_one_version(hub: Hub):
    a_mass_delete(hub)

    checked_window_by_window(hub)

    assert hub.deleted_by_version("stock") == [len(STOCK) - 5]


@pytest.mark.xfail(strict=True, reason=CHECKS + ": the sample counted from the stored answers")
def test_13_an_incomplete_list_judged_after_a_crash_cut_its_sample_still_fails(hub: Hub):
    an_incomplete_list(hub)
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    killed = hub.worker()
    killed.kill_after(6)  # mid-way through its first check's answers
    hub.run_next(killed, "read")
    hub.take_over()

    hub.run_until_quiet(hub.worker())

    assert [error for error in hub.errors("read") if "the source's list is incomplete" in error]
