"""A worker killed between the destination's write and the hub's record of it, for each way a destination knows a repeat (fault-tests, T4).

At that moment no hub can know whether the destination acted, so it sends again, marked as maybe sent. What keeps
the change from taking effect twice is the way the connector declares (`repeat_safe`). One more test shows that a
destination that knows no repeat has the change twice, and that the test sees it.
"""

from pathlib import Path

import duckdb
import pytest
from crash_kit import CrashHub, Opens, kill_around_each_write, operator
from outside_systems import doubled

from fcon_connector_duckdb import change_table
from fcon_server.connections.changing import Target, set_setting

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]


def killed_once_the_warehouse_acted(hub: CrashHub) -> None:
    """A new order's delivery, its worker killed after the warehouse acted and before the hub noted it, then all finished."""
    hub.outside.change({"id": 1})
    hub.push(1)
    worker = hub.worker(lambda: bool(hub.outside.effects()))
    hub.run_until_quiet(worker)
    assert worker.is_dead
    hub.finish()


@pytest.mark.parametrize(
    ("flow", "route", "sent"),
    [
        ("orders-copy", "warehouse", 2),
        ("orders-keyed", "keyed", 2),
        ("orders-ours", "ours", 2),
        ("orders-searched", "searched", 1),
    ],
    ids=["update_by_key", "idempotency_key", "external_id", "search_first"],
)
def test_a_change_sent_again_takes_effect_once(opens: Opens, flow: str, route: str, sent: int):
    with opens(flow) as hub:
        killed_once_the_warehouse_acted(hub)

        hub.settled(route)
        assert len(hub.outside.requests("write")) == sent  # a search that finds it sends nothing again


def test_a_destination_that_knows_no_repeat_has_it_twice_and_the_test_sees_it(opens: Opens):
    with opens("orders-copy") as hub:
        hub.outside.recognises("warehouse", "nothing")

        killed_once_the_warehouse_acted(hub)

        assert [each.key for each in doubled(hub.outside.effects())] == ["1"]


def test_rows_appended_in_one_transaction_with_their_record_are_there_once(opens: Opens, tmp_path: Path):
    """A real file, by the built-in DuckDB connector: its rows and the record of them are one write."""
    log = tmp_path / "log.duckdb"
    with duckdb.connect(log) as connection:
        connection.execute(Path(change_table.__file__).with_suffix(".sql").read_text(encoding="utf-8"))
        connection.execute("CREATE TABLE order_log (id BIGINT, version BIGINT)")
    with opens("orders-logged") as hub:
        set_setting(hub.store, operator(hub), Target("log-file", "write.database"), str(log))
        added: list[tuple[int, int]] = []

        def begin() -> None:
            [changed] = hub.outside.change({"id": 1})
            added.append((1, int(changed["version"])))
            hub.push(1)

        def check() -> None:
            hub.settled()
            with duckdb.connect(log, read_only=True) as connection:
                assert connection.execute("SELECT id, version FROM order_log ORDER BY version").fetchall() == added

        kill_around_each_write(hub, begin, check)
