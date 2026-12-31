"""A version's states and its lost blocks (stored-versions, design point 2 and § Tables).

A version moves open → sealed or cleaned up, and sealed → lost or expired; nothing else. A sealed
version whose blocks are not all there is marked lost.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from fcon_server.data.reading import start_read
from fcon_server.data.versions import (
    Dataset,
    StateMoveError,
    VersionRow,
    VersionState,
    check_version_blocks,
    move_state,
    open_versions,
)
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

ALLOWED = [("open", "sealed"), ("open", "cleaned_up"), ("sealed", "lost"), ("sealed", "expired")]
REFUSED = [
    ("open", "lost"),
    ("open", "expired"),
    ("sealed", "open"),
    ("sealed", "cleaned_up"),
    ("cleaned_up", "open"),
    ("lost", "sealed"),
    ("expired", "sealed"),
]


def an_open_version(state: VersionState) -> VersionRow:
    return VersionRow(
        id=new_id(),
        partition_id=new_id(),
        read_id=new_id(),
        kind="complete",
        state=state,
        number=None,
        commit_number=None,
        records_read=0,
        added=0,
        changed=0,
        deleted=0,
        unchanged=0,
        read_cursor=None,
        position=None,
        block_count=0,
        records_refused=0,
        read_started_at=datetime.now(UTC),
        row_version=1,
    )


@pytest.mark.parametrize(("before", "after"), REFUSED)
def test_a_move_the_state_machine_does_not_allow_is_refused(
    store: Store, tenant: Context, before: VersionState, after: VersionState
):
    with pytest.raises(StateMoveError), store.transaction(tenant) as tx:
        move_state(tx, an_open_version(before), after, {})


@pytest.mark.parametrize(("before", "after"), ALLOWED)
def test_a_move_the_state_machine_allows_is_tried(
    store: Store, tenant: Context, before: VersionState, after: VersionState
):
    """It reaches the store, which finds no such row: the state machine let it through."""
    with pytest.raises(NotFoundError), store.transaction(tenant) as tx:
        move_state(tx, an_open_version(before), after, {})


def a_sealed_version(store: Store, tenant: Context) -> UUID:
    read = start_read(store, tenant, Dataset(id=new_id(), key_field="order_id"))
    read.add([{"order_id": 1001, "amount": Decimal("10.00")}])
    [result] = read.seal()
    assert result.version_id is not None
    return result.version_id


@dataclass(frozen=True)
class State:
    state: str


def state_of(store: Store, tenant: Context, version_id: UUID) -> str | None:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            State, "SELECT state FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": version_id}
        )
    return None if row is None else row.state


def test_a_sealed_version_with_all_its_blocks_is_whole(store: Store, tenant: Context):
    version_id = a_sealed_version(store, tenant)

    assert check_version_blocks(store, tenant, version_id) is True


def test_a_sealed_version_whose_block_is_gone_is_marked_lost(store: Store, tenant: Context):
    version_id = a_sealed_version(store, tenant)
    with store.transaction(tenant) as tx:
        tx.execute(
            "DELETE FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND version_id = %(id)s", {"id": version_id}
        )

    is_whole = check_version_blocks(store, tenant, version_id)

    assert (is_whole, state_of(store, tenant, version_id)) == (False, "lost")


def test_a_version_already_lost_is_left_as_it_is(store: Store, tenant: Context):
    version_id = a_sealed_version(store, tenant)
    with store.transaction(tenant) as tx:
        tx.execute(
            "DELETE FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND version_id = %(id)s", {"id": version_id}
        )
    check_version_blocks(store, tenant, version_id)

    is_whole = check_version_blocks(store, tenant, version_id)  # as a use whose transaction rolled back marks again

    assert (is_whole, state_of(store, tenant, version_id)) == (False, "lost")


def test_an_open_version_missing_blocks_is_refused_the_move_to_lost(store: Store, tenant: Context):
    read = start_read(store, tenant, Dataset(id=new_id(), key_field="order_id"))
    read.add([{"order_id": 1001}])
    with store.transaction(tenant) as tx:
        [version] = open_versions(tx, read.read_id)
        tx.execute(
            "DELETE FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND version_id = %(id)s", {"id": version.id}
        )

    with pytest.raises(StateMoveError):
        check_version_blocks(store, tenant, version.id)


def test_checking_a_version_that_is_not_there_is_refused(store: Store, tenant: Context):
    with pytest.raises(LookupError):
        check_version_blocks(store, tenant, new_id())
