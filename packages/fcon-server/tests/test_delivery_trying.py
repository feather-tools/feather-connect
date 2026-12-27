"""What a rule or the mass-delete limits would have held of a route's last 7 days (dashboard-pages, design decision 13; #188).

The changes sent are judged by the gate's own rules, each against what was there before it; nothing
is written, and no value of a record is in the answer.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

import pytest
from data_kit import define_also
from delivery_kit import answer, remove_held
from gate_kit import DAY, NO_LIMITS, PRICE_MOVES, NewRoute, Shop, deliver, new_route, prices
from server_kit import Ledger, an_order

from fcon_server.catalog.approval_settings import LooserThanRequiredError
from fcon_server.catalog.known_settings import BadValueError, Kind, UnknownSettingError
from fcon_server.catalog.operator_settings import clear_setting, set_setting
from fcon_server.delivery import listing, sent_before, trying
from fcon_server.delivery.trying import LastWeek, Typed, WouldHold
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

RULE = "approval-rule.price"


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


def name_of(ledger: Ledger) -> str:
    return ledger.run(lambda tx: listing.route_name(tx, ledger.route_id))


def week(ledger: Ledger, setting: str = "", value: str = "") -> LastWeek:
    """The route's last 7 days, with a value tried when given."""
    typed = Typed(setting, value) if setting else None
    return trying.last_week(ledger.store, Caller(ledger.tenant, Role.OPERATOR), name_of(ledger), typed)


def would_hold(ledger: Ledger, value: str, setting: str = RULE) -> WouldHold:
    """What a value typed would have held."""
    tried = week(ledger, setting, value).tried
    assert tried is not None
    return tried.would_hold


def sent(ledger: Ledger, *records: dict[str, object], whole: bool = False) -> None:
    """The orders sent with nothing held, the others of the day deleted when `whole`."""
    ledger.apply(ledger.seal(*records, slices=DAY if whole else None))


def test_a_limit_would_have_held_the_change_that_moved_too_far(warehouse: Ledger):
    sent(warehouse, *prices(o1001="100.00", o1002="50.00"))
    sent(warehouse, *prices(o1001="200.00", o1002="55.00"))

    tried = week(warehouse, RULE, "amount change > 30.0%")

    assert (tried.read, tried.sent) == (4, 4)
    assert tried.tried is not None
    assert (tried.tried.value, tried.tried.would_hold, tried.tried.read_version) == (
        "amount change > 30%",
        WouldHold(1),
        0,
    )
    assert "200.00" not in repr(tried) and "1001" not in repr(tried)


@pytest.mark.parametrize(
    ("rule", "held"),
    [
        ("any new", 3),
        ("any update", 1),
        ("any delete", 1),
        ("amount changes", 1),
        ("amount > 150", 1),
        ("off", 0),
        ("any delete, hold delivery", 1),
        ("amount > 150, hold delivery", 2),
    ],
)
def test_every_kind_of_rule_is_counted_with_all_it_holds(warehouse: Ledger, rule: str, held: int):
    sent(warehouse, *prices(o1001="100.00", o1002="50.00"))
    sent(warehouse, *prices(o1001="200.00", o1003="55.00"))
    sent(warehouse, *prices(o1001="200.00", o1003="55.00"), whole=True)

    assert would_hold(warehouse, rule) == WouldHold(held)


def test_each_common_choice_is_counted_ticked_or_not(warehouse: Ledger):
    sent(warehouse, *prices(o1001="100.00", o1002="50.00"))
    sent(warehouse, *prices(o1001="200.00", o1003="55.00"))
    sent(warehouse, *prices(o1001="200.00", o1003="55.00"), whole=True)

    assert week(warehouse).any_of == {"new": WouldHold(3), "update": WouldHold(1), "delete": WouldHold(1)}


def test_the_fields_the_changes_sent_are_given(warehouse: Ledger):
    assert week(warehouse).fields == frozenset()

    sent(warehouse, *prices(o1001="100.00"))

    assert week(warehouse).fields == {"order_id", "ordered_at", "amount"}


def test_the_fields_sent_are_not_given_to_one_who_may_not_see_personal_data(route: NewRoute):
    orders = route({})
    define_also(orders, person_key="customer")
    sent(orders, *prices(o1001="100.00"))

    assert week(orders).fields is None


def test_a_rule_that_holds_its_group_counts_the_whole_group(route: NewRoute):
    orders = route({"approval-group": "department"})
    records = [
        {**each, "department": name}
        for each, name in zip(prices(o1="1.00", o2="2.00", o3="3.00"), ("dairy", "dairy", "bakery"), strict=True)
    ]
    sent(orders, *records)

    assert would_hold(orders, "amount < 2, hold group") == WouldHold(2)


def test_the_rules_in_force_are_counted_by_name(route: NewRoute):
    orders = route({**PRICE_MOVES, **NO_LIMITS, "approval": "watch"})
    shop = Shop(has={"1001#0": {"amount": "10.00"}})
    deliver(orders, shop, *prices(o1001="10.00"))
    deliver(orders, shop, *prices(o1001="20.00"))

    assert week(orders).rules == {"approval-rule.price-moves": WouldHold(1)}


def test_a_refused_change_counts_and_what_was_there_stays(warehouse: Ledger):
    sent(warehouse, *prices(o1001="100.00"))
    answer(warehouse, warehouse.seal(*prices(o1001="200.00")), "1001")
    sent(warehouse, *prices(o1001="110.00"))

    assert would_hold(warehouse, "amount change > 30%") == WouldHold(1)


@dataclass(frozen=True)
class _At:
    """A moment."""

    at: datetime


def test_what_is_older_is_compared_with_and_not_counted(warehouse: Ledger, database_url: str):
    sent(warehouse, *prices(o1001="100.00"))
    sent(warehouse, *prices(o1001="200.00"))
    newest = "SELECT max(created_at) AS at FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s"
    [second] = warehouse.run(lambda tx: tx.fetch_all(_At, newest))
    a_week_on = Store(OneConnectionEach(database_url, "fcon-test"), FixedClock(second.at + timedelta(days=7)), new_id)

    tried = week(replace(warehouse, store=a_week_on), RULE, "amount change > 30%")

    assert (tried.read, tried.tried and tried.tried.would_hold) == (1, WouldHold(1))


def test_a_change_with_nothing_left_to_compare_with_is_said_not_counted(warehouse: Ledger):
    first = warehouse.seal(*prices(o1001="100.00", o1002="10.00"))
    warehouse.apply(first)
    sent(warehouse, *prices(o1001="200.00"))
    forget = "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    warehouse.run(lambda tx: tx.execute(forget, {"id": first}))

    assert would_hold(warehouse, "amount change > 30%") == WouldHold(0, not_compared=1)
    assert would_hold(warehouse, "amount > 150") == WouldHold(1)


def test_a_look_reads_the_newest_changes_and_says_how_many(warehouse: Ledger, monkeypatch: pytest.MonkeyPatch):
    sent(warehouse, *prices(o1001="100.00", o1002="50.00"))
    sent(warehouse, *prices(o1001="200.00", o1002="55.00"))
    monkeypatch.setattr(trying, "MOST_CHANGES", 3)

    tried = week(warehouse, RULE, "amount change > 30%")

    assert (tried.read, tried.sent, tried.tried and tried.tried.would_hold) == (2, 4, WouldHold(1))

    monkeypatch.setattr(trying, "MOST_CHANGES", 1)
    assert (week(warehouse).read, week(warehouse).sent) == (0, 4)


def test_a_route_that_sent_nothing_would_have_held_nothing(warehouse: Ledger):
    assert week(warehouse) == LastWeek(
        0, 0, {}, WouldHold(0), any_of=dict.fromkeys(("new", "update", "delete"), WouldHold(0))
    )
    assert would_hold(warehouse, "any new") == WouldHold(0)


def test_the_flows_own_precondition_is_counted_as_it_was_judged(route: NewRoute):
    orders = route({"approval-rule.is-odd": "flow code", **NO_LIMITS})
    shop = Shop(says_yes_to=frozenset({"1001"}))
    assert week(orders).rules == {"approval-rule.is-odd": WouldHold(0)}

    deliver(orders, shop, *prices(o1001="1.00", o1002="2.00"))

    assert week(orders).rules == {"approval-rule.is-odd": WouldHold(1)}
    assert would_hold(orders, "flow code", "approval-rule.is-odd") == WouldHold(1)


def test_a_precondition_that_was_not_asked_is_not_known(route: NewRoute):
    orders = route({"approval-rule.is-odd": "flow code", "approval": "never"})
    deliver(orders, Shop(), *prices(o1001="1.00"))

    assert week(orders).rules == {"approval-rule.is-odd": WouldHold(None)}


def test_the_flows_own_precondition_switched_off_still_says_what_it_matched(route: NewRoute):
    orders = route({"approval-rule.is-odd": "flow code", **NO_LIMITS})
    deliver(orders, Shop(says_yes_to=frozenset({"1001"})), *prices(o1001="1.00", o1002="2.00"))
    caller = Caller(orders.tenant, Role.OPERATOR)
    set_setting(orders.store, caller, name_of(orders), "approval-rule.is-odd", "off", protected=False, kind=Kind.ROUTE)

    assert (week(orders).rules, week(orders).flow_code) == ({}, {"is-odd": WouldHold(1)})


# -- the mass-delete limits --------------------------------------------------------------------


def test_the_limits_are_counted_from_what_the_slice_had_then(warehouse: Ledger):
    sent(warehouse, *prices(o1="1.00", o2="1.00", o3="1.00", o4="1.00"))
    sent(warehouse, *prices(o1="1.00", o2="1.00", o3="1.00"), whole=True)  # 1 of 4
    sent(warehouse, *prices(o1="1.00"), whole=True)  # 2 of 3
    sent(warehouse, *prices(o1="1.00", o5="1.00", o6="1.00"))
    limits = {"mass-delete-number": "none", "mass-delete-least": "1", "mass-delete-share": "50%"}
    caller = Caller(warehouse.tenant, Role.OPERATOR)
    for setting, value in limits.items():
        set_setting(warehouse.store, caller, name_of(warehouse), setting, value, protected=False)

    assert week(warehouse).limits == WouldHold(2)
    assert would_hold(warehouse, "20%", "mass-delete-share") == WouldHold(3)
    assert would_hold(warehouse, "none", "mass-delete-share") == WouldHold(0)


def test_a_replaced_slice_waits_whole_with_the_records_left_out(route: NewRoute):
    archive = route({"mass-delete-least": "1"}, write_mode="replace_slice")
    sent(archive, *prices(o1="1.00", o2="1.00", o3="1.00"))
    sent(archive, *prices(o1="1.00", o4="1.00"), whole=True)

    assert would_hold(archive, "50%", "mass-delete-share") == WouldHold(4)  # what was sent, and the two left out
    assert would_hold(archive, "amount < 2") == WouldHold(3 + 4)
    assert would_hold(archive, "any delete") == WouldHold(4)
    assert would_hold(archive, "amount changes") == WouldHold(0)


def test_a_delete_sent_to_a_replaced_slice_is_counted_and_the_record_gone(
    route: NewRoute, monkeypatch: pytest.MonkeyPatch
):
    archive = route({}, write_mode="replace_slice")
    sent(archive, an_order(1001), an_order(1002))
    remove_held(archive, "1001")
    sent(archive, an_order(1001), an_order(1002), an_order(1003), whole=True)

    assert would_hold(archive, "any delete") == WouldHold(1)
    assert would_hold(archive, "any new") == WouldHold(2 + 3)  # 1001 again and 1003, and all that go with them

    monkeypatch.setattr(sent_before, "MOST_BLOCKS", 0)
    monkeypatch.setattr(trying, "MOST_CHANGES", 4)
    assert would_hold(archive, "amount changes") == WouldHold(0, not_compared=3)


def test_a_replacement_whose_slice_is_not_known_is_said_not_counted(route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    archive = route({"mass-delete-least": "1"}, write_mode="replace_slice")
    sent(archive, *prices(o1="1.00", o2="1.00"))
    sent(archive, *prices(o1="1.50"), whole=True)
    sent(archive, *prices(o1="1.60"), whole=True)
    monkeypatch.setattr(trying, "MOST_CHANGES", 2)
    monkeypatch.setattr(sent_before, "MOST_BLOCKS", 0)

    assert would_hold(archive, "50%", "mass-delete-share") == WouldHold(0, not_compared=1)
    assert would_hold(archive, "amount changes") == WouldHold(1, not_compared=1)


def test_a_slice_read_in_part_is_not_known_until_it_is_replaced_again(route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    archive = route({"mass-delete-least": "1", "batch-size": "1"}, write_mode="replace_slice")
    sent(archive, *prices(o1="1.00", o2="1.00"))
    sent(archive, *prices(o1="1.50"), whole=True)
    sent(archive, *prices(o3="1.50"), whole=True)
    monkeypatch.setattr(trying, "MOST_CHANGES", 3)

    assert would_hold(archive, "50%", "mass-delete-share") == WouldHold(2, not_compared=2)


# -- what is refused ---------------------------------------------------------------------------


def test_a_value_typed_is_checked_as_it_would_be_to_save_it(route: NewRoute):
    orders = route(
        {**PRICE_MOVES, "mass-delete-number": "10"},
        approval_required={"rules": ["price-moves"], "mass_delete": True},
    )
    for setting, value, refusal in (
        (RULE, "amount moves a lot", BadValueError),
        (RULE, "flow code", BadValueError),
        ("approval-rule.price-moves", "amount change > 50%", LooserThanRequiredError),
        ("mass-delete-number", "11", LooserThanRequiredError),
        ("tries", "8", UnknownSettingError),
        ("approval-rule.Price", "any new", UnknownSettingError),
    ):
        with pytest.raises(refusal):
            week(orders, setting, value)

    assert would_hold(orders, "9", "mass-delete-number") == WouldHold(0)


def test_a_value_tried_is_not_kept_and_says_the_version_to_save_it_at(warehouse: Ledger):
    caller, name = Caller(warehouse.tenant, Role.OPERATOR), name_of(warehouse)
    set_setting(warehouse.store, caller, name, RULE, "any new", protected=False, kind=Kind.ROUTE)
    clear_setting(warehouse.store, caller, name, RULE, protected=False, kind=Kind.ROUTE)

    tried = week(warehouse, RULE, "any new")

    assert tried.tried is not None and tried.tried.read_version == 2
    assert week(warehouse).rules == {}


def test_a_viewer_is_refused_and_an_unknown_or_another_tenants_route_is_not_found(warehouse: Ledger):
    name = name_of(warehouse)
    with pytest.raises(NotAllowedError):
        trying.last_week(warehouse.store, Caller(warehouse.tenant, Role.VIEWER), name, None)
    with pytest.raises(NotFoundError):
        trying.last_week(warehouse.store, Caller(warehouse.tenant, Role.OPERATOR), "no.route", None)
    elsewhere = Caller(replace(warehouse.tenant, tenant_id="elsewhere"), Role.OPERATOR)
    with pytest.raises(NotFoundError):
        trying.last_week(warehouse.store, elsewhere, name, None)


def test_a_record_split_into_pieces_is_judged_piece_by_piece(route: NewRoute):
    orders = route(NO_LIMITS)
    shop = Shop(shape_of=lambda each: [replace(each, change_id=f"{each.key}#{at}") for at in (0, 1)])
    deliver(orders, shop, an_order(1001, amount="5.00"))

    assert would_hold(orders, "any new") == WouldHold(2)


def test_a_delivery_all_of_which_waits_has_no_answer_to_count(route: NewRoute):
    orders = route({"approval": "every-record", "approval-rule.high": "amount > 100"})
    deliver(orders, Shop(), an_order(1001), an_order(1002, amount="200.00"))

    assert week(orders).sent == 0
    assert would_hold(orders, "amount > 1") == WouldHold(0)


def test_no_run_of_limits_finds_a_value_for_one_who_may_not_see_personal_data(route: NewRoute):
    orders = route({**PRICE_MOVES, "approval-rule.unit": "amount changes"})
    define_also(orders, person_key="customer")
    sent(orders, *prices(o1001="73421.50"))

    limits = [would_hold(orders, f"amount {side} 73421.4") for side in (">", "<", "change >")]
    reader = replace(Caller(orders.tenant, Role.OPERATOR), may_see_personal_data=True)
    seen = trying.last_week(orders.store, reader, name_of(orders), Typed(RULE, "amount > 73421.4"))

    assert limits == [WouldHold(None, is_withheld=True)] * 3
    assert week(orders).rules == {
        "approval-rule.price-moves": WouldHold(None, is_withheld=True),
        "approval-rule.unit": WouldHold(0),
    }
    assert would_hold(orders, "any new") == WouldHold(1)
    assert would_hold(orders, "10", "mass-delete-number") == WouldHold(0)
    assert seen.tried is not None and seen.tried.would_hold == WouldHold(1)


def test_a_rule_about_a_field_no_change_sends_is_told(warehouse: Ledger):
    assert would_hold(warehouse, "AMOUNT changes") == WouldHold(0)  # nothing sent says nothing of a field

    sent(warehouse, *prices(o1001="100.00"))

    assert would_hold(warehouse, "AMOUNT changes") == WouldHold(0, is_unseen=True)
    assert would_hold(warehouse, "amount changes") == WouldHold(0)


def test_a_slice_replaced_whose_records_are_not_known_is_not_compared_by_a_field_it_clears(route: NewRoute):
    orders = route(NO_LIMITS, write_mode="replace_slice")
    sent(orders, *prices(o1001="100.00"), whole=True)
    sent(orders, *prices(o1001="110.00"), whole=True)
    forget = "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    orders.run(lambda tx: tx.execute(forget, {"id": orders.deliveries()[0]}))

    assert would_hold(orders, "colour changes") == WouldHold(0, not_compared=1, is_unseen=True)
