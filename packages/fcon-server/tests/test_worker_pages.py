"""The Workers page through the whole app, signed in (packages-flows-workers-pages; spec: running-work).

The workers as `fcon workers` lists them, for anyone signed in, how each keeps package hosts apart
for an operator only, the waiting work by kind, and a version waiting work needs that no worker hosts.
"""

import psycopg
import pytest
from database_kit import free_the_scheduler
from pages_kit import Site, a_site, fact, page, row, signed_in, words

from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.engine.leader import Leadership
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.clock import SystemClock
from fcon_server.users.rights import Role
from fcon_server.worker.heartbeats import Hosted, start_worker

pytestmark = pytest.mark.database


@pytest.fixture
def site(empty_database_url: str) -> Site:
    return a_site(empty_database_url)


def a_waiting_read(site: Site) -> None:
    """A read of "orders" waiting to run on orders 1.0."""
    data = {"package": "orders", "version": "1.0", "flows": [{"name": "orders.daily"}]}
    record(site.store, site.as_role(Role.OPERATOR), read_definitions(data))
    with psycopg.connect(site.url) as connection:
        found = connection.execute("SELECT id FROM fcon.catalog_entry WHERE name = 'orders.daily'").fetchone()
    assert found is not None
    with site.store.transaction(site.context) as tx:
        run_id = add_run(tx, NewRun(found[0], "hand", start_key="a"))
        add_task(tx, NewTask("read", found[0], "1.0", run_id=run_id))


def test_a_viewer_sees_who_runs_what_but_not_how_it_is_kept_apart(site: Site):
    worker = start_worker(site.store, site.context, "0.9.0", (Hosted("orders", "2.0"), Hosted("stock", "1.1")))

    with signed_in(site, "vera") as viewer:
        shown = page(viewer, "/workers")

    assert row(shown, str(worker))[1:4] == ["running", "0.9.0", "orders 2.0 stock 1.1"]
    assert words(shown, "thead th") == ["Worker", "State", "Code", "Hosts", "Last heard from"]
    assert words(shown, ".sidebar [aria-current=page]") == ["Workers"]


def test_an_operator_sees_how_each_worker_keeps_hosts_apart(site: Site):
    worker = start_worker(site.store, site.context, "0.9.0", (), "isolated")

    with signed_in(site) as client:
        shown = page(client, "/workers")

    assert row(shown, str(worker))[4] == "isolated"


def test_a_worker_silent_for_long_shows_as_gone(site: Site):
    worker = start_worker(site.store, site.context, "0.9.0", ())
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.worker SET last_heard_at = last_heard_at - interval '1 minute'")

    with signed_in(site) as client:
        assert row(page(client, "/workers"), str(worker))[1] == "gone"


def test_a_version_waiting_work_needs_that_no_worker_hosts_is_pointed_out(site: Site):
    a_waiting_read(site)
    start_worker(site.store, site.context, "0.9.0", (Hosted("orders", "2.0"),))

    with signed_in(site) as client:
        shown = page(client, "/workers")

    assert words(shown, "[role=alert]") == ["No worker hosts orders 1.0, which waiting work needs."]
    assert (fact(shown, "Read"), fact(shown, "Deliver")) == ("1", "0")


def test_with_no_worker_the_page_says_so_and_who_schedules(site: Site):
    with signed_in(site) as client:
        shown = page(client, "/workers")
        assert (words(shown, "main > p"), fact(shown, "Scheduling")) == (
            ["No worker is running."],
            "no server schedules",
        )

        free_the_scheduler(site.url)
        leadership = Leadership(site.url, "server-1", SystemClock())
        assert leadership.hold() is not None
        try:
            assert fact(page(client, "/workers"), "Scheduling").startswith("server-1, since 20")
        finally:
            leadership.step_down()
