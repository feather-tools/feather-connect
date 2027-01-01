"""How Postgres plans a large seal's write to record state (#282).

A first load's seal writes every record to record state in one statement, then marks as not sure
each candidate the write left alone. Planned as a nested loop, that second half scans the write's
rows once per candidate, and 100,000 records never finish. The test reads the plan with
`EXPLAIN`, without running the statement, so it stays fast and never depends on timing.
"""

from decimal import Decimal
from typing import Any, LiteralString

import pytest

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.data import sealing
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database

A_LARGE_FIRST_LOAD = 20_000


class Explained(Exception):
    """Stops the seal once its write is explained, so the test never waits for the write itself."""


def test_a_large_first_loads_write_is_never_planned_as_a_nested_loop(
    store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch
):
    plan: list[str] = []
    execute = Transaction.execute

    def explain_the_write(tx: Transaction, query: LiteralString, params: Any = None) -> None:
        if query == sealing._WRITE_STATE:  # pyright: ignore[reportPrivateUsage]
            cursor = tx._connection.cursor()  # pyright: ignore[reportPrivateUsage]
            cursor.execute("EXPLAIN " + query, tx._scoped(query, params))  # pyright: ignore[reportPrivateUsage]
            plan.extend(str(line[0]) for line in cursor.fetchall())
            raise Explained
        execute(tx, query, params)

    monkeypatch.setattr(Transaction, "execute", explain_the_write)
    dataset = Dataset(id=new_id(), key_field="order_id", scheme=Scheme((Field("shop", "value", "shop"),)))
    read = start_read(store, tenant, dataset)
    read.add([{"order_id": order_id, "shop": 12, "amount": Decimal("10.00")} for order_id in range(A_LARGE_FIRST_LOAD)])

    with pytest.raises(Explained):
        read.seal()

    assert plan
    assert not [line for line in plan if "Nested Loop" in line], "\n".join(plan)
