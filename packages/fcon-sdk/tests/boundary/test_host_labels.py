"""The labels a read's blocks give their slices, from the flow's `partition_labels` (`boundary/labels.py`; #209)."""

import io
import json
import textwrap
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

import fcon_sdk as fc
from fcon_sdk.boundary.blocks import CrossingRecord
from fcon_sdk.boundary.frames import Frame, read_frame, write_frame
from fcon_sdk.boundary.host import serve
from fcon_sdk.boundary.labels import LABELS_CAP, SliceLabeller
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

type WritePackage = Callable[..., str]


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WritePackage:
    """Writes a package module, `PACKAGE` unless another text, with its parts, and gives its name."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def write(parts: dict[str, str], text: str = PACKAGE) -> str:
        name = f"shop_flows_{uuid.uuid4().hex}"
        (tmp_path / f"{name}.py").write_text(textwrap.dedent(text % parts), encoding="utf-8")
        return name

    return write


def host_read(module: str, *, answered: bool = True, blocks: int = 1) -> list[Frame]:
    """Runs the host on a read of the module's orders, its `blocks` answered when `answered`; every frame but its logs."""
    incoming, outgoing = io.BytesIO(), io.BytesIO()
    task: dict[str, object] = {"type": "read", "package": "shop-flows", "contract": 1, "modules": [module]}
    empty: dict[str, object] = {}
    write_frame(incoming, task | {"dataset": "orders", "position": None, "settings": empty, "secrets": empty})
    for _ in range(blocks if answered else 0):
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


def test_a_slice_the_function_gives_no_label_is_sent_none_so_it_drops_the_one_it_had(package: WritePackage) -> None:
    block, _ = host_read(package(NAMED | {"label_two": "False"}))

    assert block.header["labels"] == [
        {"values": {"shop": 1}, "labels": {"shop": "North"}},
        {"values": {"shop": 2}, "labels": {}},
    ]


@pytest.mark.parametrize(
    ("label", "said"),
    [
        ("7", "the label of shop is not a text"),
        (f'"x" * {LABEL_MOST + 1}', "the label of shop is not a text"),
        ('"North\\x00"', "without NUL"),
    ],
    ids=["no-text", "too-long", "nul"],
)
def test_a_label_the_hub_cannot_take_fails_the_read_saying_why(package: WritePackage, label: str, said: str) -> None:
    (end,) = host_read(package({"label": label, "label_two": "True"}), answered=False)

    assert end.header["outcome"] == "lasting"
    assert "partition_labels of the dataset orders" in str(end.header["reason"])
    assert said in str(end.header["reason"])


def _dataset(labels: object, asked: list[object] | None = None) -> fc.Dataset:
    """Orders split by shop, whose label function gives `labels` for every slice, noting in `asked` each it is asked."""

    def labelled(values: object) -> object:
        (asked if asked is not None else []).append(values)
        return labels

    return fc.Dataset(
        "orders",
        source=MemorySource(key="order_id"),
        key="order_id",
        partition=fc.ByValue("shop"),
        change=fc.Full(),
        partition_labels=labelled,  # pyright: ignore[reportArgumentType]  # what the test gives
    )


@pytest.mark.parametrize(
    ("labels", "said"),
    [(["North"], "not a mapping"), ({"region": "North"}, "'region' is no field of the split")],
    ids=["no-mapping", "no-field"],
)
def test_labels_of_another_form_are_refused(labels: object, said: str) -> None:
    records = [CrossingRecord("1", {"order_id": 1, "shop": 1})]

    with pytest.raises(fc.Fail) as refused:
        SliceLabeller(_dataset(labels)).of(records)

    assert said in refused.value.reason


def test_a_dataset_without_a_label_function_labels_nothing() -> None:
    plain = fc.Dataset("orders", source=MemorySource(key="order_id"), key="order_id", change=fc.Full())

    assert SliceLabeller(plain).of([CrossingRecord("1", {"order_id": 1})]) == []


def test_a_read_labels_each_slice_once_whatever_the_blocks_that_name_it() -> None:
    asked: list[object] = []
    labeller = SliceLabeller(_dataset({"shop": "North"}, asked))
    block = [CrossingRecord("1", {"order_id": 1, "shop": 1})]

    first, second = labeller.of(block), labeller.of(block)

    assert (len(first), second, len(asked)) == (1, [], 1)


def test_labels_past_the_block_s_share_of_the_header_wait_for_a_later_block() -> None:
    labeller = SliceLabeller(_dataset({"shop": "x" * LABEL_MOST}))
    block = [CrossingRecord(str(n), {"order_id": n, "shop": n}) for n in range(200)]

    first, second = labeller.of(block), labeller.of(block)

    assert 0 < len(first) < 200
    assert [each["values"] for each in first + second] == [{"shop": n} for n in range(len(first) + len(second))]
    assert len(json.dumps(first, separators=(",", ":"))) <= LABELS_CAP


def test_a_record_that_names_no_slice_labels_nothing() -> None:
    assert SliceLabeller(_dataset({"shop": "North"})).of([CrossingRecord("3", {"order_id": 3})]) == []


def test_a_split_dataset_without_a_label_function_drops_the_labels_its_slices_had() -> None:
    split = fc.Dataset(
        "orders", source=MemorySource(key="order_id"), key="order_id", partition=fc.ByValue("shop"), change=fc.Full()
    )

    given = SliceLabeller(split).of([CrossingRecord("1", {"order_id": 1, "shop": 1})])

    assert given == [{"values": {"shop": 1}, "labels": {}}]


def test_all_of_a_block_s_labels_come_in_runs_that_each_fit_a_header_s_share() -> None:
    labeller = SliceLabeller(_dataset({"shop": "x" * LABEL_MOST}))
    block = [CrossingRecord(str(n), {"order_id": n, "shop": n}) for n in range(200)]

    runs = labeller.runs(block)

    assert len(runs) > 1
    assert [each["values"] for run in runs for each in run] == [{"shop": n} for n in range(200)]
    assert all(len(json.dumps(run, separators=(",", ":"))) <= LABELS_CAP for run in runs)
    assert labeller.runs(block) == [[]]


# Two hundred shops in one block, each with a long label: more than one header's share.
MANY_SHOPS = """
import fcon_sdk as fc

class Shops(fc.Source):
    def read(self, ctx, pos, partition=None):
        yield fc.Block([{"order_id": n, "shop": n} for n in range(200)], last=True)

orders = fc.Dataset("orders", source=Shops(), key="order_id", partition=fc.ByValue("shop"), change=fc.Full(),
                    partition_labels=lambda values: {"shop": "x" * %(most)s})
"""


def test_labels_past_a_header_s_share_cross_in_empty_blocks_ahead_of_theirs(package: WritePackage) -> None:
    shops = [CrossingRecord(str(n), {"order_id": n, "shop": n}) for n in range(200)]
    runs = SliceLabeller(_dataset({"shop": "x" * LABEL_MOST})).runs(shops)  # each frame the host sends is answered

    frames = host_read(package({"most": str(LABEL_MOST)}, MANY_SHOPS), blocks=len(runs))

    *ahead, block, end = frames
    labelled = [each for frame in (*ahead, block) for each in cast(list[object], frame.header.get("labels", []))]
    assert ahead and all((frame.body, frame.header["read"]) == (b"", 0) for frame in ahead)
    assert (len(labelled), block.header["read"], end.header["outcome"]) == (200, 200, "done")
