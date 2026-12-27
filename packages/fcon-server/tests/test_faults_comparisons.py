"""Fault tests 1 to 7 (newest-version-wins, design § "The fault tests that prove it"): a comparison beside events.

Each test holds the shop's answers (`fault_kit.Shop`) so a comparison's list, its checks and an
event's fetch overlap in the order it names, then runs the hub's work through the worker's own
entry points and looks at what the hub keeps. The hub holds order 1001 as "new" before each story.

Each test marked expected to fail names the task that turns it green.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fault_kit import Background, Hub, open_hub, order

from fcon_server.store.context import Context
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

ORDER = 1001
MADE = 1002  # an order the hub never held, or one the shop makes during the story


@pytest.fixture
def hub(
    store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
) -> Iterator[Hub]:
    """The package recorded, its flows on, and order 1001 held as "new"."""
    with open_hub(store, store_source, tenant, database_url, tmp_path) as opened:
        opened.seal_order(ORDER, "new")
        yield opened


def comparison_lists(hub: Hub, shop_has: dict[str, object]) -> Background:
    """A comparison whose list has read what the shop has, its answer held back; its read goes on in the background."""
    hub.shop.has(shop_has)
    hub.shop.hold("list")
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    reading = hub.background(lambda: hub.run_next(hub.worker(), "read"))
    hub.shop.wait_asked("list")
    return reading


def event_seals(hub: Hub, shop_has: dict[str, object], key: int = ORDER) -> None:
    """The shop has this now; an event of order `key` comes, and its event seal runs."""
    hub.shop.has(shop_has)
    hub.push(key)
    hub.run_next(hub.worker(), "event-seal")


def comparison_ends(hub: Hub, reading: Background) -> None:
    """The comparison's list answers, its read ends, and its seal runs."""
    hub.shop.let_go("list")
    reading.join()
    hub.run_next(hub.worker(), "seal")


def statuses(hub: Hub, key: int = ORDER) -> list[object]:
    """Each status order `key` had in the hub, oldest first; None while the hub held none."""
    return [each and each["status"] for each in hub.history(key)]


# 1. A comparison lists "paid", the event's fetch seals "shipped", the comparison seals.


def test_01_a_comparisons_copy_overlapped_by_a_sealed_event_is_in_no_version(hub: Hub):
    reading = comparison_lists(hub, {str(ORDER): order(ORDER, "paid")})
    event_seals(hub, {str(ORDER): order(ORDER, "shipped")})

    comparison_ends(hub, reading)

    assert statuses(hub) == ["new", "shipped"]


def test_01_a_comparisons_copy_overlapped_by_a_sealed_event_is_asked_for_once_more(hub: Hub):
    reading = comparison_lists(hub, {str(ORDER): order(ORDER, "paid")})
    event_seals(hub, {str(ORDER): order(ORDER, "shipped")})

    comparison_ends(hub, reading)

    assert hub.questions(ORDER) == 1


# 2. The price that went 10, 12, 10: the comparison's 12 is never sealed over the 10.


def test_02_a_comparisons_copy_never_wins_over_an_unchanged_answer_given_after_it(hub: Hub):
    hub.seal_order(ORDER, "new", amount=10)
    reading = comparison_lists(hub, {str(ORDER): order(ORDER, "new", amount=12)})
    event_seals(hub, {str(ORDER): order(ORDER, "new", amount=10)})  # unchanged: the hub notes only its tickets

    comparison_ends(hub, reading)
    hub.run_until_quiet(hub.worker())

    assert [each and each.get("amount") for each in hub.history(ORDER)] == [None, 10]


# 3. A comparison lists an order; a fetch finds it gone; it isn't added back, held before or not.


def test_03_an_order_a_fetch_found_gone_is_not_added_back_by_the_comparison_that_listed_it(hub: Hub):
    reading = comparison_lists(hub, {str(ORDER): order(ORDER, "new")})
    event_seals(hub, {})

    comparison_ends(hub, reading)
    hub.run_until_quiet(hub.worker())

    assert statuses(hub) == ["new", None]


def test_03_an_order_never_held_that_a_fetch_found_gone_is_not_added_by_the_comparison_that_listed_it(hub: Hub):
    reading = comparison_lists(hub, {str(ORDER): order(ORDER, "new"), str(MADE): order(MADE, "new")})
    event_seals(hub, {str(ORDER): order(ORDER, "new")}, key=MADE)

    comparison_ends(hub, reading)
    hub.run_until_quiet(hub.worker())

    assert statuses(hub, MADE) == []


# 4. An order made during the comparison, which didn't list it, isn't deleted, nor asked for.


def an_order_made_during_a_comparison(hub: Hub) -> None:
    """A comparison lists order 1001 alone; order 1002 is made and its event sealed; then the comparison ends."""
    reading = comparison_lists(hub, {str(ORDER): order(ORDER, "new")})
    event_seals(hub, {str(ORDER): order(ORDER, "new"), str(MADE): order(MADE, "new")}, key=MADE)
    comparison_ends(hub, reading)
    hub.run_until_quiet(hub.worker())


def test_04_an_order_made_during_a_comparison_that_did_not_list_it_is_kept(hub: Hub):
    an_order_made_during_a_comparison(hub)

    assert statuses(hub, MADE) == [None, "new"]  # none at 1001's first commit


def test_04_an_order_made_during_a_comparison_that_did_not_list_it_is_not_asked_for(hub: Hub):
    an_order_made_during_a_comparison(hub)

    assert [keys for keys in hub.shop.asked("fetch") if keys and str(MADE) in keys] == [[str(MADE)]]  # its event's


def test_04_an_order_found_gone_by_a_check_then_made_again_unusable_is_not_deleted_by_the_older_answer(hub: Hub):
    hub.seal_order(MADE, "new")
    hub.shop.hold("fetch")
    reading = comparison_lists(hub, {str(ORDER): order(ORDER, "new")})  # it lacks 1002: the check asks for it
    hub.shop.let_go("list")
    hub.shop.wait_asked("fetch", 3)  # the check's: "gone", held back; the first two were 1001's and 1002's own seals
    hub.shop.has({str(ORDER): order(ORDER, "new"), str(MADE): order(MADE, "skipped")})  # made again, not usable
    hub.push(MADE)
    sealing = hub.background(lambda: hub.run_next(hub.worker(), "event-seal"))
    hub.shop.wait_asked("fetch", 4)
    hub.shop.let_go("fetch", 4)
    sealing.join()

    hub.shop.let_go("fetch", 3)
    reading.join()
    hub.run_next(hub.worker(), "seal")
    hub.shop.let_all_go()
    hub.run_until_quiet(hub.worker())

    assert statuses(hub, MADE) == [None, "new"]  # none at 1001's first commit


# 5. A block answered before the kept one was asked, but sealed after it, is dropped with no question.


def test_05_a_copy_answered_before_the_kept_one_was_asked_is_dropped_with_no_question(hub: Hub):
    reading = comparison_lists(hub, {str(ORDER): order(ORDER, "paid")})
    hub.shop.let_go("list")
    reading.join()  # answered: its read is done, not yet sealed
    event_seals(hub, {str(ORDER): order(ORDER, "shipped")})

    hub.run_next(hub.worker(), "seal")

    assert (statuses(hub), hub.questions(ORDER)) == (["new", "shipped"], 0)


# 6. The kept record changes after a read found it unchanged, and before that read is sealed.


def found_unchanged_then_changed(hub: Hub) -> None:
    """An event's fetch asks for "shipped", held back; a comparison reads "new", unchanged; then the event is sealed.

    The comparison's read keeps the order's key and fingerprint alone, no record of it: the path
    where the change sealed since is found at the comparison's seal, not at its read.
    """
    hub.shop.has({str(ORDER): order(ORDER, "shipped")})
    hub.shop.hold("fetch")
    hub.push(ORDER)
    sealing = hub.background(lambda: hub.run_next(hub.worker(), "event-seal"))
    hub.shop.wait_asked("fetch", 2)  # the first was the fixture's own seal
    hub.shop.has({str(ORDER): order(ORDER, "new")})
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    hub.run_next(hub.worker(), "read")
    assert hub.candidates("orders") == 0, "the comparison found the order unchanged"
    hub.shop.let_all_go()
    sealing.join()


def test_06_a_record_a_comparison_found_unchanged_keeps_the_change_sealed_since(hub: Hub):
    found_unchanged_then_changed(hub)

    hub.run_next(hub.worker(), "seal")

    assert statuses(hub) == ["new", "shipped"]


def test_06_a_record_found_unchanged_by_an_overlapped_read_and_changed_since_is_asked_for_again(hub: Hub):
    found_unchanged_then_changed(hub)

    hub.run_next(hub.worker(), "seal")

    assert hub.questions(ORDER) == 1


# 7. A record that changes at every fetch waits longer each time and ends set aside.

WAITS_S = [30, 120, 600, 3600]  # design decision 4: 30 seconds, then 2 minutes, 10 minutes and 1 hour


def overtaken(hub: Hub) -> None:
    """Order 1001's event seal fetches it, held back, while a whole comparison is sealed.

    The shop's order is different at every question, so the fetch, overlapped by the comparison's
    seal, is not sure: its event is tried again.
    """
    fetch = len(hub.shop.asked("fetch")) + 1
    hub.shop.hold("fetch")
    sealing = hub.background(lambda: hub.run_next(hub.worker(), "event-seal"))
    hub.shop.wait_asked("fetch", fetch)
    hub.start_comparison()
    for kind in ("plan", "read", "seal"):
        hub.run_next(hub.worker(), kind)
    hub.shop.let_go("fetch", fetch)
    sealing.join()


def overtaken_fetch(hub: Hub) -> float:
    """An overtaken fetch of order 1001 (`overtaken`); gives its event's wait for its next try."""
    overtaken(hub)
    return hub.event_wait_s(ORDER)


def test_07_a_record_that_changes_at_every_fetch_waits_longer_each_time(hub: Hub):
    hub.shop.has({str(ORDER): "changing"})
    hub.push(ORDER)

    waits = [overtaken_fetch(hub) for _ in WAITS_S]

    assert [round(each) for each in waits] == WAITS_S


def test_07_a_record_that_changes_at_every_fetch_ends_set_aside_once_its_retry_for_has_passed(hub: Hub):
    hub.shop.has({str(ORDER): "changing"})
    hub.push(ORDER)
    overtaken_fetch(hub)
    hub.set("orders", "retry-for", "0s")

    overtaken(hub)

    assert [reason for reason in hub.set_aside(ORDER) if "it kept changing while it was read" in reason] != []
