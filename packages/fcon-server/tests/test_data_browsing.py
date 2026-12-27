"""The datasets, their slices and a slice's versions, as the Data pages list them (dashboard-pages; R7.16)."""

from collections.abc import Callable
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from data_kit import DAY_18, mark, name_of, slice_id_of, viewer_of
from server_kit import Ledger, an_order

from fcon_server.data import browsing
from fcon_server.data.browsing import RouteState, datasets_page, slices_page, versions_page
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.tables import SET_ASIDE_RECORD
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


def test_a_dataset_is_listed_with_its_flow_slices_and_last_version(warehouse: Ledger):
    warehouse.read_in(an_order(1001), an_order(1002, day="2026-10-19"))
    warehouse.read_in(an_order(1001, amount="12.00"))
    name = name_of(warehouse)

    shown = datasets_page(warehouse.store, viewer_of(warehouse))

    [line] = shown.datasets
    assert (line.name, line.is_in_code, line.flows, line.slices, line.last_version) == (
        name,
        True,
        [f"{name}-copy"],
        2,
        2,
    )
    assert line.last_changed is not None
    assert shown.next is None


def test_a_dataset_never_read_is_listed_with_no_version(warehouse: Ledger):
    [line] = datasets_page(warehouse.store, viewer_of(warehouse)).datasets

    assert (line.slices, line.last_version, line.last_changed) == (0, None, None)


def test_the_datasets_are_listed_a_page_at_a_time_by_name(
    warehouse: Ledger, new_catalog: Callable[..., object], monkeypatch: pytest.MonkeyPatch
):
    for _ in range(2):
        new_catalog(warehouse.tenant, {})
    monkeypatch.setattr(browsing, "PAGE", 2)

    first = datasets_page(warehouse.store, viewer_of(warehouse))
    second = datasets_page(warehouse.store, viewer_of(warehouse), first.next)

    names = [each.name for each in (*first.datasets, *second.datasets)]
    assert (len(first.datasets), len(names), names) == (2, 3, sorted(set(names)))
    assert second.next is None


def test_another_tenants_datasets_are_not_listed(warehouse: Ledger, new_tenant: Callable[[], Context]):
    stranger = Caller(new_tenant(), Role.VIEWER)

    assert datasets_page(warehouse.store, stranger).datasets == ()
    with pytest.raises(NotFoundError):
        slices_page(warehouse.store, stranger, name_of(warehouse))
    warehouse.read_in(an_order(1001))
    with pytest.raises(NotFoundError):
        versions_page(warehouse.store, stranger, name_of(warehouse), slice_id_of(warehouse))


def test_a_datasets_slices_have_their_business_names_the_newest_period_first(warehouse: Ledger):
    warehouse.read_in(an_order(1001), an_order(1002), an_order(1003, day="2026-10-19"))
    warehouse.read_in(an_order(1001), slices=[DAY_18])  # 1002 is gone

    shown = slices_page(warehouse.store, viewer_of(warehouse), name_of(warehouse))

    assert [(each.name, each.version, each.records) for each in shown.slices] == [
        ("19 Oct 2026", 1, 1),
        ("18 Oct 2026", 2, 1),
    ]
    head = shown.dataset
    assert (head.key, head.split_by, head.connection) == ("order_id", ("day",), None)
    assert head.routes == [name_of(warehouse, warehouse.route_id)]


def test_the_slices_are_listed_a_page_at_a_time(warehouse: Ledger, monkeypatch: pytest.MonkeyPatch):
    days = [str(date(2026, 10, 1) + timedelta(days=each)) for each in range(5)]
    warehouse.read_in(*(an_order(1000 + at, day=day) for at, day in enumerate(days)))
    monkeypatch.setattr(browsing, "PAGE", 2)

    seen: list[str] = []
    after: UUID | None = None
    for _ in range(3):
        shown = slices_page(warehouse.store, viewer_of(warehouse), name_of(warehouse), after)
        seen += [each.name for each in shown.slices]
        after = shown.next

    assert seen == ["5 Oct 2026", "4 Oct 2026", "3 Oct 2026", "2 Oct 2026", "1 Oct 2026"]
    assert after is None


def test_a_slices_versions_are_listed_newest_first_with_what_came_of_them(warehouse: Ledger):
    first = warehouse.seal(an_order(1001), an_order(1002))
    warehouse.apply(first)
    second = warehouse.seal(an_order(1001, amount="12.00"), slices=[DAY_18])

    shown = versions_page(warehouse.store, viewer_of(warehouse), name_of(warehouse), slice_id_of(warehouse))

    route = name_of(warehouse, warehouse.route_id)
    assert [(each.number, each.added, each.changed, each.deleted, each.deliveries) for each in shown.versions] == [
        (2, 0, 1, 1, (RouteState(route, second, "waiting"),)),
        (1, 2, 0, 0, (RouteState(route, first, "applied"),)),
    ]
    assert (shown.slice_name, shown.records, shown.last_version, shown.older) == ("18 Oct 2026", 1, 2, None)


def test_a_version_says_how_many_records_were_set_aside_at_read(warehouse: Ledger):
    warehouse.read_in(an_order(1001))
    caller, name, slice_id = viewer_of(warehouse), name_of(warehouse), slice_id_of(warehouse)
    [version] = versions_page(warehouse.store, caller, name, slice_id).versions
    values = {"dataset_id": warehouse.dataset_id, "version_id": version.id, "block_number": 1, "row_index": 0}
    values |= {"key": "1009", "reason_kind": "invalid", "reason": "no amount", "state": "open"}
    warehouse.run(lambda tx: tx.insert(SET_ASIDE_RECORD, values))

    [version] = versions_page(warehouse.store, caller, name, slice_id).versions

    assert version.set_aside == 1


def test_the_versions_are_listed_a_page_at_a_time(warehouse: Ledger, monkeypatch: pytest.MonkeyPatch):
    for amount in ("1.00", "2.00", "3.00"):
        warehouse.read_in(an_order(1001, amount=amount))
    monkeypatch.setattr(browsing, "PAGE", 2)
    caller, name, slice_id = viewer_of(warehouse), name_of(warehouse), slice_id_of(warehouse)

    first = versions_page(warehouse.store, caller, name, slice_id)
    second = versions_page(warehouse.store, caller, name, slice_id, first.older)

    assert ([each.number for each in first.versions], first.older) == ([3, 2], 2)
    assert ([each.number for each in second.versions], second.older) == ([1], None)


def test_a_version_no_longer_kept_says_so(warehouse: Ledger):
    warehouse.read_in(an_order(1001))
    mark(warehouse, 1, "expired")

    [version] = versions_page(
        warehouse.store, viewer_of(warehouse), name_of(warehouse), slice_id_of(warehouse)
    ).versions

    assert version.state == "expired"


def test_a_slice_the_dataset_has_not_is_not_found(warehouse: Ledger):
    warehouse.read_in(an_order(1001))

    with pytest.raises(NotFoundError):
        versions_page(warehouse.store, viewer_of(warehouse), name_of(warehouse), uuid4())
