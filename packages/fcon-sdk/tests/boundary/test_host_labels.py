"""The labels a read's blocks give their slices, from the flow's `partition_labels` (`boundary/labels.py`; #209)."""

import io
import textwrap
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest

import fcon_sdk as fc
from fcon_sdk.boundary.blocks import CrossingRecord
from fcon_sdk.boundary.frames import Frame, read_frame, write_frame
from fcon_sdk.boundary.host import serve
from fcon_sdk.boundary.labels import slice_labels
from fcon_sdk.core.partitions import LABEL_MOST
from fcon_sdk.testing import MemorySource

# Orders split by shop, labelled by the shop's name; order 3 names no shop, order 4 is set aside.
PACKAGE = """
import fcon_sdk as fc

NAMES = {1: "North", 2: "South"}

class Shop(fc.Source):
    def read(self, ctx, pos, partition=None):
        yield fc.Block([{"order_id": 1, "shop": 1}, {"order_id": 2, "shop": 2}, {"order_id": 5, "shop": 1},
                        {"order_id": 3}, {"order_id": 4, "shop": 2, "total": "x"}], last=True)

def labelled(values):
    return {"shop": %(label)s} if values["shop"] != 2 or %(label_two)s else {}

orders = fc.Dataset("orders", source=Shop(), key="order_id", partition=fc.ByValue("shop"), change=fc.Full(),
                    shape={"order_id": int, "shop": int, "total": int | None}, partition_labels=labelled)
"""
NAMED = {"label": 'NAMES[values["shop"]]', "label_two": "True"}

type WritePackage = Callable[[dict[str, str]], str]


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WritePackage:
    """Writes the package module with its label function's parts and gives its name."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def write(parts: dict[str, str]) -> str:
        name = f"shop_flows_{uuid.uuid4().hex}"
        (tmp_path / f"{name}.py").write_text(textwrap.dedent(PACKAGE % parts), encoding="utf-8")
        return name

    return write


def host_read(module: str, *, answered: bool = True) -> list[Frame]:
    """Runs the host on a read of the module's orders, its block answered when `answered`; every frame but its logs."""
    incoming, outgoing = io.BytesIO(), io.BytesIO()
    task: dict[str, object] = {"type": "read", "package": "shop-flows", "contract": 1, "modules": [module]}
    empty: dict[str, object] = {}
    write_frame(incoming, task | {"dataset": "orders", "position": None, "settings": empty, "secrets": empty})
    if answered:
        write_frame(incoming, {"type": "ack", "cancel": False})
    incoming.seek(0)
    serve(incoming, outgoing)
    outgoing.seek(0)
    return [frame for frame in iter(lambda: read_frame(outgoing), None) if frame.type != "log"]


def test_a_block_gives_each_slice_it_names_its_labels_once(package: WritePackage) -> None:
    block, _ = host_read(package(NAMED))

    assert block.header["labels"] == [
        {"values": {"shop": 1}, "labels": {"shop": "North"}},
        {"values": {"shop": 2}, "labels": {"shop": "South"}},
    ]


def test_a_slice_the_function_gives_no_label_is_left_out(package: WritePackage) -> None:
    block, _ = host_read(package(NAMED | {"label_two": "False"}))

    assert block.header["labels"] == [{"values": {"shop": 1}, "labels": {"shop": "North"}}]


@pytest.mark.parametrize(
    ("label", "said"),
    [
        ("7", "the label of shop is not a text"),
        (f'"x" * {LABEL_MOST + 1}', "the label of shop is not a text"),
    ],
    ids=["no-text", "too-long"],
)
def test_a_label_the_hub_cannot_take_fails_the_read_saying_why(package: WritePackage, label: str, said: str) -> None:
    (end,) = host_read(package({"label": label, "label_two": "True"}), answered=False)

    assert end.header["outcome"] == "lasting"
    assert "partition_labels of the dataset orders" in str(end.header["reason"])
    assert said in str(end.header["reason"])


def _dataset(labels: object) -> fc.Dataset:
    """Orders split by shop, whose label function gives `labels` for every slice."""
    return fc.Dataset(
        "orders",
        source=MemorySource(key="order_id"),
        key="order_id",
        partition=fc.ByValue("shop"),
        change=fc.Full(),
        partition_labels=lambda _values: labels,  # pyright: ignore[reportArgumentType]  # what the test gives
    )


@pytest.mark.parametrize(
    ("labels", "said"),
    [(["North"], "not a mapping"), ({"region": "North"}, "'region' is no field of the split")],
    ids=["no-mapping", "no-field"],
)
def test_labels_of_another_form_are_refused(labels: object, said: str) -> None:
    records = [CrossingRecord("1", {"order_id": 1, "shop": 1})]

    with pytest.raises(fc.Fail) as refused:
        slice_labels(_dataset(labels), records)

    assert said in refused.value.reason


def test_a_dataset_without_a_label_function_labels_nothing() -> None:
    plain = fc.Dataset("orders", source=MemorySource(key="order_id"), key="order_id", change=fc.Full())

    assert slice_labels(plain, [CrossingRecord("1", {"order_id": 1})]) == []
