"""What the Connectors pages print (connector-packages, design decision 8), and the words shared with the command.

The list: one line per package in use, its name linked to its page, its version, how many streams
and operations it has, the flow packages that use it; with none, what to do. A package's page:
what it can do, its connections linked, the flows that use it, its streams with their keys and
how each finds changes, its operations with their keys and how each is safe to repeat.
"""

from dataclasses import replace

import pytest

from fcon_server.catalog.connector_packages import (
    Capabilities,
    OperationInUse,
    PackageInUse,
    StreamInUse,
    UsedBy,
    deletes_text,
    limits_text,
    reading_text,
    reads_text,
    repeat_text,
    safe_to_repeat_text,
)
from fcon_server.connector_views import list_view, package_path, package_view
from fcon_server.run_views import Link, Who

WHO = Who("staging", "olive", "operator")
INVOICES = StreamInUse("invoices", "invoice_id", "cursor", "updated_at", ("lookback",))
PRICES = OperationInUse("prices", "sku", "update_by_key", "apply", ("price_list",))
STOCK = OperationInUse("stock", "sku", None, "skip", ())


def a_package(
    *,
    streams: tuple[StreamInUse, ...] = (INVOICES,),
    operations: tuple[OperationInUse, ...] = (PRICES, STOCK),
    connections: tuple[str, ...] = ("shop-till",),
    flows: tuple[str, ...] = ("shop-flows.prices-out",),
    version: str = "1.2",
) -> PackageInUse:
    return PackageInUse(
        name="fcon-connector-till",
        version=version,
        display_name="Connector for Till",
        capabilities=Capabilities(("cursor",), "update_by_key", "apply", 100, None),
        streams=streams,
        operations=operations,
        used_by=(UsedBy("back-office", "2.0"), UsedBy("shop-flows", "1.0")),
        connections=connections,
        flows=flows,
    )


# -- the words ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "field", "said"),
    [
        ("cursor", "updated_at", "changes since a time, by updated_at"),
        ("cursor", None, "changes since a time"),
        ("full", None, "full reads, compared"),
        ("events", None, "events sent to the hub"),
        (None, None, "not said"),
        ("tides", None, "tides"),
    ],
)
def test_how_a_stream_finds_changes_reads_in_words(kind: str | None, field: str | None, said: str) -> None:
    assert reading_text(kind, field) == said


@pytest.mark.parametrize(
    ("repeat_safe", "because", "safe"),
    [
        ("update_by_key", "because it updates by key", "safe to repeat because it updates by key"),
        ("same_transaction", "because it writes in the same transaction", None),
        ("idempotency_key", "because it sends an idempotency key", None),
        ("external_id", "because it writes by an external id", None),
        ("search_first", "because it searches before it writes", None),
        ("by-magic", "because of by-magic", None),
        (None, "not said", "not said how it is safe to repeat"),
    ],
)
def test_why_an_operation_is_safe_to_repeat_reads_in_words(
    repeat_safe: str | None, because: str, safe: str | None
) -> None:
    assert repeat_text(repeat_safe) == because
    if safe is not None:
        assert safe_to_repeat_text(repeat_safe) == safe


def test_a_package_s_reads_deletes_and_limits_read_in_words() -> None:
    assert reads_text(Capabilities(("cursor", "full"))) == "changes since a time, full reads"
    assert reads_text(Capabilities()) == "not said"
    assert [deletes_text(each) for each in ("apply", "skip", "soft", None, "later")] == [
        "applied",
        "skipped",
        "marked as deleted",
        "not said",
        "later",
    ]
    assert limits_text(Capabilities(calls_per_minute=100, calls_per_day=5000)) == "100 calls a minute, 5000 calls a day"
    assert limits_text(Capabilities(calls_per_day=1)) == "1 call a day"
    assert limits_text(Capabilities()) == "none given"


# -- the list ------------------------------------------------------------------------------


def test_the_list_shows_each_package_linked_to_its_page() -> None:
    [line] = list_view(WHO, [a_package()]).lines

    assert (line.name, line.href, line.version) == (
        "Connector for Till",
        "/connectors/fcon-connector-till/1.2",
        "1.2",
    )
    assert (line.streams, line.operations, line.used_by) == ("1", "2", "back-office 2.0, shop-flows 1.0")


def test_a_package_s_address_quotes_its_version() -> None:
    assert package_path("fcon-connector-till", "1.2+local/1") == "/connectors/fcon-connector-till/1.2%2Blocal%2F1"


def test_with_no_package_in_use_the_list_says_so_and_names_the_command() -> None:
    view = list_view(WHO, [])

    assert view.lines == ()
    assert "No connector package is in use" in view.empty
    assert view.command == "fcon connectors list"


def test_the_list_is_under_connectors_in_the_menu() -> None:
    shell = list_view(WHO, []).shell

    assert [item.text for item in shell.menu] == [
        "Overview",
        "Runs",
        "Flows",
        "Routes",
        "Data",
        "Holds",
        "Packages",
        "Connections",
        "Connectors",
        "Workers",
        "Administration",
    ]
    assert [item.text for item in shell.menu if item.is_current] == ["Connectors"]
    assert (shell.heading, shell.title, shell.reload_path) == (
        "Connectors",
        "Connectors – Feather Connect",
        "/connectors",
    )


# -- a package's page ------------------------------------------------------------------------


def test_a_package_s_page_says_what_it_can_do_and_what_uses_it() -> None:
    about = {line.label: line for line in package_view(WHO, a_package()).about}

    assert {label: line.text for label, line in about.items()} == {
        "Version": "1.2",
        "Package": "fcon-connector-till",
        "Connection": "",
        "Limits": "100 calls a minute",
        "Reads by": "changes since a time",
        "Writes": "safe to repeat because it updates by key",
        "Deletes": "applied",
        "Used by": "back-office 2.0, shop-flows 1.0",
        "Flows": "shop-flows.prices-out",
    }
    assert about["Connection"].links == (Link("shop-till", "/connections/shop-till"),)


def test_two_connections_are_each_linked() -> None:
    about = {line.label: line for line in package_view(WHO, a_package(connections=("a-till", "b-till"))).about}

    assert [link.text for link in about["Connections"].links] == ["a-till", "b-till"]


def test_a_package_with_no_connection_or_flow_says_so() -> None:
    about = {line.label: line for line in package_view(WHO, a_package(connections=(), flows=())).about}

    assert (about["Connection"].text, about["Connection"].links, about["Flows"].text) == ("none", (), "none yet")


def test_a_package_s_page_lists_its_streams_and_operations() -> None:
    view = package_view(WHO, a_package())

    assert [(s.name, s.key, s.read_by, s.may_set) for s in view.streams] == [
        ("invoices", "invoice_id", "changes since a time, by updated_at", "lookback")
    ]
    assert [(o.name, o.key, o.safe_to_repeat, o.deletes, o.may_set) for o in view.operations] == [
        ("prices", "sku", "because it updates by key", "applied", "price_list"),
        ("stock", "sku", "not said", "skipped", "nothing"),
    ]


def test_a_part_with_no_key_says_so() -> None:
    view = package_view(WHO, a_package(streams=(StreamInUse("all", None, None, None, ()),), operations=()))

    assert [(s.key, s.read_by) for s in view.streams] == [("not said", "not said")]
    assert view.operations == ()
    assert view.no_operations == "It offers no operation."
    assert view.no_streams == "It offers no stream."
    assert {line.label: line.text for line in view.about}["Writes"] == "nothing"


def test_a_general_part_s_key_and_reads_are_given_by_the_flow() -> None:
    table = StreamInUse("table", None, None, None, ("table", "key"), general=True)
    upsert = OperationInUse("upsert", None, "update_by_key", "apply", ("table", "key"), general=True)

    view = package_view(WHO, a_package(streams=(table,), operations=(upsert,)))

    assert [(s.key, s.read_by) for s in view.streams] == [("given by the flow", "the flow's choice")]
    assert [o.key for o in view.operations] == ["given by the flow"]


def test_how_a_repeat_does_no_harm_is_the_flow_s_to_say_where_the_operation_leaves_it_open() -> None:
    records = OperationInUse("records", None, None, "apply", ("key", "repeat"), general=True)

    view = package_view(WHO, replace(a_package(operations=(records,)), capabilities=Capabilities(("cursor",))))

    said = "the flow says how a repeat does no harm"
    assert [o.safe_to_repeat for o in view.operations] == [said]
    assert {line.label: line.text for line in view.about}["Writes"] == said


def test_a_package_s_page_is_under_connectors_in_the_crumbs() -> None:
    shell = package_view(WHO, a_package()).shell

    assert [(crumb.text, crumb.href) for crumb in shell.crumbs] == [
        ("Connectors", "/connectors"),
        ("Connector for Till", "/connectors/fcon-connector-till/1.2"),
    ]
    assert shell.heading == "Connector for Till"
    assert [item.text for item in shell.menu if item.is_current] == ["Connectors"]
