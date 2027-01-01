"""Declaring a connector package: its capabilities, streams and operations, checked when they are made (ADR 0041; design decision 1)."""

from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, Operation, Stream

from .conftest import TILL, Invoices, Prices, TillConnection


def refusal(make: Callable[[], object]) -> fc.FlowCodeError:
    with pytest.raises(fc.FlowCodeError) as refused:
        make()
    return refused.value


def test_a_package_is_shown_as_the_connector_for_its_system(till: ConnectorPackage):
    assert till.display_name == "Connector for Till"


@pytest.mark.parametrize(
    ("given", "code"),
    [
        ({"read_modes": ("cursor", "pages")}, "bad-read-mode"),
        ({"repeat_safe": "hope"}, "bad-repeat-safe"),
        ({"deletes": "shred"}, "bad-deletes"),
        ({"calls_per_minute": 0}, "bad-call-limit"),
        ({"calls_per_day": True}, "bad-call-limit"),
    ],
    ids=["read-mode", "repeat-safe", "deletes", "calls-per-minute", "calls-per-day"],
)
def test_a_capability_the_kit_does_not_know_is_refused(given: dict[str, Any], code: str):
    assert refusal(lambda: Capabilities(**given)).code == code


def test_capabilities_say_how_the_package_reads_and_writes():
    capabilities = Capabilities(read_modes=("cursor", "full"), repeat_safe="update_by_key", calls_per_day=10_000)

    assert (capabilities.read_modes, capabilities.deletes, capabilities.calls_per_minute) == (
        ("cursor", "full"),
        "apply",
        None,
    )


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda: Stream("Invoices!", Invoices, key="invoice_id", change=fc.Full()), "bad-name"),
        (
            lambda: Stream("invoices", Invoices(), key="invoice_id", change=fc.Full()),  # pyright: ignore[reportArgumentType] - what the test gives
            "not-a-source-class",
        ),
        (
            lambda: Stream("invoices", Prices, key="invoice_id", change=fc.Full()),  # pyright: ignore[reportArgumentType] - what the test gives
            "not-a-source-class",
        ),
        (lambda: Stream("invoices", Invoices, change=fc.Full()), "stream-without-key"),
        (lambda: Stream("invoices", Invoices, key="invoice_id"), "stream-without-change"),
        (lambda: Stream("invoices", Invoices, key="id", change=fc.Full(), shape={"id": set}), "bad-shape"),
        (
            lambda: Operation("prices", Invoices, key="sku"),  # pyright: ignore[reportArgumentType] - what the test gives
            "not-a-destination-class",
        ),
        (lambda: Operation("prices", Prices), "operation-without-key"),
    ],
    ids=["name", "instance", "destination", "key", "change", "shape", "operation-class", "operation-key"],
)
def test_a_stream_or_operation_that_cannot_be_used_is_refused(make: Callable[[], object], code: str):
    assert refusal(make).code == code


def test_a_stream_built_on_another_needs_neither_key_nor_change():
    stream = Stream("invoices", Invoices, based_on="invoices")

    assert (stream.key, stream.change) == (None, None)


@pytest.mark.parametrize(
    ("given", "code"),
    [
        ({"name": "Till Connector"}, "bad-package-name"),
        ({"connection": dict}, "connection-not-settings"),
        (
            {"streams": [Stream("invoices", Invoices, key="id", change=fc.Full())] * 2},
            "stream-named-twice",
        ),
        ({"operations": [Operation("prices", Prices, key="sku")] * 2}, "operation-named-twice"),
    ],
    ids=["name", "connection", "streams", "operations"],
)
def test_a_package_that_cannot_be_bound_is_refused(given: dict[str, Any], code: str):
    declared: dict[str, Any] = {"name": TILL, "system": "Till", "connection": TillConnection} | given

    assert refusal(lambda: ConnectorPackage(**declared)).code == code


def signs_in(ctx: fc.Context) -> None:
    """A sign-in check that signs in to nothing."""


def test_a_package_names_its_sign_in_check(till: ConnectorPackage):
    assert ConnectorPackage(TILL, system="Till", connection=TillConnection, check=signs_in).check is signs_in


def test_a_package_without_a_sign_in_check_has_none(till: ConnectorPackage):
    assert till.check is None


def test_a_sign_in_check_that_cannot_be_called_is_refused():
    made = refusal(lambda: ConnectorPackage(TILL, system="Till", connection=TillConnection, check="sign in"))  # pyright: ignore[reportArgumentType]

    assert made.code == "check-not-a-function"


def test_an_operation_names_its_write_that_changes_nothing():
    assert Operation("prices", Prices, key="sku", check_write=signs_in).check_write is signs_in


def test_a_write_that_changes_nothing_that_cannot_be_called_is_refused():
    made = refusal(lambda: Operation("prices", Prices, key="sku", check_write=True))  # pyright: ignore[reportArgumentType]

    assert made.code == "check-write-not-a-function"


def test_an_operation_built_on_another_keeps_its_write_that_changes_nothing():
    base = Operation("prices", Prices, key="sku", check_write=signs_in)

    assert Operation("prices", Prices, based_on="prices").built_on(base).check_write is signs_in


async def signs_in_later(ctx: fc.Context) -> None:
    """A sign-in check that would only run when awaited."""


def signs_in_lazily(ctx: fc.Context) -> Iterator[None]:
    """A sign-in check that would only run when iterated."""
    yield


async def signs_in_later_lazily(ctx: fc.Context) -> AsyncIterator[None]:
    """A sign-in check that would only run when iterated asynchronously."""
    yield


@pytest.mark.parametrize(
    "check", [signs_in_later, signs_in_lazily, signs_in_later_lazily], ids=["async", "generator", "async generator"]
)
def test_a_sign_in_check_that_would_not_run_when_called_is_refused(check: object):
    made = refusal(lambda: ConnectorPackage(TILL, system="Till", connection=TillConnection, check=check))  # pyright: ignore[reportArgumentType]

    assert made.code == "check-not-a-function"


@pytest.mark.parametrize(
    "check", [signs_in_later, signs_in_lazily, signs_in_later_lazily], ids=["async", "generator", "async generator"]
)
def test_a_write_that_changes_nothing_that_would_not_run_when_called_is_refused(check: object):
    made = refusal(lambda: Operation("prices", Prices, key="sku", check_write=check))  # pyright: ignore[reportArgumentType]

    assert made.code == "check-write-not-a-function"


def test_an_operation_whose_class_does_not_say_how_it_writes_is_refused():
    class Silent(fc.Destination):
        """Writes nothing, and says no write mode."""

        repeat_safe = "update_by_key"

    made = refusal(lambda: Operation("prices", Silent, key="sku"))

    assert (made.code, made.where) == ("no-write-mode", "operation prices")
    assert made.fix == "Set write_mode on the class to one of upsert, replace_slice, append."
