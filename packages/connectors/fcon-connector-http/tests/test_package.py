"""The HTTP connector package as a flow package's host finds it, and what a flow binds (issue #210; ADR 0041, 0057).

Spec: http-connector, "A record missing from a list is kept", "A route that doesn't say how it
repeats is refused"; design decisions 1, 4 and 6.
"""

from datetime import timedelta
from pathlib import Path

import pytest

import fcon_connector_http as http
import fcon_sdk as fc
from fcon_sdk.boundary.self_check import installed_package
from fcon_sdk.change_detection import Cursor
from fcon_sdk.connectors import implements
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit import SignInChoice

SET_PRICE = http.Call("PUT", "/prices/{key}")


def test_the_entry_point_gives_the_connector_for_json_web_apis():
    found = installed_package("fcon-connector-http")

    assert (found, found.display_name) == (http.package, "Connector for JSON web APIs")


def test_an_operator_chooses_among_five_ways_to_sign_in():
    assert isinstance(http.package.sign_in, SignInChoice)
    assert list(http.package.sign_in.kinds) == ["none", "api_key", "password", "client_details", "refresh_token"]


def test_a_key_goes_in_x_api_key_and_a_clients_details_in_a_basic_header_unless_told_otherwise():
    side = http.HttpSettings.resolve(
        environment={"sign_in": "none", "base_url": "https://shop.example.test"},
        secrets={"api-key": "k", "password": "p", "client-secret": "c", "refresh-token": "r"},
    ).values

    assert isinstance(side, http.HttpSettings)
    assert (side.header, side.client_auth, side.user, side.scope) == ("X-Api-Key", "basic", None, None)


@pytest.mark.parametrize("missing", ["sign_in", "base_url"])
def test_a_way_to_sign_in_and_an_address_have_no_default(missing: str):
    field = next(each for each in http.HttpSettings.setting_fields if each.name == missing)

    assert not field.has_default


def test_a_list_asked_for_what_changed_is_read_by_its_field_less_the_look_back():
    source = http.package.stream(
        "records",
        connection="shop-api",
        path="/orders",
        key="id",
        changed=http.ChangedSince("updated_since", field="updated_at"),
        overlap=timedelta(minutes=10),
    )

    assert source.binding is not None
    assert (source.binding.key, source.binding.change) == ("id", Cursor("updated_at", timedelta(minutes=10)))


def test_a_list_read_whole_with_no_path_for_one_record_is_never_declared_complete():
    source = http.package.stream("records", connection="shop-api", path="/orders", key="id")

    assert source.binding is not None and source.binding.change == Cursor("")


def test_a_list_read_whole_with_a_path_for_one_record_is_a_full_read():
    source = http.package.stream("records", connection="shop-api", path="/orders", key="id", one="/orders/{key}")

    assert source.binding is not None and source.binding.change == fc.Full()
    assert fc.Dataset("orders", source).change == fc.Full()


def test_a_list_asked_for_what_changed_with_a_path_for_one_record_stays_a_read_by_change():
    changed = http.ChangedSince("updated_since", field="updated_at")
    source = http.package.stream(
        "records", connection="shop-api", path="/orders", key="id", one="/orders/{key}", changed=changed
    )

    assert source.binding is not None and source.binding.change == Cursor("updated_at")


def test_a_dataset_told_of_changes_by_events_fetches_one_record():
    orders = fc.Dataset(
        "orders",
        http.package.stream("records", connection="shop-api", path="/orders", key="id", one="/orders/{key}"),
        change=fc.Events(),
    )

    assert implements(orders.source_of(None), "fetch")


@pytest.mark.parametrize("missing", ["path", "key"])
def test_a_stream_without_its_path_or_key_is_refused(missing: str):
    options = {"path": "/orders", "key": "id"}
    del options[missing]

    with pytest.raises(FlowCodeError, match=f"the stream records needs a {missing} from the flow"):
        http.package.stream("records", connection="shop-api", **options)


def test_a_route_that_says_how_it_repeats_is_taken():
    route = fc.Route(
        http.package.operation("records", connection="shop-api", key="sku", set=SET_PRICE, repeat=http.SetById()),
        name="prices-to-shop",
    )

    assert (route.connector.repeat_safe, route.connector.deletes) == ("update_by_key", "skip")


def test_a_route_that_does_not_say_how_it_repeats_is_refused():
    with pytest.raises(FlowCodeError) as refused:
        http.package.operation("records", connection="shop-api", key="sku", set=SET_PRICE)

    assert refused.value.code == "needs-option"
    assert "a call sent again after its answer was lost could write the record twice" in str(refused.value)
    assert all(way in str(refused.value) for way in ("SetById", "IdempotencyKey", "ExternalId", "SearchFirst"))


def test_the_check_warns_that_a_list_with_no_path_for_one_record_keeps_the_missing():
    source = http.package.stream("records", connection="shop-api", path="/orders", key="id")

    assert source.deletes_note is not None
    assert (source.deletes_note.code, "one=" in source.deletes_note.fix) == ("missing-records-kept", True)


def test_the_check_says_when_a_list_asked_for_what_changed_deletes_a_missing_one():
    changed = http.ChangedSince("updated_since", field="updated_at")
    source = http.package.stream(
        "records", connection="shop-api", path="/orders", key="id", one="/orders/{key}", changed=changed
    )

    assert source.deletes_note is not None
    assert "only once /orders/{key} says it is not there" in source.deletes_note.message


def test_the_check_says_nothing_of_a_list_read_whole_that_asks_for_a_missing_record():
    source = http.package.stream("records", connection="shop-api", path="/orders", key="id", one="/orders/{key}")

    assert source.deletes_note is None


def test_the_readmes_flow_declares_its_flows():
    readme = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    code = readme.split("```python\n", 1)[1].split("```", 1)[0]
    declared: dict[str, object] = {}

    exec(code, declared)  # noqa: S102  # the README's own example

    assert isinstance(declared["orders_in"], fc.Flow) and isinstance(declared["prices_to_shop"], fc.Route)
