"""General streams and operations: a flow names what they read or write, their key and how change is found.

Spec: connector-packages, "A flow names what a general stream or operation reads or writes" and
"A general stream used without its key is refused"; design decision 1 of connector-postgres.
The till offers the general stream "report" and the general operation "sheet".
"""

import logging
from collections.abc import Callable, Iterator, Mapping

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import ConnectorPackage, General, Operation, Stream

from .conftest import TILL, TillConnection

pytestmark = pytest.mark.usefixtures("installed")


class Report(fc.Source):
    """One of the till's reports, as the flow names it."""

    def __init__(self, report: str, key: str, changed_by: str | None = None, page_size: int = 100) -> None:
        self.report = report
        self.key = key
        self.changed_by = changed_by
        self.page_size = page_size

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        yield fc.Block(last=True)


class Sheet(fc.Destination):
    """One of the till's sheets, written by the key the flow names."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def __init__(self, name: str, sheet: str, key: str) -> None:
        super().__init__(name)
        self.sheet = sheet
        self.key = key

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        return fc.Outcomes.all_applied(block)


def report_general(options: Mapping[str, object]) -> General:
    """A report is keyed as the flow says, its changes found by the field it names, else read whole."""
    changed_by = options.get("changed_by")
    return General(str(options["key"]), fc.Cursor(str(changed_by)) if changed_by else fc.Full())


def sheet_general(options: Mapping[str, object]) -> General:
    """A sheet is written by the key the flow names."""
    return General(str(options["key"]))


def report(**changes: object) -> Stream:
    given: dict[str, object] = {
        "general": report_general,
        "needs": ("report", "key"),
        "overridable": ("report", "key", "changed_by"),
        "defaults": {"page_size": 50},
    }
    return Stream("report", Report, **(given | changes))  # pyright: ignore[reportArgumentType] - the test's own options


def sheet(**changes: object) -> Operation:
    given: dict[str, object] = {"general": sheet_general, "needs": ("sheet", "key"), "overridable": ("sheet", "key")}
    return Operation("sheet", Sheet, **(given | changes))  # pyright: ignore[reportArgumentType] - the test's own options


@pytest.fixture
def shop_till() -> ConnectorPackage:
    return ConnectorPackage(TILL, system="Till", connection=TillConnection, streams=[report()], operations=[sheet()])


def refusal(call: Callable[..., object], *args: object, **kwargs: object) -> fc.FlowCodeError:
    with pytest.raises(fc.FlowCodeError) as refused:
        call(*args, **kwargs)
    return refused.value


# -- declaring one ----------------------------------------------------------------------


def test_a_general_stream_is_declared_without_key_or_change():
    stream = report()

    assert (stream.key, stream.change) == (None, None)


def test_a_general_operation_is_declared_without_a_key():
    assert sheet().key is None


def test_an_option_a_general_part_needs_that_a_flow_cannot_set_is_refused():
    refused = refusal(report, overridable=("report",))

    assert (refused.code, refused.message) == (
        "needs-not-overridable",
        "the stream report needs key, which a flow cannot set",
    )


def test_a_general_part_given_no_function_is_refused():
    refused = refusal(sheet, general="by key")

    assert (refused.code, refused.message) == ("general-not-a-function", "it is given 'by key'")


# -- binding one ------------------------------------------------------------------------


def test_a_bound_general_stream_takes_its_key_and_change_from_the_flows_options(shop_till: ConnectorPackage):
    source = shop_till.stream("report", connection="shop-till", report="takings", key="day", changed_by="closed_at")

    assert source.binding is not None
    assert (source.binding.key, source.binding.change) == ("day", fc.Cursor("closed_at"))


def test_a_bound_general_stream_is_made_with_its_defaults_and_the_flows_options(shop_till: ConnectorPackage):
    source = shop_till.stream("report", connection="shop-till", report="takings", key="day")

    assert isinstance(source, Report)
    assert (source.report, source.key, source.page_size) == ("takings", "day", 50)


def test_a_general_stream_finds_change_from_its_defaults_merged_with_the_options():
    package = ConnectorPackage(
        TILL, system="Till", connection=TillConnection, streams=[report(defaults={"changed_by": "closed_at"})]
    )

    source = package.stream("report", connection="shop-till", report="takings", key="day")

    assert source.binding is not None and source.binding.change == fc.Cursor("closed_at")


def test_a_dataset_reading_a_general_stream_takes_the_key_and_change_the_flow_gave(shop_till: ConnectorPackage):
    source = shop_till.stream("report", connection="shop-till", report="takings", key="day", changed_by="closed_at")

    takings = fc.Dataset("daily-takings", source)

    assert (takings.key, takings.change) == ("day", fc.Cursor("closed_at"))


def test_a_bound_general_operation_takes_its_key_from_the_flows_options(shop_till: ConnectorPackage):
    destination = shop_till.operation("sheet", connection="shop-till", sheet="prices", key="sku")

    assert destination.binding is not None and destination.binding.key == "sku"


def test_a_general_stream_without_its_key_is_refused_saying_so(shop_till: ConnectorPackage):
    refused = refusal(shop_till.stream, "report", connection="shop-till", report="takings", changed_by="closed_at")

    assert (refused.code, refused.message) == ("needs-option", "the stream report needs a key from the flow")
    assert refused.fix == "Give key= when the flow binds the stream report."


def test_a_general_operation_missing_two_options_names_both(shop_till: ConnectorPackage):
    refused = refusal(shop_till.operation, "sheet", connection="shop-till")

    assert refused.message == "the operation sheet needs a sheet and a key from the flow"


def test_an_option_starting_with_a_vowel_is_named_with_an(shop_till: ConnectorPackage):
    package = ConnectorPackage(
        TILL,
        system="Till",
        connection=TillConnection,
        operations=[sheet(needs=("sheet", "key", "outlet"), overridable=("sheet", "key", "outlet"))],
    )

    refused = refusal(package.operation, "sheet", connection="shop-till")

    assert refused.message == "the operation sheet needs a sheet, a key and an outlet from the flow"


def test_a_general_stream_refused_logs_one_line(shop_till: ConnectorPackage, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.INFO, logger="fcon.connectors")

    refusal(shop_till.stream, "report", connection="shop-till", report="takings")

    assert [record.getMessage() for record in caplog.records] == [
        f"refused binding the stream report of {TILL}: needs-option: the stream report needs a key from the flow"
    ]


def test_the_flows_own_general_stream_takes_its_key_from_its_defaults(shop_till: ConnectorPackage):
    own = report(defaults={"report": "refunds", "key": "refund_id"})

    source = shop_till.own_stream(own, connection="shop-till")

    assert source.binding is not None and source.binding.key == "refund_id"


# -- the catalog's listing ----------------------------------------------------------------


def test_a_missing_option_is_refused_with_the_packages_words_for_why_it_is_needed():
    why = {"outlet": "two outlets may share a sheet", "key": "never said, as it is given"}
    offered = sheet(needs=("sheet", "key", "outlet"), overridable=("sheet", "key", "outlet"), why_needed=why)
    till = ConnectorPackage(TILL, system="Till", connection=TillConnection, operations=[offered])

    with pytest.raises(fc.FlowCodeError) as refused:
        till.operation("sheet", connection="shop-till", key="sku")

    assert (refused.value.code, refused.value.message) == (
        "needs-option",
        "the operation sheet needs a sheet and an outlet from the flow: two outlets may share a sheet",
    )


def test_why_an_option_is_needed_is_not_listed_in_the_catalog():
    assert sheet(why_needed={"key": "a sheet has rows"}).as_json() == sheet().as_json()


def test_a_general_stream_is_listed_as_general_with_what_it_needs():
    listed = report().as_json()

    assert (listed["general"], listed["needs"], listed["key"], listed["change"]) == (
        True,
        ["report", "key"],
        None,
        None,
    )


def test_a_general_operation_is_listed_as_general_with_what_it_needs():
    listed = sheet().as_json()

    assert (listed["general"], listed["needs"], listed["key"]) == (True, ["sheet", "key"], None)


def test_a_stream_that_is_not_general_is_listed_as_before():
    listed = Stream("invoices", Report, key="invoice_id", change=fc.Full()).as_json()

    assert list(listed) == ["name", "key", "change", "shape", "overridable"]
