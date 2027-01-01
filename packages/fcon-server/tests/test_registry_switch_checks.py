"""The switch-on checks as plain rules (package-switch, design decision 5).

`needed_values` finds the settings and secrets a version's connectors require with no default;
`missing_values` says which have no value in the environment; `sides_not_ready` what a side whose
operator chooses how it signs in still needs; `never_served` refuses going back
to an older version that has not served; `slices_with_parent` names a route that replaces whole slices
and waits for a parent (#202 item 12).
"""

from choice_kit import ADDRESS, OTHER_ADDRESS, connector

from fcon_server.connections.sign_in_values import addresses_fingerprint
from fcon_server.registry.switch_checks import (
    Needed,
    missing_values,
    needed_values,
    never_served,
    sides_not_ready,
    slices_with_parent,
)
from fcon_server.registry.version_order import is_older

SCHEMA = {
    "title": "Shop API",
    "properties": {
        "base_address": {"type": "string"},
        "page_size": {"type": "integer", "default": 100},
        "api_key": {"type": "string", "x-fcon-secret": "api-key"},
        "region": {"type": "string"},
    },
    "required": ["base_address", "page_size", "api_key"],
}
ORDERS = {"name": "shop-flows.orders", "source": {"connection": "shop-api", "settings_schema": SCHEMA}}


def test_a_required_setting_and_secret_without_default_are_needed():
    assert needed_values([("shop-flows.orders", ORDERS)]) == [
        Needed("shop-api", "base_address", is_secret=False),
        Needed("shop-api", "api-key", is_secret=True),
    ]


def test_a_secret_is_needed_whether_or_not_its_field_has_a_default():
    """A secret's field defaults to the secret's name (`fcon_sdk.settings`); its value is the environment's."""
    schema: dict[str, object] = {
        "properties": {"token": {"type": "string", "x-fcon-secret": "crm-token"}},
        "required": [],
    }

    assert needed_values(
        [("shop-flows.to-crm", {"destination": {"connection": "crm", "settings_schema": schema}})]
    ) == [Needed("crm", "crm-token", is_secret=True)]


def test_a_secret_that_may_be_left_unset_is_not_needed():
    schema: dict[str, object] = {"properties": {"token": {"type": ["string", "null"], "x-fcon-secret": "crm-token"}}}

    assert (
        needed_values([("shop-flows.to-crm", {"destination": {"connection": "crm", "settings_schema": schema}})]) == []
    )


def test_a_connector_without_a_connection_needs_nothing():
    assert needed_values([("shop-flows.orders", {"source": {"settings_schema": SCHEMA}})]) == []


def test_a_route_needs_its_destinations_values():
    route = {
        "destination": {
            "connection": "crm",
            "settings_schema": {"properties": {"token": {"x-fcon-secret": "t"}}, "required": ["token"]},
        }
    }

    assert needed_values([("shop-flows.to-crm", route)]) == [Needed("crm", "t", is_secret=True)]


def test_a_sides_values_are_named_by_side():
    source: dict[str, object] = {
        "connection": "erp",
        "side": "read",
        "settings_schema": {"properties": {"key": {}}, "required": ["key"]},
    }

    assert needed_values([("shop-flows.orders", {"source": source})]) == [Needed("erp", "read.key", is_secret=False)]


READS_THE_SHOP = [("shop-flows.orders", {"source": connector("read")})]
BY_KEY = {("shop-api", "read.sign_in"): "api_key", ("shop-api", "read.base_url"): ADDRESS}


def test_a_side_whose_operator_chooses_its_sign_in_needs_none_of_the_choices_fields_as_plain_values():
    assert needed_values(READS_THE_SHOP) == []


def test_a_side_whose_sign_in_is_not_chosen_needs_only_the_choice():
    assert sides_not_ready(READS_THE_SHOP, settings={}, secrets={}) == [
        Needed("shop-api", "read.sign_in", is_secret=False)
    ]


def test_a_side_needs_what_its_chosen_kind_needs():
    held = {("shop-api", "read.sign_in"): "api_key", ("shop-api", "write.sign_in"): "password"}

    assert sides_not_ready(READS_THE_SHOP, settings=held, secrets={}) == [
        Needed("shop-api", "read.base_url", is_secret=False),
        Needed("shop-api", "read.api-key", is_secret=True),
    ]


def test_a_side_holding_all_its_kind_needs_is_ready():
    key = {("shop-api", "read.api-key"): addresses_fingerprint("", ADDRESS)}

    assert sides_not_ready(READS_THE_SHOP, settings=BY_KEY, secrets=key) == []


def test_a_key_set_for_another_address_is_named_so():
    key = {("shop-api", "read.api-key"): addresses_fingerprint("", OTHER_ADDRESS)}

    [found] = sides_not_ready(READS_THE_SHOP, settings=BY_KEY, secrets=key)

    assert found.problem() == "the connection shop-api's secret read.api-key was set for another address"


def test_a_kind_the_version_does_not_offer_is_named_so():
    [found] = sides_not_ready(READS_THE_SHOP, settings={("shop-api", "read.sign_in"): "magic"}, secrets={})

    assert found.problem() == (
        "the connection shop-api's setting read.sign_in is a kind of sign-in this version doesn't offer"
    )


def test_a_side_two_datasets_read_through_is_named_once():
    twice = [*READS_THE_SHOP, ("shop-flows.stock", {"source": connector("read")})]

    assert len(sides_not_ready(twice, settings={}, secrets={})) == 1


def test_a_table_datasets_rows_each_need_their_sources_values():
    row_source: dict[str, object] = {
        "connection": "store",
        "settings_schema": {"properties": {"key": {}}, "required": ["key"]},
    }
    table: dict[str, object] = {
        "slices": {"field": "store", "rows": [{"name": "north", "source": row_source}]},
        "source": None,
    }

    assert needed_values([("shop-flows.stock", table)]) == [Needed("store", "key", is_secret=False)]


def test_a_value_needed_twice_is_named_once():
    assert needed_values([("a", ORDERS), ("b", ORDERS)]) == [
        Needed("shop-api", "base_address", is_secret=False),
        Needed("shop-api", "api-key", is_secret=True),
    ]


def test_the_missing_values_are_those_with_no_value_in_the_environment():
    needed = needed_values([("shop-flows.orders", ORDERS)])

    missing = missing_values(needed, settings={("shop-api", "base_address")}, secrets=set())

    assert [each.problem() for each in missing] == ["the connection shop-api has no value for its secret api-key"]


def test_a_setting_without_a_value_is_named_as_a_setting():
    assert Needed("shop-api", "base_address", is_secret=False).problem() == (
        "the connection shop-api has no value for its setting base_address"
    )


def test_going_forward_is_always_allowed():
    assert never_served("1.3", live="1.2", has_served=False) is False


def test_going_back_to_a_version_that_served_is_allowed():
    assert never_served("1.1", live="1.3", has_served=True) is False


def test_going_back_to_a_version_that_never_served_is_refused():
    assert never_served("1.1", live="1.3", has_served=False) is True


def test_the_first_switch_is_never_going_back():
    assert never_served("1.1", live=None, has_served=False) is False


def test_python_orders_versions_for_going_back():
    assert is_older("1.10", "1.9") is False
    assert is_older("1.3rc1", "1.3") is True
    assert is_older("1.3", "1.3") is False
    assert is_older("not a version", "1.3") is False


def test_a_route_that_replaces_whole_slices_and_waits_for_a_parent_is_named():
    parent = {"dataset": "shop-flows.orders", "route": "shop-flows.crm", "link_field": "order_id"}
    entries = [
        ("shop-flows.orders", ORDERS),
        ("shop-flows.lines-out", {"write_mode": "replace_slice", "parent": parent}),
        ("shop-flows.lines-kept", {"write_mode": "upsert", "parent": parent}),
        ("shop-flows.stores", {"write_mode": "replace_slice", "parent": None}),
    ]

    assert slices_with_parent(entries) == ["shop-flows.lines-out"]
