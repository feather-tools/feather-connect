"""The labels a block gives the slices it names, from the supervisor's side (`hosting.session`; #209 candidate 4).

A scripted host sends the blocks: the real one checks its labels first (`fcon_sdk.boundary.labels`),
so the supervisor's own check is for a host that breaks the rules. The read keeps a label only on a
slice it met; masked, as everything the host sends.
"""

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest
from server_kit import ScriptedHost
from test_hosting import BY_STORE, CHECKS, END, ENGINE, TOKEN, Customers, Package, block, claimed_task

from fcon_sdk.boundary.blocks import CrossingRecord
from fcon_sdk.core.partitions import LABEL_MOST
from fcon_server.data.reading import Read, start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.claims import ClaimedTask
from fcon_server.hosting.session import run_read
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]


@dataclass(frozen=True)
class _Labelled:
    values: dict[str, object]
    labels: dict[str, str]


def labels_of(store: Store, tenant: Context, dataset_id: UUID) -> list[_Labelled]:
    """The dataset's slices with their labels, by their values."""
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            _Labelled,
            'SELECT "values", labels FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s'
            " ORDER BY values_key",
            {"id": dataset_id},
        )


@pytest.fixture
def package(tmp_path: Path) -> Package:
    return Package(tmp_path)


@pytest.fixture
def claimed(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    return claimed_task(store, tenant, flow_id)


@pytest.fixture
def by_store(store: Store, tenant: Context) -> Read:
    """A read of a dataset split by store."""
    return start_read(store, tenant, Dataset(id=new_id(), key_field="order_id", scheme=BY_STORE))


def labelled(*labels: dict[str, object]) -> tuple[dict[str, object], bytes]:
    """A block of order 1 of store A, giving these labels."""
    return block(CrossingRecord("1", {"order_id": 1, "amount": 10, "store": "A"}), labels=list(labels))


def test_a_slice_the_read_met_keeps_its_label_masked_and_one_it_did_not_is_left_alone(
    store: Store, tenant: Context, claimed: ClaimedTask, by_store: Read, package: Package
) -> None:
    host = ScriptedHost(
        labelled(
            {"values": {"store": "A"}, "labels": {"store": f"North {TOKEN}"}},
            {"values": {"store": "B"}, "labels": {"store": "South"}},
        ),
        END,
    )

    ending = run_read(host, claimed, ENGINE, by_store, package.request(), CHECKS, Customers())

    assert ending.outcome == "done"
    assert labels_of(store, tenant, by_store.dataset.id) == [_Labelled({"store": "A"}, {"store": "North ****"})]


@pytest.mark.parametrize(
    "labels",
    [
        "North",
        ["North"],
        {"labels": {"store": "North"}},
        {"values": {"store": "A"}, "labels": {"region": "North"}},
        {"values": {"store": "A"}, "labels": {"store": "x" * (LABEL_MOST + 1)}},
    ],
    ids=["no-list", "no-object", "no-values", "no-field", "too-long"],
)
def test_labels_of_another_form_break_the_protocol(
    store: Store, tenant: Context, claimed: ClaimedTask, by_store: Read, package: Package, labels: object
) -> None:
    header, body = labelled()
    host = ScriptedHost((header | {"labels": labels if labels == "North" else [labels]}, body))

    ending = run_read(host, claimed, ENGINE, by_store, package.request(), CHECKS, Customers())

    assert ending.outcome == "lasting"
    assert "labels" in str(ending.reason)
    assert labels_of(store, tenant, by_store.dataset.id) == []
