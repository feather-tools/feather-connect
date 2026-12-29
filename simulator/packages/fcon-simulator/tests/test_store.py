"""Tests of the state kept in SQLite (fcon_simulator.store; design decision 3, task 3.9).

Every change a system's state makes is written to the file in the same step; a new state on the
same file takes up what the last one held; reset clears it and writes the starting set; a module
keeps values of its own; a file in use, or of another version, is refused.
"""

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from shop_system import START, Clock

from fcon_simulator import state as state_module
from fcon_simulator.app import build_app
from fcon_simulator.kit import SimulatedSystem, SystemState
from fcon_simulator.state import MAX_CALLS, MAX_EVENTS, Call, Event, Kept, Mix, Setting
from fcon_simulator.store import SCHEMA_VERSION, Store, StoreError


@pytest.fixture
def store(tmp_path: Path):
    store = Store(str(tmp_path / "simulator.sqlite3"))
    yield store
    store.close()


def again(shop: SimulatedSystem, store: Store, clock: Clock) -> SystemState:
    """A new state of the shop on the same file: what the simulator has after a restart."""
    return SystemState(shop, seed=7, clock=clock, store=store)


def test_a_system_the_file_does_not_hold_starts_from_its_starting_set_and_is_written(
    shop: SimulatedSystem, store: Store, clock: Clock
):
    SystemState(shop, seed=7, clock=clock, store=store)

    assert store.holds("shop")
    assert [entry["code"] for entry in again(shop, store, clock).entries("products")] == ["P-1", "P-2"]


def test_entries_added_changed_and_deleted_are_there_after_a_restart(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    clock.advance(10)
    state.add("products", {"code": "P-3", "name": "Mug", "price": "8"})
    state.change("products", "P-1", {"price": "31.50"})
    state.delete("products", "P-2")

    restarted = again(shop, store, clock)

    assert restarted.entries("products") == [
        {"code": "P-1", "name": "Kettle", "price": "31.50"},
        {"code": "P-3", "name": "Mug", "price": "8.00"},
    ]
    assert restarted.served("products", changed_since=clock() - timedelta(seconds=5)) == restarted.entries("products")
    assert [deletion.key for deletion in restarted.deletions("products", since=clock() - timedelta(seconds=5))] == [
        "P-2"
    ]


def test_a_key_rewritten_is_there_after_a_restart_under_its_new_key(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.rewrite_key("products", "P-1", {"code": "P-9"})

    restarted = again(shop, store, clock)

    assert restarted.keys("products") == ["P-2", "P-9"]
    assert [deletion.key for deletion in restarted.deletions("products", since=clock() - timedelta(1))] == ["P-1"]


def test_an_entry_added_again_after_a_delete_is_no_longer_a_deletion(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.delete("products", "P-1")
    state.add("products", {"code": "P-1", "name": "Kettle", "price": "30"})

    assert again(shop, store, clock).deletions("products", since=clock() - timedelta(1)) == []


def test_a_received_entry_forgotten_is_gone_after_a_restart(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, clock=clock, store=store)
    state.receive("orders", {"code": "O-1", "quantity": 3})
    state.forget_received("orders", "O-1")

    assert again(shop, store, clock).received("orders") == []


def test_what_was_sent_the_mode_the_scenarios_the_calls_and_the_count_made_are_there_after_a_restart(
    shop: SimulatedSystem, store: Store, clock: Clock
):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.receive("orders", {"code": "O-1", "quantity": 3})
    state.set_mode("automatic", Mix(interval_seconds=2, adds=3, changes=0, deletes=1))
    state.set_scenario("failed-call", Setting(on=True, share=40))
    state.log_call(
        Call(
            clock(),
            "GET",
            "/products",
            200,
            "OK",
            4,
        )
    )
    state.log_call(Call(clock(), "PUT", "/orders/O-1", 500, "Failed call", 2))
    state.next_number()
    state.next_number()

    restarted = again(shop, store, clock)

    assert restarted.received("orders") == [{"code": "O-1", "quantity": 3}]
    assert (restarted.mode, restarted.mix) == ("automatic", Mix(interval_seconds=2, adds=3, changes=0, deletes=1))
    assert restarted.setting("failed-call") == Setting(on=True, share=40)
    assert restarted.setting("refused-call") == Setting()
    assert [(call.method, call.status) for call in restarted.calls()] == [("PUT", 500), ("GET", 200)]
    assert restarted.next_number() == 3


def test_the_file_keeps_only_the_last_calls(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    for number in range(MAX_CALLS + 5):
        state.log_call(Call(clock(), "GET", f"/products?n={number}", 200, "OK", 1))

    calls = again(shop, store, clock).calls()

    assert len(calls) == MAX_CALLS
    assert calls[0].path == f"/products?n={MAX_CALLS + 4}"
    assert calls[-1].path == "/products?n=5"


def test_revisions_go_on_from_the_last_one_given_after_a_restart(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.change("products", "P-1", {"price": "31.50"})
    state.delete("products", "P-1")
    before = state.revision("products", "P-2")

    restarted = again(shop, store, clock)
    restarted.add("products", {"code": "P-1", "name": "Kettle", "price": "30"})

    assert restarted.revision("products", "P-2") == before
    assert restarted.revision("products", "P-1") == 4  # 1 and 2 the starting set, 3 the change, then this add


def test_the_events_sent_and_the_headers_of_each_call_are_there_after_a_restart(
    shop: SimulatedSystem, store: Store, clock: Clock
):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.log_call(Call(clock(), "GET", "/products", 200, "OK", 4, {"x-csrf-token": "Fetch"}))
    state.log_event(Event(clock(), "price.changed", "P-1", "202 Accepted"))
    state.log_event(Event(clock(), "price.changed", "P-2", "not sent: no webhook address"))

    restarted = again(shop, store, clock)

    assert restarted.calls()[0].headers == {"x-csrf-token": "Fetch"}
    assert [(event.key, event.answer) for event in restarted.events()] == [
        ("P-2", "not sent: no webhook address"),
        ("P-1", "202 Accepted"),
    ]


def test_the_file_keeps_only_the_last_events(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    for number in range(MAX_EVENTS + 3):
        state.log_event(Event(clock(), "price.changed", f"P-{number}", "202 Accepted"))

    events = again(shop, store, clock).events()

    assert len(events) == MAX_EVENTS
    assert (events[0].key, events[-1].key) == (f"P-{MAX_EVENTS + 2}", "P-3")


def test_reset_clears_what_the_file_held_and_writes_the_starting_set(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.delete("products", "P-1")
    state.receive("orders", {"code": "O-1", "quantity": 3})
    state.set_scenario("failed-call", Setting(on=True))
    state.keep("sign-ins", "token-1", {"expires": "later"})
    state.reset()

    restarted = again(shop, store, clock)

    assert restarted.keys("products") == ["P-1", "P-2"]
    assert restarted.received("orders") == []
    assert restarted.setting("failed-call") == Setting()
    assert restarted.kept("sign-ins") == {}


def test_a_module_keeps_values_of_its_own_and_forgets_them(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.keep("sign-ins", "token-1", {"expires": "2027-01-31T09:00:00+00:00"})
    state.keep("sign-ins", "token-2", {"expires": "2027-01-31T10:00:00+00:00"})
    state.forget("sign-ins", "token-1")

    assert again(shop, store, clock).kept("sign-ins") == {"token-2": {"expires": "2027-01-31T10:00:00+00:00"}}
    assert state.kept("nothing kept") == {}


def test_two_systems_on_one_file_keep_their_own_state(shop: SimulatedSystem, store: Store, clock: Clock):
    other = SimulatedSystem(name="other-shop", title="Other shop", serves=shop.serves, routes=shop.routes)
    SystemState(shop, seed=7, clock=clock, store=store).delete("products", "P-1")
    SystemState(other, seed=7, clock=clock, store=store).add("products", {"code": "X", "name": "X", "price": "1"})

    assert again(shop, store, clock).keys("products") == ["P-2"]
    assert SystemState(other, seed=7, clock=clock, store=store).keys("products") == ["X"]


def test_a_scenario_a_system_no_longer_declares_is_left_out_when_the_file_is_read(
    shop: SimulatedSystem, store: Store, clock: Clock
):
    SystemState(shop, seed=7, clock=clock, store=store).set_scenario("failed-call", Setting(on=True))
    with store.changes():
        store.put_setting("shop", "gone-scenario", Setting(on=True))

    restarted = again(shop, store, clock)

    assert restarted.setting("failed-call") == Setting(on=True)


def save_an_entry_of_a_kind_no_longer_declared(store: Store, clock: Clock) -> None:
    """Write an entry of a kind the shop no longer serves, as an older simulator's file would hold it."""
    with store.changes():
        store.put_entry("shop", "invoices", "I-1", Kept({"invoice": "I-1"}, clock(), 1))


def test_a_system_whose_saved_entries_are_of_a_kind_it_no_longer_declares_starts_from_its_starting_set(
    shop: SimulatedSystem, store: Store, clock: Clock
):
    SystemState(shop, seed=7, clock=clock, store=store).add("products", {"code": "P-3", "name": "Mug", "price": "8"})
    save_an_entry_of_a_kind_no_longer_declared(store, clock)

    restarted = again(shop, store, clock)

    assert restarted.keys("products") == ["P-1", "P-2"]
    assert sorted(store.load("shop").entries) == ["products"]


def test_a_system_whose_entries_were_all_deleted_stays_empty_after_a_restart(
    shop: SimulatedSystem, store: Store, clock: Clock
):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.delete("products", "P-1")
    state.delete("products", "P-2")

    assert again(shop, store, clock).keys("products") == []


def save_an_old_shaped_product(store: Store, clock: Clock) -> None:
    """Write a product of a shape the shop no longer takes, as an older simulator's file would hold it."""
    with store.changes():
        store.put_entry(
            "shop", "products", "P-9", Kept({"code": "P-9", "name": "Kettle", "price": "a lot"}, clock(), 1)
        )


def test_a_system_whose_saved_entries_no_longer_fit_starts_from_its_starting_set(
    shop: SimulatedSystem, store: Store, clock: Clock
):
    SystemState(shop, seed=7, clock=clock, store=store).add("products", {"code": "P-3", "name": "Mug", "price": "8"})
    save_an_old_shaped_product(store, clock)

    restarted = again(shop, store, clock)

    assert restarted.keys("products") == ["P-1", "P-2"]
    assert sorted(store.load("shop").entries["products"]) == ["P-1", "P-2"]


@pytest.mark.parametrize("save_old_data", [save_an_old_shaped_product, save_an_entry_of_a_kind_no_longer_declared])
def test_a_system_whose_saved_entries_no_longer_fit_says_so_once_in_the_log(
    shop: SimulatedSystem,
    store: Store,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
    save_old_data: Callable[[Store, Clock], None],
):
    SystemState(shop, seed=7, clock=clock, store=store)
    save_old_data(store, clock)

    with caplog.at_level(logging.WARNING, logger="fcon_simulator.state"):
        again(shop, store, clock)

    assert len(caplog.messages) == 1
    assert caplog.messages[0].startswith(
        "simulator shop: Shop's saved data was from an older version of the simulator"
        " and was replaced by its starting set ("
    )


def test_another_system_keeps_its_saved_data_when_one_starts_afresh(shop: SimulatedSystem, store: Store, clock: Clock):
    other = SimulatedSystem(name="other-shop", title="Other shop", serves=shop.serves, routes=shop.routes)
    SystemState(shop, seed=7, clock=clock, store=store)
    SystemState(other, seed=7, clock=clock, store=store).add("products", {"code": "X", "name": "X", "price": "1"})
    save_an_old_shaped_product(store, clock)

    again(shop, store, clock)

    assert SystemState(other, seed=7, clock=clock, store=store).keys("products") == ["X"]


def test_a_change_that_fails_partway_leaves_the_file_as_it_was(store: Store, clock: Clock):
    with pytest.raises(RuntimeError), store.changes():
        store.put_entry("shop", "products", "P-1", Kept({"code": "P-1"}, clock(), 1))
        raise RuntimeError("partway")

    assert not store.holds("shop")
    assert store.load("shop").entries == {}


def test_a_change_inside_another_that_fails_leaves_the_file_as_it_was(store: Store, clock: Clock):
    with pytest.raises(RuntimeError), store.changes():
        store.put_entry("shop", "products", "P-1", Kept({"code": "P-1"}, clock(), 1))
        with store.changes():
            store.put_entry("shop", "products", "P-2", Kept({"code": "P-2"}, clock(), 1))
            raise RuntimeError("partway")

    assert store.load("shop").entries == {}


def test_a_file_in_a_folder_that_is_not_there_is_refused(tmp_path: Path):
    with pytest.raises(StoreError, match="cannot be used"):
        Store(str(tmp_path / "no such folder" / "simulator.sqlite3"))


def test_without_a_file_a_module_keeps_its_values_in_memory(state: SystemState):
    state.keep("sign-ins", "token-1", {"expires": "later"})
    state.keep("sign-ins", "token-2", {"expires": "later still"})
    state.forget("sign-ins", "token-1")

    assert state.kept("sign-ins") == {"token-2": {"expires": "later still"}}


def test_a_file_another_simulator_has_open_is_refused(tmp_path: Path):
    path = str(tmp_path / "simulator.sqlite3")
    first = Store(path)
    try:
        with pytest.raises(StoreError, match="in use") as refused:
            Store(path)
        assert "Stop the other simulator" in refused.value.todo
    finally:
        first.close()

    Store(path).close()  # free once the first is closed


def test_a_file_of_another_version_is_refused_saying_to_delete_it(tmp_path: Path):
    path = tmp_path / "simulator.sqlite3"
    with sqlite3.connect(path) as other:
        other.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    other.close()

    with pytest.raises(StoreError, match="version") as refused:
        Store(str(path))

    assert "Delete" in refused.value.todo


def test_a_file_that_is_not_a_database_is_refused(tmp_path: Path):
    path = tmp_path / "simulator.sqlite3"
    path.write_text("not a database", encoding="utf-8")

    with pytest.raises(StoreError, match="cannot be used"):
        Store(str(path))


def test_a_store_in_memory_keeps_nothing_on_disk(shop: SimulatedSystem, clock: Clock, tmp_path: Path):
    store = Store(":memory:")
    SystemState(shop, seed=7, clock=clock, store=store).delete("products", "P-1")

    assert again(shop, store, clock).keys("products") == ["P-2"]
    assert list(tmp_path.iterdir()) == [tmp_path / "starting_set.json"]
    store.close()


def test_the_app_starts_the_timer_of_a_system_left_in_automatic_mode(shop: SimulatedSystem, store: Store, clock: Clock):
    SystemState(shop, seed=7, clock=clock, store=store).set_mode("automatic", Mix(interval_seconds=0.1))
    app = build_app([shop], seed=7, clock=clock, store=store)

    with TestClient(app) as client:
        assert client.app.state.control.timers.running() == ["shop"]  # type: ignore[attr-defined]

    assert app.state.control.timers.running() == []


# -- the flaky calls switch, schema version 3 -------------------------------------------


def test_flaky_calls_switched_off_stay_off_after_a_restart(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.set_scenario("failed-call", Setting(on=True, share=40))
    state.set_flaky(False)

    restarted = again(shop, store, clock)

    assert (restarted.flaky, restarted.setting("failed-call")) == (False, Setting(on=True, share=40))


def test_a_change_of_mode_leaves_the_flaky_calls_switch_as_it_is(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.set_flaky(False)
    state.set_mode("automatic", Mix())

    assert again(shop, store, clock).flaky is False


def test_a_reset_writes_the_flaky_calls_switched_on(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(shop, seed=7, clock=clock, store=store)
    state.set_flaky(False)
    state.reset()

    assert again(shop, store, clock).flaky is True


def test_a_file_of_version_2_is_brought_up_to_version_3_keeping_what_it_held(
    shop: SimulatedSystem, clock: Clock, tmp_path: Path
):
    path = tmp_path / "simulator.sqlite3"
    first = Store(str(path))
    SystemState(shop, seed=7, clock=clock, store=first).delete("products", "P-1")
    first.close()
    with sqlite3.connect(path) as older:  # the file as version 2 wrote it: no flaky calls switch
        older.execute("ALTER TABLE system DROP COLUMN flaky")
        older.execute("PRAGMA user_version = 2")
    older.close()

    store = Store(str(path))
    try:
        restarted = again(shop, store, clock)
        taken_up = restarted.flaky
        restarted.set_flaky(False)
        flaky = again(shop, store, clock).flaky
    finally:
        store.close()

    assert [entry["code"] for entry in restarted.entries("products")] == ["P-2"]
    assert (taken_up, flaky) == (True, False)
    with sqlite3.connect(path) as migrated:
        assert migrated.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,) == (3,)
    migrated.close()


# -- deletions kept only by a system that serves them (design decision 1 of simulator-fixes) --


def test_a_system_that_serves_no_deletions_writes_none_to_the_file(shop: SimulatedSystem, store: Store, clock: Clock):
    state = SystemState(replace(shop, serves_deletions=False), seed=7, clock=clock, store=store)

    state.delete("products", "P-2")

    assert (store.load("shop").deletions, list(store.load("shop").entries["products"])) == ({}, ["P-1"])


def test_a_system_that_serves_no_deletions_drops_those_a_file_holds(shop: SimulatedSystem, store: Store, clock: Clock):
    again(shop, store, clock).delete("products", "P-2")  # written while the shop served them

    restarted = SystemState(replace(shop, serves_deletions=False), seed=7, clock=clock, store=store)

    assert (restarted.deletions("products", START), store.load("shop").deletions) == ([], {})


def test_the_oldest_deletion_past_the_limit_is_dropped_from_the_file(
    shop: SimulatedSystem, store: Store, clock: Clock, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(state_module, "MAX_ENTRIES", 1)
    state = again(shop, store, clock)
    for code in ("P-1", "P-2"):
        clock.advance(10)
        state.delete("products", code)

    assert list(store.load("shop").deletions["products"]) == ["P-2"]


def test_a_deletion_whose_trimming_fails_is_not_in_the_file(
    shop: SimulatedSystem, store: Store, clock: Clock, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(state_module, "MAX_ENTRIES", 1)
    state = again(shop, store, clock)
    state.delete("products", "P-1")

    def fail(*_args: object) -> None:
        raise RuntimeError("partway")

    monkeypatch.setattr(store, "forget_deletion", fail)
    with pytest.raises(RuntimeError):
        state.delete("products", "P-2")

    saved = store.load("shop")
    assert (list(saved.deletions["products"]), list(saved.entries.get("products", {}))) == (["P-1"], ["P-2"])
