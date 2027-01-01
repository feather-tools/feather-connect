"""A connector package's connection in the package host: a side not set stops the call, and the self-check (connector-packages, design decisions 4 and 5).

Each test installs its own till connector package (its module, its distribution's metadata and
its `fcon.connectors` entry point) and a flow package binding it, then serves frames in this
process as test_host.py does. The till notes every call in `CALLS`; it accepts one key.
"""

import importlib
import io
import textwrap
import uuid
from collections.abc import Callable
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from fcon_sdk.boundary import self_check
from fcon_sdk.boundary.delivering import encode_changes
from fcon_sdk.boundary.frames import Frame, read_frame, write_frame
from fcon_sdk.boundary.host import serve
from fcon_sdk.boundary.self_check import CheckLine, installed_package
from fcon_sdk.changes import Change
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import JsonValue

ACCEPTED = "the-accepted-key"
OTHER_KEY = "another-accepted-key"

TILL = """
import threading

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, Operation, Stream

CALLS = []
ACCEPTED = (%(accepted)r, %(other)r)
RELEASE = threading.Event()  # what a sign-in that hangs waits for


class TillConnection(fc.Settings):
    address: str = "https://till.example.test"
    region: str = "eu"
    api_key: fc.Secret = fc.Secret("api-key")


def _signed_in(ctx, call):
    CALLS.append(call)
    if ctx.settings.region == "hangs":
        RELEASE.wait(10)
    if ctx.settings.region == "exits":  # an error that is not an Exception, which ends the line's thread
        raise SystemExit(3)
    if ctx.settings.api_key.reveal() not in ACCEPTED:
        raise fc.Fail("the till refused the key " + ctx.settings.api_key.reveal())


def check(ctx):
    ctx.log.info("signing in to %%s", ctx.settings.address)
    _signed_in(ctx, "sign in")


class Invoices(fc.Source):
    def __init__(self, page_size=100):
        self.page_size = page_size

    def read(self, ctx, pos, partition=None):
        _signed_in(ctx, "read invoices")
        if ctx.settings.region == "listed":  # blocks that are not a generator: nothing to stop
            return iter([fc.Block([{"invoice_id": "1"}], last=True)])
        if ctx.settings.region == "breaks":
            raise KeyError("invoice_id")
        return self._pages()

    def check_read(self, ctx):
        _signed_in(ctx, "check invoices")
        if ctx.settings.region == "no-invoices":
            return "no invoice to check by: test again once there is one"
        if ctx.settings.region == "wrong-path":
            raise fc.Fail("fetching invoice 1 by its path answered not found")
        if ctx.settings.region == "unrun":
            return self._pages()
        return None

    def _pages(self):
        yield fc.Block([{"invoice_id": "1"}], cursor="a")
        CALLS.append("read on")
        yield fc.Block([{"invoice_id": "2"}], cursor="b", last=True)


class Prices(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        CALLS.append("write price")
        return fc.Outcome("applied")


class Stock(Prices):
    pass


def check_price(ctx):
    _signed_in(ctx, "check price")


package = ConnectorPackage(
    "fcon-connector-till",
    system="Till",
    connection=TillConnection,
    check=%(check)s,
    capabilities=Capabilities(read_modes=("cursor",), repeat_safe="update_by_key"),
    streams=[Stream("invoices", Invoices, key="invoice_id", change=fc.Cursor("updated_at"), defaults={"page_size": 5})],
    operations=[Operation("prices", Prices, key="sku", check_write=check_price), Operation("stock", Stock, key="sku")],
)
"""

FLOWS = """
import fcon_sdk as fc
from %(till)s import package as till

invoices = fc.Dataset("invoices", source=till.stream("invoices", connection="shop-till"))
by_till = fc.Dataset(
    "by-till",
    source=fc.Slices("till", [fc.Slice("till-01", source=till.stream("invoices", connection="shop-till"))]),
    key="invoice_id",
    change=fc.Cursor("updated_at"),
)
flow = fc.Flow("invoices-to-till", invoices, to=[till.operation("prices", connection="shop-till")])
"""


class Installed:
    """A till connector package and a flow package binding it, installed on the path for one test."""

    def __init__(self, folder: Path, check: str = "check") -> None:
        self.till = f"till_{uuid.uuid4().hex}"
        self.flows = f"shop_flows_{uuid.uuid4().hex}"
        code = TILL % {"accepted": ACCEPTED, "other": OTHER_KEY, "check": check}
        (folder / f"{self.till}.py").write_text(textwrap.dedent(code), encoding="utf-8")
        (folder / f"{self.flows}.py").write_text(FLOWS % {"till": self.till}, encoding="utf-8")
        info = folder / "fcon_connector_till-1.2.dist-info"
        info.mkdir()
        metadata = "Metadata-Version: 2.1\nName: fcon-connector-till\nVersion: 1.2\n"
        (info / "METADATA").write_text(metadata, encoding="utf-8")
        (info / "entry_points.txt").write_text(f"[fcon.connectors]\ntill = {self.till}:package\n", encoding="utf-8")

    @property
    def module(self) -> ModuleType:
        """The till package's module, as the host imported it."""
        return importlib.import_module(self.till)

    def calls(self) -> list[str]:
        return list(self.module.CALLS)


type Install = Callable[..., Installed]


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Install:
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def installed(check: str = "check") -> Installed:
        return Installed(tmp_path, check)

    return installed


def host(*frames: dict[str, object] | tuple[dict[str, object], bytes]) -> list[Frame]:
    """Runs the host on these frames from the supervisor, and gives every frame it sent."""
    incoming = io.BytesIO()
    for frame in frames:
        header, body = frame if isinstance(frame, tuple) else (frame, b"")
        write_frame(incoming, header, body)
    incoming.seek(0)
    outgoing = io.BytesIO()
    serve(incoming, outgoing)
    outgoing.seek(0)
    return list(iter(lambda: read_frame(outgoing), None))


def ending(frames: list[Frame]) -> dict[str, JsonValue]:
    (end,) = [frame for frame in frames if frame.type == "end"]
    return end.header


# -- a side that is not set ------------------------------------------------------------


def deliver_task(flows: str, settings: dict[str, object], secrets: dict[str, str]) -> tuple[dict[str, object], bytes]:
    task: dict[str, object] = {
        "type": "deliver",
        "package": "shop-flows",
        "contract": 1,
        "modules": [flows],
        "route": "prices",
        "settings": settings,
        "secrets": secrets,
        "delivery_id": "d-1",
        "block_no": 0,
        "partition": {"values": {}, "starts_at": None, "ends_at": None},
        "kind": "changes",
        "block_key": "d-1:0",
        "reverse": False,
    }
    return task, encode_changes(
        [Change("SKU-1#0", "upsert", "SKU-1", {"sku": "SKU-1", "price": "1.00"}, "d-1:0:SKU-1")]
    )


class TestASideNotSet:
    def test_a_delivery_with_no_value_of_the_write_side_ends_saying_so(self, install: Install) -> None:
        installed = install()

        end = ending(host(deliver_task(installed.flows, {}, {})))

        assert (end["outcome"], str(end["reason"]).split(". ")[0]) == (
            "lasting",
            "write-not-configured: connection shop-till: write not configured",
        )

    def test_a_delivery_with_no_value_of_the_write_side_calls_nothing(self, install: Install) -> None:
        installed = install()

        host(deliver_task(installed.flows, {"environment": {}}, {}))

        assert installed.calls() == []

    def test_a_delivery_given_its_side_writes(self, install: Install) -> None:
        installed = install()

        host(deliver_task(installed.flows, {}, {"api-key": ACCEPTED}))

        assert installed.calls() == ["write price"]


# -- the self-check --------------------------------------------------------------------


def side(key: str | None, **settings: str) -> dict[str, object]:
    return {"settings": {"environment": settings}, "secrets": {} if key is None else {"api-key": key}}


def check_task(read: dict[str, object] | None, write: dict[str, object] | None, **changes: object) -> dict[str, object]:
    sides = {name: given for name, given in (("read", read), ("write", write)) if given is not None}
    task: dict[str, object] = {
        "type": "check",
        "package": "shop-flows",
        "contract": 1,
        "connector_package": "fcon-connector-till",
        "connection": "shop-till",
        "sides": sides,
    }
    return task | changes


def lines(frames: list[Frame]) -> list[CheckLine]:
    said = cast(list[dict[str, Any]], ending(frames)["lines"])
    return [CheckLine(**each) for each in said]


def line(frames: list[Frame], part: str, name: str) -> CheckLine:
    return next(each for each in lines(frames) if (each.part, each.name) == (part, name))


class TestTheSelfCheck:
    def test_both_sides_set_give_a_line_each_all_ok_but_the_operation_it_cannot_check(self, install: Install) -> None:
        install()

        frames = host(check_task(side(ACCEPTED), side(OTHER_KEY)))

        assert lines(frames) == [
            CheckLine("side", "read", "ok"),
            CheckLine("side", "write", "ok"),
            CheckLine("stream", "invoices", "ok"),
            CheckLine("operation", "prices", "ok"),
            CheckLine("operation", "stock", "not_tried", "it can't be checked without writing"),
        ]

    def test_a_check_whose_lines_are_ok_or_not_tried_is_ok(self, install: Install) -> None:
        install()

        assert ending(host(check_task(side(ACCEPTED), side(OTHER_KEY))))["outcome"] == "ok"

    def test_each_side_signs_in_with_its_own_key_and_nothing_is_written(self, install: Install) -> None:
        installed = install()

        host(check_task(side(ACCEPTED), side(OTHER_KEY)))

        assert installed.calls() == ["sign in", "sign in", "read invoices", "check price"]

    def test_a_side_with_no_value_is_not_configured_and_so_are_its_operations(self, install: Install) -> None:
        install()

        frames = host(check_task(side(ACCEPTED), None))

        assert [line(frames, "side", "write"), line(frames, "operation", "prices")] == [
            CheckLine("side", "write", "not_configured"),
            CheckLine("operation", "prices", "not_configured", "the write side is not set"),
        ]

    def test_a_side_the_other_system_refuses_fails_the_check_with_its_reason_masked(self, install: Install) -> None:
        install()

        end = ending(host(check_task(side("a-wrong-key"), side(OTHER_KEY))))

        assert (end["outcome"], end["reason"]) == ("failed", "read side: the till refused the key ****")

    def test_a_stream_whose_side_did_not_sign_in_is_not_tried(self, install: Install) -> None:
        install()

        frames = host(check_task(side("a-wrong-key"), side(OTHER_KEY)))

        assert line(frames, "stream", "invoices") == CheckLine(
            "stream", "invoices", "not_tried", "the read side could not sign in"
        )

    def test_a_side_whose_settings_cannot_be_resolved_fails(self, install: Install) -> None:
        install()

        frames = host(check_task(side(None, timeout_s="30"), side(OTHER_KEY)))

        assert str(line(frames, "side", "read").reason).startswith("unknown-setting:")

    def test_a_package_without_a_sign_in_check_tries_its_streams(self, install: Install) -> None:
        install(check="None")

        frames = host(check_task(side(ACCEPTED), None))

        assert [line(frames, "side", "read"), line(frames, "stream", "invoices")] == [
            CheckLine("side", "read", "not_tried", "the package has no sign-in check"),
            CheckLine("stream", "invoices", "ok"),
        ]

    def test_the_stream_is_read_one_block_only(self, install: Install) -> None:
        installed = install(check="None")

        host(check_task(side(ACCEPTED), None))

        assert "read on" not in installed.calls()

    def test_a_stream_whose_blocks_are_not_a_generator_is_read(self, install: Install) -> None:
        install()

        frames = host(check_task(side(ACCEPTED, region="listed"), None))

        assert line(frames, "stream", "invoices") == CheckLine("stream", "invoices", "ok")

    def test_any_other_error_fails_the_line_naming_its_kind(self, install: Install) -> None:
        install()

        frames = host(check_task(side(ACCEPTED, region="breaks"), None))

        assert line(frames, "stream", "invoices") == CheckLine("stream", "invoices", "failed", "KeyError: 'invoice_id'")

    def test_a_line_past_its_time_limit_fails_and_the_others_go_on(
        self, install: Install, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        installed = install()
        monkeypatch.setattr(self_check, "LINE_TIME_LIMIT_S", 0.2)
        try:
            frames = host(check_task(side(ACCEPTED, region="hangs"), side(OTHER_KEY)))
        finally:
            installed.module.RELEASE.set()

        assert [line(frames, "side", "read"), line(frames, "side", "write")] == [
            CheckLine("side", "read", "failed", "no answer within 0.2 s"),
            CheckLine("side", "write", "ok"),
        ]

    def test_lines_not_started_by_the_checks_time_limit_are_not_tried(
        self, install: Install, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        installed = install()
        monkeypatch.setattr(self_check, "CHECK_TIME_LIMIT_S", 0.2)
        try:
            frames = host(check_task(side(ACCEPTED, region="hangs"), side(OTHER_KEY)))
        finally:
            installed.module.RELEASE.set()

        assert [line(frames, "side", "write"), line(frames, "operation", "prices")] == [
            CheckLine("side", "write", "not_tried", "the self-check ran out of time"),
            CheckLine("operation", "prices", "not_tried", "the self-check ran out of time"),
        ]

    def test_a_line_still_running_at_the_checks_time_limit_fails(
        self, install: Install, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        installed = install()
        monkeypatch.setattr(self_check, "CHECK_TIME_LIMIT_S", 0.2)
        try:
            frames = host(check_task(side(ACCEPTED, region="hangs"), None))
        finally:
            installed.module.RELEASE.set()

        assert line(frames, "side", "read") == CheckLine(
            "side", "read", "failed", "no answer before the self-check ran out of time"
        )

    @pytest.mark.parametrize(
        "check",
        [
            "lambda ctx: __import__('asyncio').sleep(0)",
            "lambda ctx: (step for step in [ctx])",
            "lambda ctx: type('Later', (), {'__await__': lambda self: iter(())})()",
            "lambda ctx: (step async for step in type('Steps', (), {'__aiter__': lambda self: self, '__anext__': lambda self: None})())",
        ],
        ids=["coroutine", "generator", "awaitable", "async generator"],
    )
    def test_a_line_whose_code_gives_work_still_to_run_fails(self, install: Install, check: str) -> None:
        # The declaration refuses an async or generator function; a plain function may still hand one back.
        install(check=check)

        frames = host(check_task(side(ACCEPTED), None))

        assert line(frames, "side", "read") == CheckLine(
            "side", "read", "failed", "it gave work still to run: a check runs when it is called"
        )

    # SystemExit ends the line's thread unhandled, as it would in the host.
    @pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
    def test_a_line_whose_code_ends_its_thread_without_an_error_fails(self, install: Install) -> None:
        install()

        frames = host(check_task(side(ACCEPTED, region="exits"), None))

        assert line(frames, "side", "read") == CheckLine("side", "read", "failed", "it ended without returning")

    def test_a_lines_log_reaches_the_supervisor_with_the_secrets_masked(self, install: Install) -> None:
        install()

        frames = host(check_task(side(ACCEPTED, address=f"https://{ACCEPTED}.example.test"), None))

        assert [frame.header["message"] for frame in frames if frame.type == "log"] == [
            "signing in to https://****.example.test"
        ]

    def test_a_package_that_is_not_installed_fails_the_check_with_no_line(self, install: Install) -> None:
        install()

        end = ending(host(check_task(side(ACCEPTED), None, connector_package="fcon-connector-other")))

        assert (end["outcome"], end["lines"], str(end["reason"]).split(":")[0]) == (
            "failed",
            [],
            "connector-package-not-installed",
        )

    def test_a_package_that_breaks_as_it_loads_fails_the_check_with_its_reason_masked(
        self, install: Install, tmp_path: Path
    ) -> None:
        install()
        (tmp_path / "broken_till.py").write_text(
            f"raise RuntimeError('cannot load with {ACCEPTED}')\n", encoding="utf-8"
        )
        entries = tmp_path / "fcon_connector_till-1.2.dist-info" / "entry_points.txt"
        entries.write_text("[fcon.connectors]\ntill = broken_till:package\n", encoding="utf-8")

        end = ending(host(check_task(side(ACCEPTED), None)))

        assert (end["outcome"], end["lines"], end["reason"]) == ("failed", [], "RuntimeError: cannot load with ****")

    def test_a_contract_the_host_does_not_support_fails_the_check(self, install: Install) -> None:
        install()

        end = ending(host(check_task(side(ACCEPTED), None, contract=99)))

        assert str(end["reason"]).startswith("contract-not-supported")


def dataset_check(read: dict[str, object] | None, flows: str, *datasets: str) -> dict[str, object]:
    """A check task that names the flow package's modules and the datasets that use the connection."""
    return check_task(read, None, modules=[flows], datasets=list(datasets or ["invoices"]))


class TestADatasetsLine:
    """A dataset whose source can check its own reads gets a line (spec: http-connector, "Testing the connection")."""

    def test_a_dataset_whose_reads_work_is_ok(self, install: Install) -> None:
        installed = install()

        frames = host(dataset_check(side(ACCEPTED), installed.flows))

        assert line(frames, "dataset", "invoices") == CheckLine("dataset", "invoices", "ok")
        assert installed.calls()[-1] == "check invoices"

    def test_a_dataset_whose_reads_fail_fails_the_check_with_why(self, install: Install) -> None:
        installed = install()

        frames = host(dataset_check(side(ACCEPTED, region="wrong-path"), installed.flows))

        assert line(frames, "dataset", "invoices") == CheckLine(
            "dataset", "invoices", "failed", "fetching invoice 1 by its path answered not found"
        )
        assert ending(frames)["reason"] == "dataset invoices: fetching invoice 1 by its path answered not found"

    def test_a_dataset_that_has_nothing_to_check_by_is_a_warning_and_the_check_passes(self, install: Install) -> None:
        installed = install()

        frames = host(dataset_check(side(ACCEPTED, region="no-invoices"), installed.flows))

        assert line(frames, "dataset", "invoices") == CheckLine(
            "dataset", "invoices", "warning", "no invoice to check by: test again once there is one"
        )
        assert ending(frames)["outcome"] == "ok"

    def test_a_dataset_check_that_gives_work_still_to_run_fails(self, install: Install) -> None:
        installed = install()

        frames = host(dataset_check(side(ACCEPTED, region="unrun"), installed.flows))

        assert line(frames, "dataset", "invoices").reason == "it gave work still to run: a check runs when it is called"

    def test_a_dataset_whose_read_side_is_not_set_is_not_configured(self, install: Install) -> None:
        installed = install()

        frames = host(dataset_check(None, installed.flows))

        assert line(frames, "dataset", "invoices") == CheckLine(
            "dataset", "invoices", "not_configured", "the read side is not set"
        )
        assert installed.calls() == []

    def test_a_dataset_the_package_does_not_declare_fails(self, install: Install) -> None:
        installed = install()

        frames = host(dataset_check(side(ACCEPTED), installed.flows, "refunds"))

        assert line(frames, "dataset", "refunds") == CheckLine(
            "dataset", "refunds", "failed", "the package declares no dataset refunds"
        )

    def test_a_dataset_read_from_a_table_gets_no_line(self, install: Install) -> None:
        """Its rows may each use another connection: only the first row's source would be tried."""
        installed = install()

        frames = host(dataset_check(side(ACCEPTED), installed.flows, "by-till"))

        assert [each for each in lines(frames) if each.part == "dataset"] == []

    def test_the_datasets_come_after_the_operations(self, install: Install) -> None:
        installed = install()

        frames = host(dataset_check(side(ACCEPTED), installed.flows))

        assert [each.part for each in lines(frames)] == ["side", "side", "stream", "operation", "operation", "dataset"]


class TestFindingAPackage:
    def test_the_package_is_found_by_its_distributions_name(self, install: Install) -> None:
        installed = install()

        assert installed_package("fcon-connector-till") is installed.module.package

    def test_an_entry_point_of_another_distribution_is_not_loaded(self, install: Install, tmp_path: Path) -> None:
        install()
        info = tmp_path / "other_connector-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text("Metadata-Version: 2.1\nName: other-connector\nVersion: 1.0\n", encoding="utf-8")
        (info / "entry_points.txt").write_text("[fcon.connectors]\nother = no_such_module:package\n", encoding="utf-8")

        assert installed_package("fcon-connector-till").name == "fcon-connector-till"

    def test_an_entry_point_with_no_distribution_is_not_loaded(
        self, install: Install, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        install()
        found = [*entry_points(group=self_check.ENTRY_POINTS)]
        unowned = EntryPoint("other", "no_such_module:package", self_check.ENTRY_POINTS)  # no metadata gives its dist

        def with_unowned(group: str) -> list[EntryPoint]:
            return [unowned, *found]

        monkeypatch.setattr(self_check, "entry_points", with_unowned)

        assert installed_package("fcon-connector-till").name == "fcon-connector-till"

    def test_an_entry_point_of_the_distribution_that_gives_no_package_is_passed_over(
        self, install: Install, tmp_path: Path
    ) -> None:
        installed = install()
        entries = tmp_path / "fcon_connector_till-1.2.dist-info" / "entry_points.txt"
        entries.write_text(
            f"[fcon.connectors]\ncalls = {installed.till}:CALLS\ntill = {installed.till}:package\n", encoding="utf-8"
        )

        assert installed_package("fcon-connector-till") is installed.module.package

    def test_a_name_no_entry_point_gives_is_refused(self, install: Install) -> None:
        install()

        with pytest.raises(FlowCodeError) as refused:
            installed_package("fcon-connector-other")

        assert refused.value.code == "connector-package-not-installed"
