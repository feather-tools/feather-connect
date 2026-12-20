"""The self-check of a package with a general stream (spec: connector-packages, "The self-check doesn't read a general stream").

Only a flow names what a general stream reads, so the self-check reports it as not tried and
never reads it.
"""

import io
from collections.abc import Iterator, Mapping

import fcon_sdk as fc
from fcon_sdk.boundary.context import Wire
from fcon_sdk.boundary.self_check import CheckLine, SideValues, check_lines
from fcon_sdk.kit import ConnectorPackage, General, Stream

READS: list[str] = []


class TillConnection(fc.Settings):
    """What an operator sets for a till: its address."""

    address: str = "https://till.example.test"


class Report(fc.Source):
    """One of the till's reports, as the flow names it."""

    def __init__(self, report: str = "", key: str = "") -> None:
        self.report = report

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        READS.append(self.report)
        yield fc.Block(last=True)


def by_day(options: Mapping[str, object]) -> General:
    return General("day")


def test_a_general_stream_is_not_tried_because_a_flow_names_what_it_reads():
    package = ConnectorPackage(
        "fcon-connector-till",
        system="Till",
        connection=TillConnection,
        streams=[Stream("report", Report, general=by_day, needs=("report",), overridable=("report",))],
    )
    side = SideValues({"environment": {"address": "https://till.example.test"}})

    lines = check_lines(package, {"read": side, "write": side}, Wire(io.BytesIO(), io.BytesIO()))

    assert lines[2] == CheckLine("stream", "report", "not_tried", "a flow names what it reads")
    assert READS == []
