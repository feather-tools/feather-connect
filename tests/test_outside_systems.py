"""The shop and the warehouse outside the hub (scripts/outside_systems.py): what they answer, what they note, and what they hold.

Each route of the warehouse recognises a repeat in its own way, and one that recognises none shows that a test would notice a double.
"""

import http.client
import json
import threading
import urllib.request
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from outside_systems import Effect, Kind, NotSeenError, OutsideSystems, Way, backwards, doubled


@pytest.fixture
def outside() -> Iterator[OutsideSystems]:
    with OutsideSystems().running() as systems:
        yield systems


def ask(outside: OutsideSystems, path: str, **asked: object) -> Any:
    request = urllib.request.Request(outside.url + path, data=json.dumps(asked).encode())  # noqa: S310  # its own local server
    with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310  # the same
        return json.loads(answer.read())


def an_upsert(key: int, version: int, *, block: str = "b1") -> dict[str, object]:
    return {
        "change_id": f"{key}#0",
        "idem_key": f"{block}/{key}#0",
        "op": "upsert",
        "key": str(key),
        "record": {"id": key, "version": version},
    }


def a_delete(key: int) -> dict[str, object]:
    """A delete, which carries the order as it was at version 1."""
    return {**an_upsert(key, 1, block="b9"), "op": "delete"}


class TestTheShop:
    def test_each_change_gets_the_next_number(self, outside: OutsideSystems):
        outside.change({"id": 1}, {"id": 2})

        [changed] = outside.change({"id": 1, "price": 5})

        assert changed == {"id": 1, "price": 5, "version": 3}
        assert outside.orders() == {"1": changed, "2": {"id": 2, "version": 2}}

    def test_it_lists_its_orders_in_pages_by_key(self, outside: OutsideSystems):
        outside.change(*({"id": each} for each in range(1, 5_002)))

        first, second = ask(outside, "/shop/list", after=0), ask(outside, "/shop/list", after=5_000)
        small = ask(outside, "/shop/list", after=7, limit=2)

        assert (len(first["orders"]), first["last"]) == (5_000, False)
        assert ([each["id"] for each in second["orders"]], second["last"]) == ([5_001], True)
        assert ([each["id"] for each in small["orders"]], small["last"]) == ([8, 9], False)

    def test_it_gives_what_changed_after_a_number_in_a_plain_address_too(self, outside: OutsideSystems):
        outside.change({"id": 1}, {"id": 2}, {"id": 1})

        with urllib.request.urlopen(outside.url + "/shop/changes?after=2", timeout=10) as answer:  # noqa: S310  # the same
            page = json.loads(answer.read())

        assert page == {"orders": [{"id": 1, "version": 3}], "last": True}

    def test_a_fetch_leaves_out_an_order_it_deleted(self, outside: OutsideSystems):
        outside.change({"id": 1}, {"id": 2})
        outside.remove(1)

        assert ask(outside, "/shop/fetch", keys=["1", "2"]) == [{"id": 2, "version": 2}]

    def test_a_page_of_a_slow_shops_list_takes_its_time(self):
        with OutsideSystems(page_delay_s=0.01).running() as outside:
            assert ask(outside, "/shop/list", after=0) == {"orders": [], "last": True}


class TestTheWarehouse:
    @pytest.mark.parametrize(
        ("way", "effects"), [("key", 1), ("idempotency_key", 1), ("our_id", 1), ("search", 2), ("nothing", 2)]
    )
    def test_a_change_sent_twice_takes_effect_as_its_route_recognises_repeats(
        self, outside: OutsideSystems, way: Way, effects: int
    ):
        outside.recognises("till", way)

        for _ in range(2):
            ask(outside, "/warehouse/till/write", changes=[an_upsert(1, 1)])

        assert len(outside.effects("till")) == effects
        assert len(doubled(outside.effects())) == effects - 1

    def test_the_same_values_sent_anew_take_effect_again(self, outside: OutsideSystems):
        for block in ("b1", "b2"):
            ask(outside, "/warehouse/till/write", changes=[an_upsert(1, 1, block=block)])

        assert len(doubled(outside.effects("till"))) == 1
        assert len(outside.requests("write", "till")) == 2

    def test_it_says_which_changes_it_had(self, outside: OutsideSystems):
        ask(outside, "/warehouse/till/write", changes=[an_upsert(1, 1)])

        said = ask(outside, "/warehouse/till/write", changes=[an_upsert(1, 1), an_upsert(2, 2)])

        assert said == {"1#0": "repeat", "2#0": "applied"}
        assert outside.records("till") == {"1": {"id": 1, "version": 1}, "2": {"id": 2, "version": 2}}

    def test_it_takes_no_change_of_an_order_it_refuses(self, outside: OutsideSystems):
        outside.refuse("till", 1)
        refused = ask(outside, "/warehouse/till/write", changes=[an_upsert(1, 1)])

        outside.refuse("till")

        assert (refused, outside.effects()) == ({"1#0": "refused"}, [])
        assert ask(outside, "/warehouse/till/write", changes=[an_upsert(1, 1)]) == {"1#0": "applied"}

    @pytest.mark.parametrize("way", ["key", "idempotency_key", "our_id", "search"])
    def test_a_delete_takes_effect_once(self, outside: OutsideSystems, way: Way):
        outside.recognises("till", way)
        ask(outside, "/warehouse/till/write", changes=[an_upsert(1, 1)])

        said = [ask(outside, "/warehouse/till/write", changes=[a_delete(1)]) for _ in range(2)]

        assert said == [{"1#0": "applied"}, {"1#0": "repeat"}]
        assert outside.records("till") == {}

    def test_a_delete_of_an_order_the_shop_removed_carries_its_removal(self, outside: OutsideSystems):
        [order] = outside.change({"id": 1})
        ask(outside, "/warehouse/till/write", changes=[an_upsert(1, order["version"])])
        outside.remove(1)

        ask(outside, "/warehouse/till/write", changes=[a_delete(1)])

        assert [each.removed for each in outside.effects()] == [None, order["version"] + 1]

    def test_a_search_finds_what_was_posted_unless_it_shows_late(self, outside: OutsideSystems):
        outside.recognises("sap", "search", shows_late=True)
        ask(outside, "/warehouse/sap/write", changes=[an_upsert(1, 1)])
        before = ask(outside, "/warehouse/sap/find", id="1#0")

        outside.show("sap")

        assert (before, ask(outside, "/warehouse/sap/find", id="1#0")) == (False, True)

    def test_it_says_what_it_holds_and_takes_a_piece_out_once(self, outside: OutsideSystems):
        ask(outside, "/warehouse/till/write", changes=[an_upsert(1, 1)])
        held = ask(outside, "/warehouse/till/current", ids=["1#0", "2#0"])

        said = [ask(outside, "/warehouse/till/reverse", changes=[an_upsert(1, 1)]) for _ in range(2)]

        assert held == {"1#0": {"id": 1, "version": 1}, "2#0": None}
        assert said == [{"1#0": "applied"}, {"1#0": "repeat"}]
        assert [(each.op, each.version) for each in outside.effects(key=1)] == [("upsert", 1), ("reverse", None)]


class TestHolding:
    def test_a_held_request_is_acted_on_once_let_go(self, outside: OutsideSystems):
        outside.hold("write")
        sender = in_background(outside, "write")
        outside.wait_held("write")
        before = outside.effects()

        outside.let_go("write")
        sender.join(10)

        assert (before, len(outside.effects())) == ([], 1)

    def test_a_request_held_after_it_was_acted_on_has_taken_effect(self, outside: OutsideSystems):
        outside.hold("write", "after")
        sender = in_background(outside, "write")
        outside.wait_held("write")

        assert len(outside.effects()) == 1
        outside.drop("write")
        sender.join(10)

    def test_a_dropped_request_never_takes_effect_and_gets_no_answer(self, outside: OutsideSystems):
        outside.hold("write")
        failed: list[Exception] = []
        sender = in_background(outside, "write", failed)
        outside.wait_held("write")

        outside.drop()
        sender.join(10)

        assert isinstance(failed[0], http.client.RemoteDisconnected)
        assert outside.effects() == []

    def test_only_the_requests_asked_for_are_held(self, outside: OutsideSystems):
        outside.hold("write", skip=1, most=1)
        ask(outside, "/warehouse/till/write", changes=[an_upsert(1, 1)])
        sender = in_background(outside, "write")
        outside.wait_held("write")

        ask(outside, "/warehouse/till/write", changes=[an_upsert(3, 3)])

        outside.let_go("write")
        sender.join(10)
        assert [each.key for each in outside.effects()] == ["1", "3", "2"]

    def test_a_wait_for_a_request_that_never_comes_says_so(self, outside: OutsideSystems):
        outside.hold("write")

        with pytest.raises(NotSeenError, match=r"no write request came within 0 s \(0 of 1\)"):
            outside.wait_held("write", timeout_s=0.01)

    def test_a_test_can_wait_for_anything_of_its_own(self, outside: OutsideSystems):
        in_background(outside, "write").join(10)

        outside.wait_for(lambda: bool(outside.effects()), "a change")
        with pytest.raises(NotSeenError, match="waited 0 s for a second change"):
            outside.wait_for(lambda: len(outside.effects()) == 2, "a second change", timeout_s=0.01)


def in_background(outside: OutsideSystems, kind: Kind, failed: list[Exception] | None = None) -> threading.Thread:
    """Sends the change 2 on a thread of its own, noting how it failed."""

    def send() -> None:
        try:
            ask(outside, f"/warehouse/till/{kind}", changes=[an_upsert(2, 2)])
        except (OSError, http.client.HTTPException) as err:
            if failed is not None:
                failed.append(err)

    sender = threading.Thread(target=send)
    sender.start()
    return sender


def test_an_error_of_its_own_is_said_and_a_sender_gone_is_not(
    outside: OutsideSystems, capfd: pytest.CaptureFixture[str]
):
    with pytest.raises(http.client.RemoteDisconnected):
        ask(outside, "/shop/list")  # a question left out: the test's own mistake

    outside.hold("write", "after")
    gone = http.client.HTTPConnection(outside.url.removeprefix("http://"))
    gone.request("POST", "/warehouse/till/write", json.dumps({"changes": [an_upsert(1, 1)]}))
    outside.wait_held("write")
    gone.close()
    outside.let_go("write")

    ask(outside, "/shop/list", after=0)
    said = capfd.readouterr().err
    assert "KeyError: 'after'" in said


def an_effect(key: str, version: int | None, route: str = "till") -> Effect:
    return Effect(route, key, "upsert" if version else "delete", version, 1, 0.0)


def test_a_double_is_the_same_change_of_the_same_order_in_the_same_route():
    effects = [
        an_effect("1", 1),
        an_effect("1", 1, "shelf"),
        an_effect("1", 2),
        an_effect("1", None),
        an_effect("1", 1),
    ]

    assert doubled(effects) == [effects[-1]]


def test_a_change_after_a_newer_one_of_its_order_went_backwards():
    effects = [an_effect("1", 2), an_effect("2", 1), an_effect("1", None), an_effect("1", 1), an_effect("1", 3)]

    assert backwards(effects) == [effects[3]]


def test_a_change_older_than_a_removal_that_lands_after_its_delete_went_backwards():
    removal = replace(an_effect("1", None), removed=5)
    effects = [an_effect("1", 3), removal, an_effect("1", 4), an_effect("1", 6)]

    assert backwards(effects) == [effects[2]]
